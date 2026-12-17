#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gigaam_v4_module_b.py — модуль B ансамбля: GigaAM-v4 RNN-T (ONNX, CPU;
  энкодер int8, advance fp32)

Сборка: ai-babai/gigaam-v4-onnx (https://huggingface.co/ai-babai/gigaam-v4-onnx), MIT.

Контракт графов (по карточкам ai-babai и TypeWhisper; экспорт из чекпойнта
Sber v4_rnnt):
  encoder:  audio_signal + length   ->  head_outputs + encoded_len
            (head_outputs = проекции joint-сетей по обеим головам)
  advance:  projected + lengths     ->  tokens + token_frames, форма [steps, heads, batch]
            Жадный RNN-T цикл (embedding + LSTM + joint) встроен в граф.
            -1 в tokens = пэддинг, blank пропускается, "▁" = граница слова.
  Голова 0 = e2e (регистр, пунктуация, цифры), голова 1 = raw (строчные,
  числа прописью). Порядок проверяется автоматически по доле заглавных.

  ВАЖНО: отдельного входа-селектора голов в advance НЕТ. Он принимает ОБЕ
  проекции (head_outputs целиком) и декодирует обе головы за один прогон;
  головы различаются по оси heads выхода [steps, heads, batch]. Нужна
  одна голова — берите свой срез по оси heads: экономии это не даёт,
  энкодер всё равно гоняется один раз на всё аудио.

Для ансамбля:
  * Граф advance не отдаёт вероятности токенов (joint спрятан внутри), поэтому
    уверенность здесь — прокси: согласованность голов e2e/raw (1.0/0.0).
    Точная уверенность слов — в модуле A (guest363, log_probs [batch, frames, 146]).
  * RNN-T декодирует иначе, чем CTC: его ошибки слабо коррелируют с ошибками
    модуля A — в этом смысл второго голоса.
  * Аудио: моно 16 кГц. Клипы короче 1 с добиваются тишиной, длиннее 28 с
    режутся на куски (в ансамбле нарезкой занимается VAD-модуль).

Зависимости: numpy, onnxruntime, huggingface_hub (для --download);
             sentencepiece — опционально (есть встроенный парсер .model).
Запуск:
  python gigaam_v4_module_b.py zapis.wav --download --out res.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import sys
import wave

import numpy as np

REPO = "ai-babai/gigaam-v4-onnx"
RNNT_DIR = "rnnt"
ENCODER_FILES = ["v4_rnnt_encoder.int8.onnx", "v4_rnnt_encoder.onnx"]
ADVANCE_FILE = "v4_rnnt_advance.onnx"
MEL_NPZ_FILE = "v4_rnnt_mel.npz"
YAML_FILE = "v4_rnnt.yaml"
SP_FILES = {"e2e": "v4_rnnt_e2e_tokenizer.model", "raw": "v4_rnnt_raw_tokenizer.model"}
VOCAB_FILES = {"e2e": "v4_rnnt_e2e_vocab.txt", "raw": "v4_rnnt_raw_vocab.txt"}
SAMPLE_RATE = 16000
N_MELS = 64
DEFAULT_CHUNK_SEC = 28.0
HEAD_NAMES = {0: "e2e", 1: "raw"}


# ---------------------------------------------------------------- аудио

def load_wav(path: str) -> np.ndarray:
    """Моно 16 кГц float32 в [-1, 1]. Стерео усредняется, частота не меняется."""
    try:
        import soundfile as sf
        data, _ = sf.read(path, dtype="float32", always_2d=True)
        return data.mean(axis=1).astype(np.float32)
    except ImportError:
        with wave.open(path, "rb") as w:
            if w.getframerate() != SAMPLE_RATE:
                sys.exit(
                    f"Частота файла {w.getframerate()} Гц, нужна {SAMPLE_RATE} Гц. Перегоните:\n"
                    f"  ffmpeg -i {path} -ac 1 -ar 16000 zapis_16k.wav")
            raw = w.readframes(w.getnframes())
            sw = w.getsampwidth()
        dt = {1: np.uint8, 2: np.int16, 4: np.int32}[sw]
        x = np.frombuffer(raw, dtype=dt).astype(np.float32)
        if w.getnchannels() == 2:
            x = x.reshape(-1, 2).mean(axis=1)
        if dt is np.uint8:                  # 8-bit WAV без знака: середина 128
            return ((x - 128.0) / 128.0).astype(np.float32)
        return (x / float(np.abs(np.iinfo(dt).max))).astype(np.float32)


# ------------------------------------------------------- мел-фронт v4

def periodic_hann(n: int) -> np.ndarray:
    return (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n) / n)).astype(np.float32)


def htk_mel_basis(sr: int, n_fft: int, n_mels: int, fmin: float, fmax: float) -> np.ndarray:
    def hz_to_mel(f):
        return 2595.0 * np.log10(1.0 + f / 700.0)

    def mel_to_hz(m):
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    n_bins = n_fft // 2 + 1
    fpts = mel_to_hz(hz_to_mel(np.linspace(fmin, fmax, n_mels + 2)))
    freqs = np.linspace(0, sr / 2.0, n_bins)
    basis = np.zeros((n_mels, n_bins), dtype=np.float32)
    for i in range(n_mels):
        left, center, right = fpts[i], fpts[i + 1], fpts[i + 2]
        up = (freqs - left) / max(center - left, 1e-10)
        down = (right - freqs) / max(right - center, 1e-10)
        basis[i] = np.maximum(0.0, np.minimum(up, down))
    return basis


class MelFront:
    """Log-mel фронт v4: n_fft=320, hop=160, 64 mel, htk, preemph выкл,
    norm нет, log с clamp 1e-9. Те же параметры, что в модуле A."""

    def __init__(self, mel_npz: str | None = None, debug: bool = False):
        self.n_fft, self.hop, self.n_mels = 320, 160, N_MELS
        self.window = periodic_hann(self.n_fft)
        self.basis = htk_mel_basis(SAMPLE_RATE, self.n_fft, self.n_mels,
                                   fmin=0.0, fmax=8000.0)
        self.preemph = 0.0
        if mel_npz and os.path.exists(mel_npz):
            self._try_npz(mel_npz, debug)

    def _try_npz(self, path: str, debug: bool) -> None:
        try:
            with np.load(path, allow_pickle=False) as z:
                keys = list(z.keys())
                if debug:
                    print(f"[mel] npz ключи: {keys}")
                applied = []
                for k in keys:
                    a = np.asarray(z[k])
                    if a.ndim == 2 and a.shape[0] == self.n_mels:
                        self.basis = a.astype(np.float32); applied.append(k)
                    elif a.ndim == 1 and a.shape[0] == self.n_fft:
                        self.window = a.astype(np.float32); applied.append(k)
                    elif a.ndim == 0 and "preemph" in k.lower():
                        self.preemph = float(a); applied.append(k)
                print(f"[mel] из npz применено: {applied or 'ничего подходящего'}")
        except Exception as e:  # noqa: BLE001
            print(f"[mel] npz не применён ({e}); работаем на встроенных параметрах")

    def __call__(self, audio: np.ndarray) -> np.ndarray:
        if self.preemph:
            audio = np.concatenate([audio[:1], audio[1:] - self.preemph * audio[:-1]])
        if len(audio) < self.n_fft:
            audio = np.pad(audio, (0, self.n_fft - len(audio)))
        n_frames = 1 + (len(audio) - self.n_fft) // self.hop
        idx = np.arange(self.n_fft)[None, :] + self.hop * np.arange(n_frames)[:, None]
        spec = np.abs(np.fft.rfft(audio[idx] * self.window, axis=1)) ** 2
        mel = (self.basis @ spec.T).astype(np.float32)
        return np.log(np.maximum(mel, 1e-9))  # [n_mels, T]


# ------------------------------------------------- загрузка с HF и словари

def download_package(package_dir: str, int8: bool = True) -> None:
    from huggingface_hub import hf_hub_download
    os.makedirs(os.path.join(package_dir, RNNT_DIR), exist_ok=True)
    enc = ENCODER_FILES[0] if int8 else ENCODER_FILES[1]
    files = [f"{RNNT_DIR}/{f}" for f in
             [enc, ADVANCE_FILE, MEL_NPZ_FILE, SP_FILES["e2e"], SP_FILES["raw"], YAML_FILE]]
    for f in files:
        print(f"скачиваю {f} ...")
        hf_hub_download(REPO, f, revision="main", local_dir=package_dir)
    print("готово:", package_dir)


def load_tokenizer(path: str):
    """SentencePiece .model; без библиотеки — встроенный парсер protobuf."""
    try:
        import sentencepiece as spm
        return spm.SentencePieceProcessor(model_file=path)
    except ImportError:
        return SentencePieceLite(path)


def _read_varint(buf: bytes, pos: int):
    res = shift = 0
    while True:
        b = buf[pos]; pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7


class SentencePieceLite:
    """Минимальный парсер sentencepiece .model: поле 1 (piece, строка) + поле 3 (type)."""

    NORMAL, UNKNOWN, CONTROL, USER_DEFINED, UNUSED, BYTE = 1, 2, 3, 4, 5, 6

    def __init__(self, path: str):
        buf = open(path, "rb").read()
        pos, pieces, types = 0, [], []
        while pos < len(buf):
            tag, pos = _read_varint(buf, pos)
            field, wt = tag >> 3, tag & 7
            if field == 1 and wt == 2:
                ln, pos = _read_varint(buf, pos)
                sub, pos = buf[pos:pos + ln], pos + ln
                piece, ptype, j = b"", self.NORMAL, 0
                while j < len(sub):
                    tg, j = _read_varint(sub, j)
                    f, w = tg >> 3, tg & 7
                    if f == 1 and w == 2:
                        ln2, j = _read_varint(sub, j)
                        piece, j = sub[j:j + ln2], j + ln2
                    elif f == 2 and w == 5:
                        j += 4
                    elif f == 3 and w == 0:
                        ptype, j = _read_varint(sub, j)
                    else:
                        break
                pieces.append(piece.decode("utf-8", "replace"))
                types.append(ptype)
            elif wt == 0:
                _, pos = _read_varint(buf, pos)
            elif wt == 2:
                ln, pos = _read_varint(buf, pos); pos += ln
            elif wt == 5:
                pos += 4
            elif wt == 1:
                pos += 8
            else:
                raise ValueError(f"неизвестный wiretype {wt} в {path}")
        self.pieces, self.types = pieces, types

    def get_piece_size(self) -> int:
        return len(self.pieces)

    def id_to_piece(self, i: int) -> str:
        return self.pieces[i]

    def is_special(self, i: int) -> bool:
        return self.types[i] in (self.UNKNOWN, self.CONTROL, self.BYTE)


def load_vocab_txt(path: str) -> dict[int, str]:
    """Файл 'piece id' (стиль TypeWhisper); пустые piece при rsplit — id 0."""
    vocab = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if line:
                piece, idx = line.rsplit(" ", 1)
                vocab[int(idx)] = piece
    return vocab


# ---------------------------------------------------- контракты графов

def graph_io(sess):
    try:
        ins = [(t.name, list(t.shape), t.type) for t in sess.get_inputs()]
        outs = [(t.name, list(t.shape), t.type) for t in sess.get_outputs()]
    except Exception:  # noqa: BLE001
        ins, outs = [], []
    return ins, outs


_NP_DTYPE = {"tensor(float)": np.float32, "tensor(double)": np.float64,
             "tensor(int64)": np.int64, "tensor(int32)": np.int32}


def _pick(io_list, *patterns):
    for name, shape, ttype in io_list:
        if any(p in name.lower() for p in patterns):
            return (name, shape, ttype)
    return None


def make_feature_feed(meta, feats: np.ndarray, debug: bool) -> np.ndarray:
    """feats [M, T] -> под нужную ось входа энкодера (по умолчанию [1, M, T])."""
    name, shape, _ = meta
    f = feats[None]
    if len(shape) == 3 and shape[2] == N_MELS:
        f = f.transpose(0, 2, 1)
    elif len(shape) == 3 and shape[1] not in (N_MELS, -1) and debug:
        print(f"[io] encoder вход '{name}' форма {shape}: подаю как [1, M, T]")
    return f


def make_lengths(meta, n_frames: int) -> np.ndarray:
    _, shape, dtype = meta
    arr = np.array([n_frames], dtype=_NP_DTYPE.get(dtype, np.int64))
    return arr if len(shape) <= 1 else arr[None]


def as_projected(meta, head_out: np.ndarray, n_heads: int, debug: bool) -> np.ndarray:
    """head_outputs -> форма входа advance 'projected' [heads, batch, D, T]."""
    name, shape, _ = meta
    a = np.asarray(head_out)
    if a.ndim == 4:
        if a.shape[0] == n_heads:
            pass
        elif a.shape[1] == n_heads:
            a = a.transpose(1, 0, 2, 3)
        elif a.shape[2] == n_heads:
            a = np.moveaxis(a, 2, 0)
    elif a.ndim == 3 and a.shape[0] != n_heads:
        a = np.moveaxis(a, -1, 0)  # попытка [D, T] -> [heads...]; уточнить по --debug
    if debug:
        print(f"[io] projected: график ждёт {shape}, подаю {a.shape}")
    return a


def as_lengths(meta, enc_len: np.ndarray) -> np.ndarray:
    _, shape, dtype = meta
    a = np.asarray(enc_len).astype(_NP_DTYPE.get(dtype, np.int64)).reshape(-1)
    return a if len(shape) <= 1 else a[None]


# ------------------------------------------------------------- модель

def _norm_word(w: str) -> str:
    return re.sub(r"[^\w]+", "", w.lower(), flags=re.UNICODE)


class RNNTModuleB:
    def __init__(self, package_dir: str, mel_npz: str | None = None,
                 head_order: str = "auto", min_conf: float = 0.90,
                 debug: bool = False):
        try:
            import onnxruntime as ort
        except ImportError:
            sys.exit("Нужен onnxruntime: pip install onnxruntime")
        self.debug = debug
        self.min_conf = min_conf
        self.head_order = head_order
        self.n_heads = 2

        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
        opts.intra_op_num_threads = max(1, (os.cpu_count() or 2) - 1)

        enc_path = next((f for f in ENCODER_FILES
                         if os.path.exists(os.path.join(package_dir, RNNT_DIR, f))), None)
        if not enc_path:
            sys.exit(f"Нет encoder-графа в {package_dir}/{RNNT_DIR} ({ENCODER_FILES}).\n"
                     f"Скачайте сборку: python gigaam_v4_module_b.py x.wav --download")
        self.sess_enc = ort.InferenceSession(
            os.path.join(package_dir, RNNT_DIR, enc_path), opts)
        self.sess_adv = ort.InferenceSession(
            os.path.join(package_dir, RNNT_DIR, ADVANCE_FILE), opts)

        self.io_enc = graph_io(self.sess_enc)
        self.io_adv = graph_io(self.sess_adv)
        if debug:
            print("[io] encoder :", self.io_enc)
            print("[io] advance :", self.io_adv)

        self.in_feat = _pick(self.io_enc[0], "audio_signal", "features", "input")
        self.in_len = _pick(self.io_enc[0], "length", "len")
        self.in_proj = _pick(self.io_adv[0], "projected", "encoder")
        self.in_advlen = _pick(self.io_adv[0], "length", "len")
        if not (self.in_feat and self.in_len and self.in_proj and self.in_advlen):
            sys.exit("Не удалось сопоставить входы графов. Запустите с --debug\n"
                     "и сверьте имена с карточкой сборки (audio_signal/length; projected/lengths).")

        npz = mel_npz or os.path.join(package_dir, RNNT_DIR, MEL_NPZ_FILE)
        self.mel = MelFront(npz if os.path.exists(npz) else None, debug)

        # словари голов: предпочтителен vocab.txt (TypeWhisper-стиль), иначе SP .model
        self.vocab, self.tok, self.blank_id = {}, {}, {}
        for hname, fname in SP_FILES.items():
            v = os.path.join(package_dir, RNNT_DIR, VOCAB_FILES[hname])
            p = os.path.join(package_dir, RNNT_DIR, fname)
            if os.path.exists(v):
                self.vocab[hname] = load_vocab_txt(v)
                blk = [i for i, piece in self.vocab[hname].items() if piece == "<blk>"]
                self.blank_id[hname] = blk[0] if blk else max(self.vocab[hname])
            elif os.path.exists(p):
                self.tok[hname] = load_tokenizer(p)
                sp_size = self.tok[hname].get_piece_size()
                # конвенция NeMo: blank добавлен последним (id = vocab_size)
                nc = self.num_classes(package_dir)
                self.blank_id[hname] = (nc - 1) if nc else sp_size
            else:
                sys.exit(f"Нет ни {fname}, ни {VOCAB_FILES[hname]} в {package_dir}/{RNNT_DIR}")
        if debug:
            for h in SP_FILES:
                src = "vocab.txt" if h in self.vocab else "sentencepiece"
                print(f"[vocab] {h}: {src}, blank_id={self.blank_id[h]}")

    def num_classes(self, package_dir: str) -> int | None:
        p = os.path.join(package_dir, RNNT_DIR, YAML_FILE)
        if not os.path.exists(p):
            return None
        try:
            text = open(p, encoding="utf-8").read()
            vals = [int(v) for v in re.findall(r"num_classes:\s*(\d+)", text)]
            return max(vals) if vals else None
        except Exception:  # noqa: BLE001
            return None

    # ---------------------------------------------------------- ядро

    def _encode(self, audio: np.ndarray):
        feats = self.mel(audio)                     # [M, T]
        feeds = {self.in_feat[0]: make_feature_feed(self.in_feat, feats, self.debug),
                 self.in_len[0]: make_lengths(self.in_len, feats.shape[1])}
        _by_name = dict(zip([o.name for o in self.sess_enc.get_outputs()], self.sess_enc.run(None, feeds)))
        head_out, enc_len = _by_name["head_outputs"], _by_name["encoded_len"]
        proj = as_projected(self.in_proj, head_out, self.n_heads, self.debug)
        return proj, as_lengths(self.in_advlen, enc_len), int(np.asarray(enc_len).reshape(-1)[0])

    def _piece(self, head: str, tok_id: int) -> str | None:
        """piece по id; None — пропустить (пэддинг, blank, спец. токены)."""
        if tok_id < 0 or tok_id == self.blank_id[head]:
            return None
        if head in self.vocab:
            return self.vocab[head].get(tok_id)
        tok = self.tok[head]
        if isinstance(tok, SentencePieceLite) and tok.is_special(tok_id):
            return None
        return tok.id_to_piece(tok_id)

    @staticmethod
    def _words_from_pieces(plist: list[tuple[int, str]], frame_dur: float):
        """pieces с метками ▁ -> слова с таймкодами в секундах."""
        words, cur, cur_start, cur_end = [], "", None, 0.0
        for f, piece in plist:
            t = piece.replace("▁", " ")
            if piece.startswith("▁") and cur:
                words.append({"word": cur, "start": cur_start * frame_dur,
                              "end": cur_end})
                cur, cur_start = "", None
            if cur_start is None:
                cur_start = f
            cur += t
            cur_end = (f + 1) * frame_dur
        if cur:
            words.append({"word": cur, "start": cur_start * frame_dur, "end": cur_end})
        for w in words:
            w["word"] = re.sub(r"\s+", " ", w["word"]).strip()
            w["start"], w["end"] = round(w["start"], 3), round(w["end"], 3)
        return [w for w in words if w["word"]]

    def transcribe(self, audio: np.ndarray, chunk_sec: float = DEFAULT_CHUNK_SEC) -> dict:
        if len(audio) < SAMPLE_RATE:  # < 1 с — добиваем тишиной
            audio = np.pad(audio, (0, SAMPLE_RATE - len(audio)))
        chunk_n = int(chunk_sec * SAMPLE_RATE)
        per_head = {0: [], 1: []}
        offset = 0.0
        for start in range(0, len(audio), chunk_n):
            piece = audio[start:start + chunk_n]
            proj, lens, enc_len = self._encode(piece)
            # advance получает ОБЕ проекции и декодирует обе головы за один
            # прогон; головы берём срезом по оси heads выхода, не подачей
            # «проекции одной головы» — селектора входов в графе нет.
            _outs = self.sess_adv.run(None, {self.in_proj[0]: proj, self.in_advlen[0]: lens})
            if getattr(self, "debug", False):
                _tok = np.asarray(_outs[0])
                _uniq = sorted(set(_tok.reshape(-1).tolist()))
                print(f"[io] advance outputs: {[(o.name, o.shape, o.type) for o in self.sess_adv.get_outputs()]}; "
                      f"факт shapes: {[np.asarray(o).shape for o in _outs]}; "
                      f"уникальных id: {len(_uniq)}, первые: {_uniq[:12]}; blank: {self.blank_id}")
            tokens = np.asarray(_outs[0])
            token_frames = np.asarray(_outs[1]) if len(_outs) > 1 else None
            frame_dur = (len(piece) / SAMPLE_RATE) / max(enc_len, 1)
            for hidx in per_head:
                plist = []
                frames_col = (token_frames[:, hidx, 0].tolist() if token_frames is not None
                              else list(range(len(tokens))))
                for t, f in zip(tokens[:, hidx, 0].tolist(), frames_col):
                    p = self._piece(HEAD_NAMES[hidx], t)
                    if p:
                        plist.append((f, p))
                chunk_words = self._words_from_pieces(plist, frame_dur)
                for w in chunk_words:               # времена куска -> абсолютные по записи
                    w["start"] = round(w["start"] + offset, 3)
                    w["end"] = round(w["end"] + offset, 3)
                per_head[hidx].append(chunk_words)
            offset += len(piece) / SAMPLE_RATE

        # автодетект голов: e2e = та, где больше заглавных букв в pieces
        order = dict(HEAD_NAMES)
        if self.head_order == "auto":
            up = {h: sum(c.isupper() for w in itertools.chain.from_iterable(ph) for c in w["word"])
                  for h, ph in per_head.items()}
            if up.get(1, 0) > up.get(0, 0):
                order = {0: "raw", 1: "e2e"}
            if self.debug:
                print(f"[heads] доли заглавных: {up} -> порядок {order}")

        result = {"meta": {"model": "gigaam-v4-rnnt (ai-babai; encoder int8, advance fp32)",
                           "heads": {v: k for k, v in order.items()},
                           "confidence_note":
                               "прокси-уверенность = согласованность голов e2e/raw "
                               "(joint спрятан в advance-графе); точные вероятности — "
                               "в модуле A (log_probs)"}
                  }
        for hidx, chunks in per_head.items():
            hname = order[hidx]
            words = [w for chunk in chunks for w in chunk]
            result[hname] = {"text": " ".join(w["word"] for w in words), "words": words}

        # прокси-уверенность = согласованность нормализованных текстов голов
        for hname in ("e2e", "raw"):
            other = "raw" if hname == "e2e" else "e2e"
            a = {_norm_word(w["word"]) for w in result[hname]["words"]}
            b = {_norm_word(w["word"]) for w in result[other]["words"]}
            agree = round(len(a & b) / max(len(a), len(b), 1), 3) if a else 0.0
            for w in result[hname]["words"]:
                w["confidence"] = agree
                w["low_conf"] = agree < self.min_conf
        return result

    def transcribe_file(self, wav: str, chunk_sec: float = DEFAULT_CHUNK_SEC) -> dict:
        return self.transcribe(load_wav(wav), chunk_sec)


# ------------------------------------------------------------ CLI

def main():
    ap = argparse.ArgumentParser(
        description="GigaAM-v4 RNN-T (ai-babai; encoder int8, advance fp32) — модуль B ансамбля")
    ap.add_argument("wav", help="моно WAV 16 кГц")
    ap.add_argument("--package", default="./gigaam_v4_onnx", help="папка сборки ai-babai")
    ap.add_argument("--out", default=None, help="файл JSON-результата")
    ap.add_argument("--min-conf", type=float, default=0.90,
                    help="порог low_conf для прокси-уверенности")
    ap.add_argument("--head", choices=["e2e", "raw", "both"], default="both")
    ap.add_argument("--chunk-sec", type=float, default=DEFAULT_CHUNK_SEC)
    ap.add_argument("--download", action="store_true", help="скачать файлы сборки с HF")
    ap.add_argument("--mel-npz", default=None, help="путь к v4_rnnt_mel.npz (иначе из пакета)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    if args.download:
        download_package(args.package)

    model = RNNTModuleB(args.package, mel_npz=args.mel_npz,
                        min_conf=args.min_conf, debug=args.debug)
    result = model.transcribe_file(args.wav, args.chunk_sec)
    heads = ["e2e", "raw"] if args.head == "both" else [args.head]
    for h in heads:
        print(f"\n[{h}] {result[h]['text']}")
        for w in result[h]["words"]:
            flag = "  <-- низкая уверенность" if w.get("low_conf") else ""
            print(f"  [{w['start']:7.2f} - {w['end']:7.2f}] {w['word']}{flag}")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\nJSON: {args.out}")


if __name__ == "__main__":
    main()

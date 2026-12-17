#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Модуль A ансамбля: GigaAM v4 e2e CTC (int8 ONNX) — сборка guest363.

Отдаёт сырые данные для программного использования:
  * текст (голова e2e: заглавные буквы, пунктуация, цифры);
  * таймкоды слов (шаг выходных кадров — 40 мс);
  * уверенность каждого слова (средняя exp(log_prob) по его токенам).

Модель: https://huggingface.co/guest363/gigaam-v4-e2e-ctc-int8-onnx (MIT)
Важно: сборка возвращает log_probs [batch, frames, 146] ДО argmax —
именно поэтому её можно использовать для ансамблевого голосования.

Зависимости:  pip install numpy onnxruntime  (опционально: soundfile, huggingface_hub)

Запуск:  python gigaam_v4_module_a.py audio.wav [--model-dir DIR] [--min-conf 0.90] [--out out.json]
Аудио:   моно, 16 000 Гц. Записи длиннее 30 с подрезайте через VAD до вызова —
         в ансамбле нарезка делает отдельный модуль (см. отчёт, раздел про transcribe_longform).
"""

import argparse
import json
import sys
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
FRAME_SEC = 0.04          # шаг выходных кадров декодера (40 мс)
MAX_SEC = 30.0            # рекомендованный максимум на один проход

# --- Параметры мел-фронта v4. Взяты с карточки сборки guest363 и совпадают
# с параметрами пакетов ai-babai/gigaam-v4-onnx — благодаря этому CTC-модуль и
# RNN-T-модуль ансамбля видят ИДЕНТИЧНЫЕ признаки. Не менять «на глаз». ---
N_FFT, HOP, N_MELS = 320, 160, 64
F_MIN, F_MAX = 0.0, 8000.0
CLAMP = 1e-9              # лог мел-спектрограммы с clamp 1e-9
# фильтр предыскажения ВЫКЛЮЧЁН (в v4 его нет) — никакой preemph здесь не нужен.


# --------------------------------------------------------------------------- #
#  Словарь
# --------------------------------------------------------------------------- #
def load_vocab(vocab_path):
    """Словарь посимвольный, пробел под индексом 0.
    Строки формата '<токен> <id>' — парсить ТОЛЬКО rsplit(' ', 1):
    обычный split() съест пробельный токен и сдвинет все индексы."""
    tokens = {}
    for line in Path(vocab_path).read_text(encoding="utf-8").splitlines():
        line = line.rstrip("\r")
        if not line:
            continue
        tok, idx = line.rsplit(" ", 1)
        tokens[int(idx)] = tok
    blank_id = max(tokens)                     # <blk> — последний индекс (145)
    assert tokens[blank_id] in ("<blk>", "<blank>"), "последний токен словаря — не <blk>"
    return tokens, blank_id


def ensure_model(model_dir: Path) -> Path:
    """Если каталога с моделью нет — качаем snapshot с HF (нужен huggingface_hub)."""
    vocab, model = model_dir / "vocab.txt", model_dir / "model.onnx"
    if vocab.exists() and model.exists():
        return model_dir
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        sys.exit(f"Нет файлов модели в {model_dir}. Скачайте вручную или: pip install huggingface_hub")
    path = Path(snapshot_download("guest363/gigaam-v4-e2e-ctc-int8-onnx"))
    return path


# --------------------------------------------------------------------------- #
#  Мел-фронт (HTK), воспроизводит торчовский MelSpectrogram с параметрами v4
# --------------------------------------------------------------------------- #
def _hz_to_mel(f):
    return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)

def _mel_to_hz(m):
    return 700.0 * (10.0 ** (np.asarray(m) / 2595.0) - 1.0)

def mel_filterbank():
    n_freqs = N_FFT // 2 + 1
    freqs = np.linspace(0.0, SAMPLE_RATE / 2.0, n_freqs)
    mels = np.linspace(_hz_to_mel(F_MIN), _hz_to_mel(F_MAX), N_MELS + 2)
    edges = _mel_to_hz(mels)
    fb = np.zeros((N_MELS, n_freqs), dtype=np.float32)
    for i in range(N_MELS):
        lo, cen, hi = edges[i], edges[i + 1], edges[i + 2]
        up = (freqs - lo) / max(cen - lo, 1e-10)
        down = (hi - freqs) / max(hi - cen, 1e-10)
        fb[i] = np.clip(np.minimum(up, down), 0.0, None)
    return fb

_FB = None  # ленивый кэш фильтрбанка

def log_mel(audio: np.ndarray) -> np.ndarray:
    """audio: float32 mono 16k -> log-mel [T, 64], T = 1 + (len-320)//160."""
    global _FB
    audio = np.ascontiguousarray(audio, dtype=np.float32)
    n_frames = 1 + (len(audio) - N_FFT) // HOP
    if n_frames < 1:
        raise ValueError(f"аудио короче окна {N_FFT} отсчётов ({N_FFT / SAMPLE_RATE:.3f} c)")
    win = np.hanning(N_FFT + 1)[:-1].astype(np.float32)   # периодический hann
    frames = np.lib.stride_tricks.sliding_window_view(audio, N_FFT)[::HOP][:n_frames]
    spec = (np.abs(np.fft.rfft(frames * win, n=N_FFT)) ** 2.0).astype(np.float32)
    if _FB is None:
        _FB = mel_filterbank()
    mel = spec @ _FB.T
    return np.log(np.maximum(mel, CLAMP)).astype(np.float32)


# --------------------------------------------------------------------------- #
#  ONNX-сессия
# --------------------------------------------------------------------------- #
def load_session(model_path: Path):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    # граф уже оптимизирован автором сборки; EXTENDED даёт быструю загрузку (~1 c)
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED
    opts.intra_op_num_threads = 8
    sess = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
    return sess


def run_encoder(sess, audio: np.ndarray) -> np.ndarray:
    """audio float32 mono 16k -> log_probs [T_out, 146] (до argmax!)."""
    feats = log_mel(audio)                                    # [T, 64]
    feeds = {
        "features": np.transpose(feats)[None].astype(np.float32),   # [B, 64, T] для этой сборки
        "feature_lengths": np.array([feats.shape[0]], dtype=np.int64),
    }
    log_probs = sess.run(None, feeds)[0][0]
    return log_probs


# --------------------------------------------------------------------------- #
#  CTC greedy + сборка слов с таймкодами и уверенностью
# --------------------------------------------------------------------------- #
def greedy_tokens(log_probs, tokens, blank_id):
    """CTC greedy без артефактов: убрать blank, затем повторы подряд.
    Возвращает [(token_id, frame_index), ...]."""
    # CTC: сначала схлопываем повторы ПОДРЯД по сырой последовательности (blank её разделяет),
    # затем убираем blank. Обратный порядок склеил бы «с, blank, с» в одно «с».
    best = log_probs.argmax(-1)
    out, prev = [], None
    for frame, tok in enumerate(best.tolist()):
        if tok != prev and tok != blank_id:
            out.append((int(tok), frame))
        prev = tok
    return out


def build_words(decoded, log_probs, tokens):
    """[(tok_id, frame)] -> (full_text, список слов с таймкодами и уверенностью).
    Уверенность слова — геометрическое среднее exp(log_prob) его токенов."""
    SPACE = " " if " " in tokens.values() else ""   # tokens — словарь id→токен; пробел под индексом 0
    words, cur = [], None
    for tok_id, frame in decoded:
        tok = tokens[tok_id]
        if tok == SPACE:
            if cur is not None:
                words.append(cur)
                cur = None
            continue
        if cur is None:
            cur = {"text": "", "first": frame, "last": frame, "logps": []}
        cur["text"] += tok
        cur["last"] = frame
        cur["logps"].append(float(log_probs[frame, tok_id]))
    if cur is not None:
        words.append(cur)

    out = []
    for w in words:
        out.append({
            "word": w["text"],
            "start": round(w["first"] * FRAME_SEC, 3),
            "end": round((w["last"] + 1) * FRAME_SEC, 3),
            "confidence": round(float(np.exp(np.mean(w["logps"]))), 4),
        })
    # пробельный токен в словаре пустой: собираем текст из готовых слов, а не из токенов
    text = " ".join(w["word"] for w in out)
    return text, out


def transcribe(sess, audio, tokens, blank_id):
    log_probs = run_encoder(sess, audio)
    decoded = greedy_tokens(log_probs, tokens, blank_id)
    text, words = build_words(decoded, log_probs, tokens)
    return {
        "text": text,
        "words": words,
        "frames": int(log_probs.shape[0]),
        "audio_sec": round(len(audio) / SAMPLE_RATE, 3),
    }


# --------------------------------------------------------------------------- #
#  Аудио
# --------------------------------------------------------------------------- #
def load_audio(path: Path) -> np.ndarray:
    try:
        import soundfile as sf
        audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except ImportError:
        import wave
        with wave.open(str(path), "rb") as w:
            sr = w.getframerate()
            n = w.getnframes()
            raw = w.readframes(n)
            mono = w.getnchannels() == 1
            dt = {1: np.uint8, 2: np.int16, 4: np.int32}.get(w.getsampwidth())
            if dt is None:
                sys.exit(f"Размер отсчёта {w.getsampwidth()} байта не поддерживается: переделайте файл в 16-bit PCM.")
            audio = np.frombuffer(raw, dtype=dt).astype(np.float32)
            audio = (audio - 128.0) / 128.0 if dt is np.uint8 else audio / float(np.abs(np.iinfo(dt).max))
            audio = audio[:, None]
    if sr != SAMPLE_RATE:
        sys.exit(f"частота {sr} Гц ≠ 16 000 Гц — пересемплируйте файл (ffmpeg -i in -ar 16000 out.wav)")
    if audio.shape[1] > 1:
        audio = audio.mean(axis=1, keepdims=True)
    return audio[:, 0].copy()


# --------------------------------------------------------------------------- #
#  CLI
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="GigaAM v4 e2e CTC: текст + таймкоды + уверенность слов")
    ap.add_argument("audio", type=Path, help="wav/flac (моно 16 кГц предпочтительно)")
    ap.add_argument("--model-dir", type=Path, default=Path("./gigaam-v4-e2e-ctc-int8-onnx"))
    ap.add_argument("--min-conf", type=float, default=None,
                    help="порог уверенности: слова ниже помечаются флагом low_conf")
    ap.add_argument("--out", type=Path, default=None, help="сохранить JSON в файл")
    args = ap.parse_args()

    model_dir = ensure_model(args.model_dir)
    tokens, blank_id = load_vocab(model_dir / "vocab.txt")
    sess = load_session(model_dir / "model.onnx")

    audio = load_audio(args.audio)
    if len(audio) > MAX_SEC * SAMPLE_RATE:
        print(f"[внимание] запись {len(audio)/SAMPLE_RATE:.1f} c > {MAX_SEC:.0f} c: "
              "в ансамбле пропускайте её через VAD-нарезку до этого модуля", file=sys.stderr)

    res = transcribe(sess, audio, tokens, blank_id)
    if args.min_conf is not None:
        for w in res["words"]:
            w["low_conf"] = w["confidence"] < args.min_conf

    payload = json.dumps(res, ensure_ascii=False, indent=2)
    print(payload)
    if args.out:
        args.out.write_text(payload, encoding="utf-8")
        print(f"[ok] сохранено: {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()

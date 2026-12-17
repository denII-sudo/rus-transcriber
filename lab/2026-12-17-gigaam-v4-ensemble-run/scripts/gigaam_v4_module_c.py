#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gigaam_v4_module_c.py — модуль C ансамбля: арбитр взвешенного голосования.

Вход:
  * result_a.json — выход модуля A (guest363 CTC, e2e): words[word,start,end,confidence];
    confidence — градуированная (среднее exp(log_prob) токенов слова, из решётки).
  * result_b.json — выход модуля B (ai-babai RNN-T): головы e2e и raw;
    confidence — прокси (согласованность голов, 0..1), joint спрятан в advance-графе.

Что делает (по разделу 7 отчёта, шаги 5–7):
  * Нормализует слова (регистр, пунктуация, ё→е, числа прописью ↔ цифры) —
    чтобы сравнивать СОДЕРЖАНИЕ, а не формат.
  * Выравнивает слова B на решётку A: Needleman–Wunsch по нормализованным словам
    с ограничением «совпадение требует временного перекрытия» (решётка A — счётная
    доска, слова B проецируются на её таймкоды).
  * raw-проверка: если спорное слово B-e2e совпадает по норме со словом B-raw,
    которое равно слову A — содержательное разногласие снято (расходились только
    регистр/пунктуация/формат числа).
  * Голосование с весами: голос A = confidence (градуированная), голос B =
    прокси × b-weight (прокси грубый — вес по умолчанию 0.5). Побеждает больший
    суммарный вес; при равенстве — слово A (решётка-эталон), статус review.
  * Слова без пары: a_only (B потерял) и b_only (A потерял) — включаются в текст,
    помечаются по весу.
  * Полнотекстовый контроль: сегменты (паузы > 2 c) с разногласием выше порога
    (по умолчанию 0.20, либо вдвое выше среднего по записи) помечается needs_review.

Выход: JSON {text, words, segments, stats, meta} — печатается в stdout и/или в файл.

Зависимости: только стандартная библиотека Python 3.9+.
Запуск:
  python gigaam_v4_module_c.py result_a.json result_b.json --out final.json
  python gigaam_v4_module_c.py --selftest      # встроенные проверки на синтетике
"""
from __future__ import annotations

import argparse
import json
import re
import sys

# --- константы выравнивания (NW) ---
MATCH, SUB, SUB_FAR, GAP, NEG = 2.0, -0.5, -1.2, -1.0, -1e9

_NUM_WORDS = {
    "ноль": 0, "один": 1, "одно": 1, "одна": 1, "два": 2, "две": 2, "три": 3,
    "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
    "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13,
    "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17,
    "восемнадцать": 18, "девятнадцать": 19, "двадцать": 20, "тридцать": 30,
    "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70,
    "восемьдесят": 80, "девяносто": 90, "сто": 100, "двести": 200, "триста": 300,
    "четыреста": 400, "пятьсот": 500, "шестьсот": 600, "семьсот": 700,
    "восемьсот": 800, "девятьсот": 900, "тысяча": 1000, "тысячи": 1000,
    "тысяч": 1000, "миллион": 10**6, "миллиона": 10**6, "миллионов": 10**6,
}

TH = {"min_vote": 1.0, "b_weight": 0.5, "overlap_min": 0.30,
      "disagree_max": 0.20, "segment_pause": 2.0, "a_only_min": 0.75,
      "margin": 0.10}


# ------------------------------------------------------------ нормализация

def norm_word(w: str) -> str:
    """Каноническая форма слова: регистр, пунктуация, ё→е, числа прописью→цифры."""
    s = (w or "").lower().replace("ё", "е")
    s = re.sub(r"[^\w\s]", "", s, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s).strip()
    return str(_NUM_WORDS.get(s, s))


def as_word(d: dict) -> dict:
    return {"word": str(d.get("word", "")),
            "start": float(d.get("start", 0.0)),
            "end": float(d.get("end", 0.0)),
            "confidence": float(d.get("confidence", 0.0))}


def overlap(a: dict, b: dict) -> float:
    """Перекрытие интервалов, нормированное на более короткий (0..1)."""
    inter = min(a["end"], b["end"]) - max(a["start"], b["start"])
    if inter <= 0:
        return 0.0
    return inter / max(min(a["end"] - a["start"], b["end"] - b["start"]), 1e-6)


# -------------------------------------------------------------- выравнивание

def align(A: list, B: list, overlap_min: float) -> list:
    """Needleman-Wunsch по нормализованным словам.

    MATCH требует временного перекрытия >= overlap_min (слова живут на одной
    решётке кадров 40 мс, сдвиги больше ~кадра — это разные слова). Субstitution
    без перекрытия тоже допустим, но с большим штрафом (SUB_FAR): он дешевле,
    чем del+ins, и спасает выравнивание при мелком смещении таймкодов на стыках
    кусков, но проигрывает честному совпадению.

    Возвращает список операций: ("match"|"sub", i, j) | ("del", i, None) | ("ins", None, j).
    """
    n, m = len(A), len(B)
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    bt = [[None] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        dp[i][0], bt[i][0] = dp[i - 1][0] + GAP, "del"
    for j in range(1, m + 1):
        dp[0][j], bt[0][j] = dp[0][j - 1] + GAP, "ins"

    normA = [norm_word(w["word"]) for w in A]
    normB = [norm_word(w["word"]) for w in B]

    for i in range(1, n + 1):
        row, prev_row = dp[i], dp[i - 1]
        for j in range(1, m + 1):
            ov = overlap(A[i - 1], B[j - 1])
            if normA[i - 1] == normB[j - 1] and ov >= overlap_min:
                sub_s = MATCH
            elif ov >= overlap_min:
                sub_s = SUB
            else:
                sub_s = SUB_FAR
            best, op = prev_row[j - 1] + sub_s, "sub"
            if prev_row[j] + GAP > best:
                best, op = prev_row[j] + GAP, "del"
            if row[j - 1] + GAP > best:
                best, op = row[j - 1] + GAP, "ins"
            dp[i][j], bt[i][j] = best, op

    ops, i, j = [], n, m
    while i > 0 or j > 0:
        op = bt[i][j]
        if op == "sub":
            # тот же критерий, что при счёте: совпадение требует и равного слова, и перекрытия
            ov = overlap(A[i - 1], B[j - 1])
            kind = "match" if normA[i - 1] == normB[j - 1] and ov >= overlap_min else "sub"
            ops.append((kind, i - 1, j - 1)); i -= 1; j -= 1
        elif op == "del":
            ops.append(("del", i - 1, None)); i -= 1
        elif op == "ins":
            ops.append(("ins", None, j - 1)); j -= 1
        else:  # (0,0)
            break
    ops.reverse()
    return ops


# ---------------------------------------------------- raw-проверка внутри B

def map_raw_to_e2e(words_e2e: list, words_raw: list) -> dict:
    """Для каждого слова e2e — индекс лучшего по перекрытию слова raw (>= 0.5)."""
    res = {}
    for j, we in enumerate(words_e2e):
        best, best_ov = None, 0.0
        for k, wr in enumerate(words_raw):
            ov = overlap(we, wr)
            if ov > best_ov:
                best, best_ov = k, ov
        if best is not None and best_ov >= 0.5:
            res[j] = best
    return res


# ---------------------------------------------------------------- голосование

def arbitrate(words_a, words_b_e2e, words_b_raw, th: dict, debug: bool = False) -> dict:
    words_a = [as_word(w) for w in (words_a or [])]
    words_e = [as_word(w) for w in (words_b_e2e or [])]
    words_r = [as_word(w) for w in (words_b_raw or [])]
    raw_map = map_raw_to_e2e(words_e, words_r) if words_r else {}

    ops = align(words_a, words_e, th["overlap_min"])
    if debug:
        from collections import Counter
        print(f"[align] операции: {dict(Counter(o[0] for o in ops))}")

    out, i, j = [], 0, 0
    for kind, ai, bj in ops:
        if kind == "match":
            a, b = words_a[ai], words_e[bj]
            va = a["confidence"]
            vb = b["confidence"] * th["b_weight"]
            if bj in raw_map and norm_word(words_r[raw_map[bj]]["word"]) == norm_word(a["word"]):
                vb = th["b_weight"]  # raw-голова подтвердила содержание
            weight = va + vb
            rec = {"word": a["word"], "start": a["start"], "end": a["end"],
                   "status": "agreed", "kind": "same", "source": "A+B",
                   "votes": {"a": round(va, 4), "b": round(vb, 4)},
                   "weight": round(weight, 4),
                   "needs_review": weight < th["min_vote"]}
            if rec["needs_review"]:
                rec["status"] = "review"
            out.append(rec); i += 1; j += 1

        elif kind == "sub":
            a, b = words_a[ai], words_e[bj]
            va = a["confidence"]
            vb = b["confidence"] * th["b_weight"]
            raw_word = norm_word(words_r[raw_map[bj]]["word"]) if bj in raw_map else None
            # raw подтверждает A только если и e2e-голова с ним согласна: иначе модель спорит сама
            # с собой, и снимать сомнение третьим голосом нельзя
            raw_confirms = raw_word is not None and raw_word == norm_word(a["word"]) \
                and raw_word == norm_word(b["word"])
            if raw_confirms:
                vb = th["b_weight"]
            if va > vb:
                winner, alt, winner_src = a["word"], b["word"], "A"
            elif vb > va:
                winner, alt, winner_src = b["word"], a["word"], "B"
            else:
                winner, alt, winner_src = a["word"], b["word"], "tie->A"
            # raw-подтверждение = содержательное расхождение снято третьим голосом
            bad = (not raw_confirms) and abs(va - vb) < th["margin"]
            rec = {"word": winner, "start": a["start"], "end": a["end"],
                   "status": "review" if bad else "substituted", "kind": "diff",
                   "source": winner_src,
                   "votes": {"a": round(va, 4), "b": round(vb, 4)},
                   "weight": round(max(va, vb), 4), "alt": alt,
                   "needs_review": bad}
            if raw_confirms:
                rec["raw_confirms"] = True
            out.append(rec); i += 1; j += 1

        elif kind == "del":
            a = words_a[ai]
            rec = {"word": a["word"], "start": a["start"], "end": a["end"],
                   "status": "a_only", "source": "A",
                   "votes": {"a": round(a["confidence"], 4), "b": 0.0},
                   "weight": round(a["confidence"], 4),
                   "needs_review": a["confidence"] < th["a_only_min"]}
            out.append(rec); i += 1

        else:  # ins
            b = words_e[bj]
            rec = {"word": b["word"], "start": b["start"], "end": b["end"],
                   "status": "b_only", "source": "B",
                   "votes": {"a": 0.0, "b": round(b["confidence"] * th["b_weight"], 4)},
                   "weight": round(b["confidence"] * th["b_weight"], 4),
                   "needs_review": (b["confidence"] * th["b_weight"]) < th["min_vote"]}
            out.append(rec); j += 1

    return {"words": out, "stats": {}, "segments": []}


# ------------------------------------------------- сегменты и полнотекстовый контроль

def build_segments(final: dict, pause: float, th: dict) -> list:
    """Сегменты = последовательности слов, разделённые паузами > pause секунд."""
    segs, cur = [], []
    for w in final["words"]:
        if cur and w["start"] - cur[-1]["end"] > pause:
            segs.append(cur); cur = []
        cur.append(w)
    if cur:
        segs.append(cur)

    result = []
    for seg in segs:
        # WER разногласий: (замены + вставки B + пропуски) / max(слова A, слова B)
        s = sum(1 for w in seg if w.get("kind") == "diff")
        i2 = sum(1 for w in seg if w["status"] == "b_only")
        d = sum(1 for w in seg if w["status"] == "a_only")
        n_a = sum(1 for w in seg if w["votes"]["a"] > 0)
        n_b = sum(1 for w in seg if w["votes"]["b"] > 0)
        denom = max(n_a, n_b, 1)
        disagree = round((s + i2 + d) / denom, 4)
        result.append({"start": seg[0]["start"], "end": seg[-1]["end"],
                       "n_words": len(seg), "disagreement": disagree,
                       "subs": s, "ins": i2, "dels": d,
                       "needs_review": False})
    global_mean = (round(sum(x["disagreement"] for x in result) / len(result), 4)
                   if result else 0.0)
    for seg in result:
        seg["needs_review"] = (seg["disagreement"] >= th["disagree_max"]
                               or (global_mean > 0 and seg["disagreement"] >= 2 * global_mean
                                   and seg["disagreement"] > 0.05))
        if seg["needs_review"]:
            for w in final["words"]:
                if w["start"] >= seg["start"] and w["end"] <= seg["end"]:
                    w["needs_review"] = True
    final["segments"] = result
    return global_mean


# ------------------------------------------------------------------- пайплайн

def load_inputs(a_path, b_path):
    try:
        A = json.load(open(a_path, encoding="utf-8"))
        B = json.load(open(b_path, encoding="utf-8"))
    except FileNotFoundError as e:
        sys.exit(f"файл не найден: {e.filename}")
    except json.JSONDecodeError as e:
        sys.exit(f"битый JSON: {e}")

    if not isinstance(A.get("words"), list):
        sys.exit(f"{a_path}: нет списка 'words' — это точно выход модуля A?")
    if not (isinstance(B.get("e2e"), dict) and isinstance(B["e2e"].get("words"), list)):
        sys.exit(f"{b_path}: нет 'e2e.words' — это точно выход модуля B? "
                 "Модуль B пишет ключи e2e/raw; для входа годится только его JSON.")
    return A, B


def run(a_path, b_path, out, th, debug=False):
    A, B = load_inputs(a_path, b_path)
    raw = B.get("raw", {}).get("words") if isinstance(B.get("raw"), dict) else None
    final = arbitrate(A["words"], B["e2e"]["words"], raw, th, debug)
    mean_dis = build_segments(final, th["segment_pause"], th)

    stats = {"words_total": len(final["words"]),
             "agreed": sum(1 for w in final["words"] if w["status"] == "agreed"),
             "substituted": sum(1 for w in final["words"] if w["status"] == "substituted"),
             "review": sum(1 for w in final["words"] if w["status"] == "review"),
             "a_only": sum(1 for w in final["words"] if w["status"] == "a_only"),
             "b_only": sum(1 for w in final["words"] if w["status"] == "b_only"),
             "needs_review_words": sum(1 for w in final["words"] if w["needs_review"]),
             "mean_disagreement": mean_dis,
             "flagged_segments": sum(1 for s in final["segments"] if s["needs_review"])}
    final["stats"] = stats
    final["text"] = " ".join(w["word"] for w in final["words"])
    final["meta"] = {
        "module": "gigaam_v4_module_c",
        "a_file": a_path, "b_file": b_path,
        "thresholds": th,
        "a_text": A.get("text", ""), "b_text": B["e2e"].get("text", ""),
        "b_meta": B.get("meta", {}),
        "notes": ["голос A — градуированная уверенность из log_probs (guest363); "
                  "голос B — прокси согласованности голов x b-weight (ai-babai)",
                  "при равенстве весов побеждает слово A: решётка CTC — счётная доска"],
    }

    payload = json.dumps(final, ensure_ascii=False, indent=2)
    print(payload)
    print(f"\n[итог] слов: {stats['words_total']}, согласовано: {stats['agreed']}, "
          f"заменено: {stats['substituted']}, на ревью: {stats['review']}, "
          f"a_only: {stats['a_only']}, b_only: {stats['b_only']}, "
          f"сегментов с флагом: {stats['flagged_segments']}", file=sys.stderr)
    if out:
        open(out, "w", encoding="utf-8").write(payload)
        print(f"[ok] сохранено: {out}", file=sys.stderr)
    return final


# ------------------------------------------------------------------- selftest

def _w(word, start, end, conf):
    return {"word": word, "start": start, "end": end, "confidence": conf}


def selftest() -> int:
    """Синтетические сценарии, повторяющие тесты модулей A/B. 0 = все прошли."""
    th = dict(TH)
    ok = True

    def check(name, cond):
        nonlocal ok
        print(f"[{'PASS' if cond else 'FAIL'}] {name}")
        ok = ok and cond

    # 1: полное согласие; различия формата (регистр/пунктуация/цифра vs слово) снимаются нормой
    A = {"text": "Привет, мир! 5 пунктов.", "words": [_w("Привет,", 0.0, 0.4, 0.98),
                                                      _w("мир!", 0.4, 0.8, 0.97),
                                                      _w("5", 0.8, 1.2, 0.96),
                                                      _w("пунктов.", 1.2, 1.8, 0.95)]}
    B = {"e2e": {"words": [_w("привет", 0.0, 0.4, 1.0), _w("мир", 0.4, 0.8, 1.0),
                           _w("пять", 0.8, 1.2, 1.0), _w("пунктов", 1.2, 1.8, 1.0)]},
         "raw": {"words": [_w("привет", 0.0, 0.4, 1.0), _w("мир", 0.4, 0.8, 1.0),
                           _w("пять", 0.8, 1.2, 1.0), _w("пунктов", 1.2, 1.8, 1.0)]}}
    r = arbitrate(A["words"], B["e2e"]["words"], B["raw"]["words"], th)
    check("1a: все слова согласованы", all(w["status"] == "agreed" for w in r["words"]))
    check("1b: цифра 5 == слово 'пять' по норме", norm_word("5") == norm_word("пять"))
    check("1c: ни одно слово не в ревью", not any(w["needs_review"] for w in r["words"]))

    # 2: спорное слово — B побеждает при слабой уверенности A, A — при сильной
    A2 = {"words": [_w("модель", 0.0, 0.4, 0.40), _w("гравитация", 0.4, 0.9, 0.95)]}
    B2 = {"e2e": {"words": [_w("модаль", 0.0, 0.4, 1.0), _w("граветация", 0.4, 0.9, 1.0)]},
          "raw": {"words": [_w("модаль", 0.0, 0.4, 1.0), _w("гравитация", 0.4, 0.9, 1.0)]}}
    r2 = arbitrate(A2["words"], B2["e2e"]["words"], B2["raw"]["words"], th)
    check("2a: при confA=0.40 побеждает B ('модаль')",
          r2["words"][0]["word"] == "модаль" and r2["words"][0]["source"] == "B")
    check("2b: при confA=0.95 побеждает A ('гравитация')",
          r2["words"][1]["word"] == "гравитация" and r2["words"][1]["source"] == "A")
    # tie -> слово A, статус review
    A3 = {"words": [_w("шум", 0.0, 0.4, 0.50)]}
    B3 = {"e2e": {"words": [_w("шумь", 0.0, 0.4, 1.0)]}, "raw": {"words": [_w("шумь", 0.0, 0.4, 1.0)]}}
    r3 = arbitrate(A3["words"], B3["e2e"]["words"], B3["raw"]["words"], th)
    check("2b+: уверенная замена A (отрыв > margin) без ревью",
          r2["words"][1]["status"] == "substituted" and not r2["words"][1]["needs_review"])
    check("2c: ничья весов -> слово A, статус review",
          r3["words"][0]["word"] == "шум" and r3["words"][0]["status"] == "review")

    # 3: raw-проверка снимает формальное расхождение
    A4 = {"words": [_w("метро", 0.0, 0.5, 0.80)]}
    B4 = {"e2e": {"words": [_w("Метро,", 0.0, 0.5, 1.0)]},
          "raw": {"words": [_w("метро", 0.0, 0.5, 1.0)]}}
    r4 = arbitrate(A4["words"], B4["e2e"]["words"], B4["raw"]["words"], th)
    check("3: norm совпал -> agreed даже без совпадения поверхностей",
          r4["words"][0]["status"] == "agreed")

    # 4: вставка и пропуск
    A5 = {"words": [_w("привет", 0.0, 0.4, 0.95), _w("конец", 1.0, 1.4, 0.93)]}
    B5 = {"e2e": {"words": [_w("привет", 0.0, 0.4, 1.0), _w("странник", 0.4, 0.9, 1.0),
                            _w("конец", 1.0, 1.4, 1.0)]},
          "raw": {"words": [_w("привет", 0.0, 0.4, 1.0), _w("странник", 0.4, 0.9, 1.0),
                            _w("конец", 1.0, 1.4, 1.0)]}}
    r5 = arbitrate(A5["words"], B5["e2e"]["words"], B5["raw"]["words"], th)
    st = [w["status"] for w in r5["words"]]
    check("4: b_only между словами A вставлен", st == ["agreed", "b_only", "agreed"])
    check("4b: b_only помечен на ревью (вес < min_vote)",
          r5["words"][1]["needs_review"])

    # 5: сегменты — разногласие выше порога даёт needs_review
    final = {"words": [dict(w, needs_review=w.get("needs_review", False))
                       for w in arbitrate(A2["words"], B2["e2e"]["words"],
                                          B2["raw"]["words"], th)["words"]]}
    build_segments(final, th["segment_pause"], th)
    check("5: сегмент с заменой помечен needs_review",
          any(s["needs_review"] for s in final["segments"]))

    # 6: пустые входы не роняют пайплайн
    r6 = arbitrate([], [{"word": "тишина", "start": 0.0, "end": 0.5, "confidence": 1.0}],
                   [{"word": "тишина", "start": 0.0, "end": 0.5, "confidence": 1.0}], th)
    check("6: пустой A -> b_only, без исключений",
          r6["words"][0]["status"] == "b_only")

    print("\nselftest:", "ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" if ok else "ЕСТЬ ПРОВАЛЫ")
    return 0 if ok else 1


# ------------------------------------------------------------------------ CLI

def main():
    ap = argparse.ArgumentParser(
        description="Модуль C ансамбля: выравнивание и взвешенное голосование A vs B")
    ap.add_argument("a_json", nargs="?", help="JSON модуля A (guest363 CTC)")
    ap.add_argument("b_json", nargs="?", help="JSON модуля B (ai-babai RNN-T)")
    ap.add_argument("--out", default=None, help="сохранить итоговый JSON в файл")
    ap.add_argument("--min-vote", type=float, default=TH["min_vote"],
                    help="порог суммарного веса для ревью (по умолчанию 1.0)")
    ap.add_argument("--b-weight", type=float, default=TH["b_weight"],
                    help="вес прокси-уверенности B (0.5: прокси грубый)")
    ap.add_argument("--overlap-min", type=float, default=TH["overlap_min"])
    ap.add_argument("--margin", type=float, default=TH["margin"],
                    help="порог близости весов в споре: меньше margin -> review (0.10)")
    ap.add_argument("--disagree-max", type=float, default=TH["disagree_max"],
                    help="порог разногласий сегмента (0.20)")
    ap.add_argument("--segment-pause", type=float, default=TH["segment_pause"])
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--selftest", action="store_true",
                    help="прогнать встроенные проверки на синтетике и выйти")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(selftest())
    if not (args.a_json and args.b_json):
        ap.error("нужны JSON модуля A и модуля B (или --selftest)")

    th = dict(TH, min_vote=args.min_vote, b_weight=args.b_weight,
              overlap_min=args.overlap_min, disagree_max=args.disagree_max,
              segment_pause=args.segment_pause, margin=args.margin)
    run(args.a_json, args.b_json, args.out, th, args.debug)


if __name__ == "__main__":
    main()

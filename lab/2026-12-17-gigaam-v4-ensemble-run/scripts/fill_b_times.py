"""Заполнить времена слов модуля B по выравниванию с модулем A (у B в этой сборке нет времени слов).

Тексты B не меняются: только start/end. Совпавшие по нормализованному тексту слова берут время A,
остальные получают интерполяцию между соседями (или край A). Это подмена времени для слов, которых
CTC не увидела, и она помечается полем time_source = "aligned" / "interpolated".
"""
import argparse, difflib, json, re


def norm(w):
    return re.sub(r"[^\w]+", "", w.lower(), flags=re.UNICODE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("a_json")
    ap.add_argument("b_json")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    A = json.load(open(args.a_json, encoding="utf-8"))["words"]
    B = json.load(open(args.b_json, encoding="utf-8"))
    for head in ("e2e", "raw"):
        words = (B.get(head) or {}).get("words") or []
        if not words:
            continue
        an = [norm(w["word"]) for w in A]
        bn = [norm(w["word"]) for w in words]
        sm = difflib.SequenceMatcher(a=an, b=bn, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                for k in range(j2 - j1):
                    words[j1 + k]["start"] = A[i1 + k]["start"]
                    words[j1 + k]["end"] = A[i1 + k]["end"]
                    words[j1 + k]["time_source"] = "aligned"
            elif tag in ("replace", "insert"):
                lo = A[i1 - 1]["end"] if i1 > 0 else 0.0
                hi = A[i1]["start"] if i1 < len(A) else (A[-1]["end"] if A else 0.0)
                n = j2 - j1
                span = max(hi - lo, 0.0)
                step = span / max(n, 1)
                for k in range(n):
                    words[j1 + k]["start"] = round(lo + k * step, 3)
                    words[j1 + k]["end"] = round(lo + (k + 1) * step, 3)
                    words[j1 + k]["time_source"] = "interpolated"
    B.setdefault("meta", {})["times_note"] = ("времена слов B заполнены по выравниванию с A: aligned — "
                                             "совпало с CTC, interpolated — слово есть только у B")
    json.dump(B, open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    n = {k: sum(1 for w in (B.get(h) or {}).get("words") or [] if w.get("time_source") == k)
         for h in ("e2e", "raw") for k in ("aligned", "interpolated")}
    print("ok:", args.out, "| счётчики:", n)


if __name__ == "__main__":
    main()

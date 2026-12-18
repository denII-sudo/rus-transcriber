"""Чистые решения для сопоставления голосов; вычисление отпечатков остаётся снаружи."""


def match_scores(scores, minimum, margin):
    """Сопоставить каждый кластер с профилем по заранее вычисленным сходствам."""
    out = {}
    for label, candidates in scores.items():
        sims = sorted(((float(score), name) for name, score in candidates.items()), reverse=True)
        if not sims:
            continue
        best = sims[0]
        second = sims[1][0] if len(sims) > 1 else -1.0
        if best[0] >= minimum and best[0] - second >= margin:
            out[label] = (best[1], round(best[0], 3))
    return out

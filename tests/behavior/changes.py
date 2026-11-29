"""Шаг CI «Behavior changes» (план правил кодом, Б.5): изменения эталонов поведения между базой PR и его головой.

    python -B tests/behavior/changes.py [--base HEAD^1] [--head HEAD]

- печатает по каждому изменённому эталону «+N −M строк» и дифф — в журнал и в сводку задания
  (`GITHUB_STEP_SUMMARY`, если задана);
- в PR (`GITHUB_EVENT_NAME=pull_request` или `--pr`; описание PR — в `PR_BODY`, только через переменную
  окружения: текст недоверенный) падает с кодом 1, если изменённый или удалённый эталон не назван в разделе «Изменение поведения» описания PR с фразой, почему
  так правильно;
- удалённый эталон — ослабление проверки (R-07): даже названный в разделе, он отмечается предупреждением
  «нужно слово владельца» (Б.6);
- новый эталон (в базе его нет) не требует раздела: дифф «до» пуст, приёмка смотрит его глазами (Б.5, п. 4);
- вне PR (push, расписание) только печатает.

Метка «[Ч]» в заголовке эталона — изменение «у человека»: перепроверка по правилу 26 обязательна (Б.6).
Программу не импортирует; git — только локально (diff, show)."""
import argparse
import os
import re
import subprocess
import sys

GOLDEN_DIR = "tests/behavior/golden/"
SECTION = "Изменение поведения"
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ID = re.compile(r"\bS\d{2}\b")


def git(*args):
    p = subprocess.run(["git", "-c", "core.quotePath=false", *args], capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.decode('utf-8', 'replace').strip()}")
    return p.stdout.decode("utf-8")


def changed(base, head):
    """[(статус A|M|D, ID)] эталонов, изменённых между base и head (без учёта переименований)."""
    out = []
    for line in git("diff", "--no-renames", "--name-status", base, head, "--", GOLDEN_DIR).splitlines():
        status, _, path = line.partition("\t")
        if path.startswith(GOLDEN_DIR) and path.endswith(".txt"):
            out.append((status[:1], path[len(GOLDEN_DIR):-len(".txt")]))
    return sorted(out, key=lambda r: r[1])


def section_lines(body):
    """Строки раздела «Изменение поведения» описания PR (заголовок Markdown любого уровня; раздел — до следующего
    заголовка того же или более высокого уровня). Раздела нет — []."""
    lines, level, out = (body or "").replace("\r\n", "\n").split("\n"), None, []
    for line in lines:
        m = _HEADING.match(line)
        if m:
            if level is not None and len(m.group(1)) <= level:
                break
            if level is None and m.group(2).strip().rstrip(":").casefold() == SECTION.casefold():
                level = len(m.group(1))
                continue
        if level is not None:
            out.append(line)
    return out


def explained(body):
    """ID сценариев, названных в разделе «Изменение поведения» с объяснением: в строке с ID, кроме ID, есть
    не меньше трёх слов (одна фраза «почему так правильно»)."""
    ids = set()
    for line in section_lines(body):
        found = _ID.findall(line)
        if found and len(re.findall(r"[^\W\d_]{2,}", _ID.sub(" ", line))) >= 3:
            ids.update(found)
    return ids


def human_flag(text):
    first = (text or "").split("\n", 1)[0]
    return first.rstrip().endswith("[Ч]")


def counts(diff_text):
    plus = sum(1 for line in diff_text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    minus = sum(1 for line in diff_text.splitlines() if line.startswith("-") and not line.startswith("---"))
    return plus, minus


def verdict(rows, body, in_pr):
    """rows — [(статус, ID, дифф, заголовок «у человека»)] -> (код, [(уровень, сообщение)])."""
    notes, code = [], 0
    named = explained(body) if in_pr else set()
    for status, sid, _diff, human in rows:
        if status == "A":
            notes.append(("notice", f"{sid}: новый эталон — смотреть глазами (Б.5, п. 4)"))
            continue
        if status == "D":
            notes.append(("warning", f"{sid}: эталон удалён — ослабление проверки, нужно слово владельца (Б.6)"))
        if human:
            notes.append(("warning", f"{sid}: изменение «у человека» [Ч] — перепроверка по правилу 26 (Б.6)"))
        if in_pr and sid not in named:
            code = 1
            notes.append(("error", f"{sid}: эталон {'удалён' if status == 'D' else 'изменён'}, а в описании PR нет "
                                   f"раздела «{SECTION}» со строкой «{sid} — почему так правильно»"))
    return code, notes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="HEAD^1")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--pr", action="store_true", help="проверять раздел описания PR (в CI — по событию)")
    a = ap.parse_args(argv)
    in_pr = a.pr or os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")        # журнал CI — UTF-8 при любой кодовой странице консоли
    rows, summary = [], [f"### Behavior changes ({a.base} → {a.head})", ""]
    for status, sid in changed(a.base, a.head):
        path = f"{GOLDEN_DIR}{sid}.txt"
        diff_text = git("diff", "--no-renames", a.base, a.head, "--", path)
        side = a.base if status == "D" else a.head
        human = human_flag(git("show", f"{side}:{path}"))
        rows.append((status, sid, diff_text, human))
        plus, minus = counts(diff_text)
        kind = {"A": "новый", "D": "удалён", "M": "изменён"}.get(status, status)
        summary += [f"- **{sid}**{' [Ч]' if human else ''}: {kind}, +{plus} −{minus} строк", "",
                    "```diff", diff_text.rstrip("\n"), "```", ""]
    if not rows:
        summary.append("Эталоны поведения не изменились.")
    code, notes = verdict(rows, os.environ.get("PR_BODY", ""), in_pr)
    summary += [""] + [f"- {level}: {text}" for level, text in notes]
    report = "\n".join(summary) + "\n"
    sys.stdout.write(report)
    for level, text in notes:
        print(f"::{level}::{text}")
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(report)
    return code


if __name__ == "__main__":
    sys.exit(main())

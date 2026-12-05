"""automerge.yml: сливается только голова, принятая шлюзом, или её штатное обновление от main.

Зачем: шлюз владельца (ops tools/pr-ready.sh) ставит на принятую голову статус pr-gate/accepted; задание
automerge.yml сливает PR напрямую с привязкой к голове и только если голова принята (docs/ci-automerge.md,
«Сверка принятой головы»). Любой сбой сверки — не сливать. Тест вынимает функции шага из automerge.yml
(до строки «--- main part ---») и запускает их в bash с поддельным gh: GitHub не вызывается, данные синтетические.
Фильтры --jq поддельный gh не исполняет — он отдаёт уже отфильтрованный ответ; проверяется логика оболочки.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "automerge.yml"
STEP = "- name: Update or merge the passing PR"
MARKER = "# --- main part ---"

OWNER = "owner"
BOT = "github-actions[bot]"
H = "a" * 40          # принятая шлюзом голова
U1 = "b" * 40         # обновление H от main
U2 = "c" * 40         # обновление U1 от main
M = "d" * 40          # коммит main
X = "e" * 40          # коммит чужой ветки, не из main
Y = "f" * 40          # коммит в ветку после принятия


def find_bash():
    """Git Bash на Windows (не bash.exe из System32 — это WSL), bash из PATH в остальных системах."""
    if os.name == "nt":
        candidates = []
        git = shutil.which("git")
        if git:
            root = Path(git).resolve().parent.parent
            candidates += [root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"]
        candidates.append(Path(r"C:\Program Files\Git\bin\bash.exe"))
        for c in candidates:
            if c.is_file():
                return str(c)
        return None
    return shutil.which("bash")


BASH = find_bash()


def step_functions():
    """Текст скрипта шага до основной части, без отступа YAML."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == STEP)
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    indent = len(lines[run + 1]) - len(lines[run + 1].lstrip())
    body = []
    for line in lines[run + 1:]:
        if line.strip() == "":
            body.append("")
            continue
        if len(line) - len(line.lstrip()) < indent:
            break
        if line.strip().startswith(MARKER):
            return "\n".join(body)
        body.append(line[indent:])
    raise AssertionError("в шаге automerge.yml нет строки " + MARKER)


def sq(text):
    return "'" + text.replace("'", "'\\''") + "'"


def commit(sha, author, parent1, parent2, committer="web-flow", verified="true", parents="2"):
    """Ответ gh на чтение коммита (после --jq)."""
    return ("api repos/o/r/commits/%s " % sha, "echo %s" % sq(" ".join((author, committer, verified, parents,
                                                                         parent1, parent2))))


def mark(sha, answer):
    return ("api repos/o/r/commits/%s/statuses" % sha, "echo %s" % sq(answer))


def compare_to_main(sha, status):
    return ("api repos/o/r/compare/%s...main " % sha, "echo %s" % status)


@unittest.skipUnless(BASH, "нужен bash (Git Bash на Windows)")
class HeadCheck(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def run_bash(self, answers, body, sweep=""):
        """answers — пары (начало строки аргументов gh, команда bash); первое совпадение отвечает."""
        cases = "\n".join("    %s*) %s ;;" % (sq(prefix), command) for prefix, command in answers)
        script = "\n".join([
            "set -eo pipefail",
            "REPOSITORY=o/r CODE_OWNER=%s GH_TOKEN=t SWEEP=%s UPDATE_TOKEN=''" % (OWNER, sq(sweep)),
            "MAX_ROUNDS=5 WATCH_MINUTES=60 RETRY_SECONDS=300",
            step_functions(),
            # паузы не ждём; зациклившееся наблюдение обрывается с кодом 3
            "SLEEPS=0",
            "sleep() { SLEEPS=$((SLEEPS + 1)); [ \"$SLEEPS\" -lt 100 ] || { echo 'endless loop' >&2; exit 3; }; }",
            "gh() {",
            "  printf '%s\\n' \"$*\" >> gh.log",
            "  case \"$*\" in",
            cases,
            "    *) echo \"unexpected gh $*\" >&2; return 1 ;;",
            "  esac",
            "}",
            "touch gh.log",
            body,
        ]) + "\n"
        (self.tmp / "case.sh").write_text(script, encoding="utf-8", newline="\n")
        result = subprocess.run([BASH, "case.sh"], cwd=self.tmp, capture_output=True, text=True,
                                encoding="utf-8", timeout=60)
        log = (self.tmp / "gh.log").read_text(encoding="utf-8") if (self.tmp / "gh.log").exists() else ""
        return result, log

    def accepted(self, answers, sha):
        result, _ = self.run_bash(answers, "if head_accepted %s; then echo ACCEPTED; else echo REJECTED; fi" % sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip().splitlines()[-1] == "ACCEPTED"

    # --- head_accepted ---

    def test_marked_head_is_accepted(self):
        self.assertTrue(self.accepted([mark(H, "success " + OWNER)], H))

    def test_update_of_marked_head_is_accepted(self):
        answers = [mark(H, "success " + OWNER), mark(U1, "none -"), mark(U2, "none -"),
                   commit(U1, BOT, H, M), commit(U2, OWNER, U1, M), compare_to_main(M, "ahead")]
        self.assertTrue(self.accepted(answers, U1))
        self.assertTrue(self.accepted(answers, U2))

    def test_update_identical_to_main_is_accepted(self):
        answers = [mark(H, "success " + OWNER), mark(U1, "none -"), commit(U1, OWNER, H, M),
                   compare_to_main(M, "identical")]
        self.assertTrue(self.accepted(answers, U1))

    def test_unmarked_commit_after_acceptance_is_rejected(self):
        answers = [mark(Y, "none -"), commit(Y, OWNER, H, "-", committer=OWNER, verified="false", parents="1")]
        self.assertFalse(self.accepted(answers, Y))

    def test_branch_merged_in_not_from_main_is_rejected(self):
        # Слияние чужой ветки через API merges токеном владельца: тот же вид, но второй родитель не из main.
        answers = [mark(H, "success " + OWNER), mark(Y, "none -"), commit(Y, OWNER, H, X),
                   compare_to_main(X, "diverged")]
        self.assertFalse(self.accepted(answers, Y))

    def test_compare_error_is_rejected(self):
        answers = [mark(H, "success " + OWNER), mark(Y, "none -"), commit(Y, OWNER, H, M),
                   ("api repos/o/r/compare/", "return 1")]
        self.assertFalse(self.accepted(answers, Y))

    def test_mark_by_actions_token_is_rejected(self):
        self.assertFalse(self.accepted([mark(H, "success " + BOT), commit(H, OWNER, M, "-", committer=OWNER,
                                                                         parents="1")], H))

    def test_latest_mark_not_success_is_rejected(self):
        self.assertFalse(self.accepted([mark(H, "failure " + OWNER), commit(H, OWNER, M, "-", committer=OWNER,
                                                                           parents="1")], H))

    def test_api_errors_are_rejected(self):
        self.assertFalse(self.accepted([("api repos/o/r/commits/", "return 1")], H))

    def test_update_by_someone_else_or_unsigned_is_rejected(self):
        base = [mark(H, "success " + OWNER), mark(U1, "none -"), compare_to_main(M, "ahead")]
        self.assertFalse(self.accepted(base + [commit(U1, "eve", H, M)], U1))
        self.assertFalse(self.accepted(base + [commit(U1, OWNER, H, M, verified="false")], U1))
        self.assertFalse(self.accepted(base + [commit(U1, OWNER, H, M, committer=OWNER)], U1))

    def test_chain_longer_than_ten_updates_is_rejected(self):
        shas = ["%040x" % (i + 1) for i in range(13)]
        answers = [mark(shas[0], "success " + OWNER)] + [mark(s, "none -") for s in shas[1:]]
        answers += [commit(shas[i], OWNER, shas[i - 1], M) for i in range(1, 13)] + [compare_to_main(M, "ahead")]
        self.assertTrue(self.accepted(answers, shas[10]))
        self.assertFalse(self.accepted(answers, shas[12]))

    def test_update_commit_ok_requires_given_author_and_parent(self):
        answers = [commit(U1, BOT, H, M), compare_to_main(M, "ahead")]
        result, _ = self.run_bash(answers, "\n".join([
            "update_commit_ok %s %s %s && echo OK1" % (U1, H, sq(BOT)),
            "update_commit_ok %s %s %s || echo NO2" % (U1, H, OWNER),
            "update_commit_ok %s %s %s || echo NO3" % (U1, Y, sq(BOT)),
        ]))
        self.assertEqual(result.stdout.split(), ["OK1", "NO2", "NO3"], result.stderr)

    # --- handle_pr / merge_pr / disable_auto ---

    def pr_answers(self, head, auto="false", merge="return 0"):
        return [
            ("pr view 7 --repo o/r --json state ", "cat state"),
            ("pr view 7 --repo o/r --json isDraft ", "echo false"),
            ("pr view 7 --repo o/r --json isCrossRepository ", "echo false"),
            ("pr view 7 --repo o/r --json headRefOid ", "cat head"),
            ("pr view 7 --repo o/r --json mergeStateStatus ", "echo CLEAN"),
            ("pr view 7 --repo o/r --json autoMergeRequest ", "echo %s" % auto),
            ("pr merge 7 --repo o/r --disable-auto", "return 0"),
            ("pr merge 7 --repo o/r --squash --match-head-commit ", merge),
            ("api repos/o/r/compare/main...", "echo 0"),
        ]

    def test_accepted_head_is_merged_directly_with_head_binding(self):
        answers = [mark(H, "success " + OWNER)] + self.pr_answers(H, merge="echo MERGED > state")
        result, log = self.run_bash(answers, "echo OPEN > state; echo %s > head\nhandle_pr 7 %s" % (H, H))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pr merge 7 --repo o/r --squash --match-head-commit " + H, log)
        self.assertNotIn("--auto", log)
        self.assertNotIn("--admin", log)

    def test_unaccepted_head_is_not_merged_and_auto_merge_is_turned_off(self):
        answers = [mark(Y, "none -"), commit(Y, OWNER, H, "-", committer=OWNER, verified="false", parents="1")]
        answers += self.pr_answers(Y, auto="true")
        for sweep in ("", "1"):
            with self.subTest(sweep=sweep):
                (self.tmp / "gh.log").unlink(missing_ok=True)
                result, log = self.run_bash(answers, "echo OPEN > state; echo %s > head\nhandle_pr 7 %s" % (Y, Y),
                                            sweep=sweep)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("--squash", log)
                self.assertIn("pr merge 7 --repo o/r --disable-auto", log)
                self.assertIn("not merged", result.stdout)

    def test_auto_merge_off_is_left_alone(self):
        answers = [mark(Y, "none -"), commit(Y, OWNER, H, "-", committer=OWNER, verified="false", parents="1")]
        answers += self.pr_answers(Y, auto="false")
        result, log = self.run_bash(answers, "echo OPEN > state; echo %s > head\nhandle_pr 7 %s" % (Y, Y))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--disable-auto", log)
        self.assertNotIn("--squash", log)

    def test_new_unaccepted_head_while_watching_turns_off_auto_merge(self):
        # GitHub ещё не сливает (merge отказ), в ветку приходит Y: наблюдение снимает автослияние и выходит.
        answers = [mark(H, "success " + OWNER), mark(Y, "none -"),
                   commit(Y, OWNER, H, "-", committer=OWNER, verified="false", parents="1")]
        answers += self.pr_answers(H, auto="true", merge="echo %s > head; return 1" % Y)
        result, log = self.run_bash(answers, "echo OPEN > state; echo %s > head\nhandle_pr 7 %s" % (H, H))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(log.count("--squash"), 1)
        self.assertIn("--disable-auto", log)
        self.assertIn("new commit " + Y, result.stdout)

    def test_merge_pr_refuses_head_other_than_accepted(self):
        answers = self.pr_answers(Y)
        result, log = self.run_bash(answers, "echo %s > head\nACCEPTED_HEAD=%s\nrc=0; merge_pr 7 %s || rc=$?\necho rc=$rc"
                                    % (Y, H, Y))
        self.assertIn("rc=1", result.stdout, result.stderr)
        self.assertNotIn("--squash", log)
        result, log = self.run_bash(answers, "echo %s > head\nACCEPTED_HEAD=''\nrc=0; merge_pr 7 %s || rc=$?\necho rc=$rc"
                                    % (Y, Y))
        self.assertIn("rc=1", result.stdout, result.stderr)
        self.assertNotIn("--squash", log)


if __name__ == "__main__":
    unittest.main()

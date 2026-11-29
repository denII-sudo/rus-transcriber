"""Сверка lab/ с общим кодом программы: места, где лаборатория намеренно повторяет правило программы
или опирается на её внутренние имена (аудит синхронизации lab/, 29.11.2026, Л-6 и Л-7)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lab"))

import lab_sandbox  # noqa: E402  (не импортирует paths: импорт paths создаёт папки)


def _paths_data_dir(home, explicit):
    """paths.DATA_DIR в отдельном процессе с временной домашней папкой."""
    env = {k: v for k, v in os.environ.items() if k != "RUS_TRANSCRIBER_DATA"}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               TEMP=str(home), TMP=str(home))
    if explicit:
        env["RUS_TRANSCRIBER_DATA"] = str(explicit)
    out = subprocess.run([sys.executable, "-B", "-c", "import json, paths; print(json.dumps(str(paths.DATA_DIR)))"],
                         cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if out.returncode:
        raise AssertionError(out.stderr)
    return Path(json.loads(out.stdout.strip().splitlines()[-1]))


class DataDirParityTest(unittest.TestCase):
    """Л-6: lab_sandbox.default_data_dirs повторяет paths._data_dir; разойдутся — защита рабочих данных ослабнет."""

    def check(self, explicit):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            target = Path(tmp) / "explicit-data" if explicit else None
            actual = _paths_data_dir(home, target)
            env = {"RUS_TRANSCRIBER_DATA": str(target)} if target else {}
            old = os.environ.get("HOME"), os.environ.get("USERPROFILE")
            os.environ["HOME"] = os.environ["USERPROFILE"] = str(home)
            try:
                listed = lab_sandbox.default_data_dirs(env)
            finally:
                for key, value in zip(("HOME", "USERPROFILE"), old):
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            self.assertIn(lab_sandbox._key(lab_sandbox.real(actual)),
                          [lab_sandbox._key(lab_sandbox.real(p)) for p in listed],
                          "место данных paths.py не в списке default_data_dirs лаборатории")

    def test_default_place(self):
        self.check(explicit=False)

    def test_explicit_variable(self):
        self.check(explicit=True)


class InternalNamesTest(unittest.TestCase):
    """Л-7: внутренние имена программы, на которые опирается лаборатория. Падение — сигнал поправить lab/."""

    USED = {"words": ["_ops", "SAME", "norm_word", "combine_hypotheses", "third_text", "mark_alt"],
            "hypstore": ["_run_files"],
            "storage": ["open_snapshot_readonly"],
            "worker": ["_third_same_model"]}

    def test_names_exist(self):
        import ast
        for module, names in self.USED.items():
            tree = ast.parse((ROOT / f"{module}.py").read_text(encoding="utf-8"))
            defined = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
            defined |= {t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets
                        if isinstance(t, ast.Name)}
            for name in names:
                self.assertIn(name, defined, f"{module}.{name} нет: lab/ на него опирается")


if __name__ == "__main__":
    unittest.main()

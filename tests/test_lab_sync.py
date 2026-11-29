"""Сверка lab/ с общим кодом программы: места, где лаборатория намеренно повторяет правило программы
или опирается на её внутренние имена (аудит синхронизации lab/, 29.11.2026, Л-6 и Л-7), и гонки копирования
базы записей (находки T273-1, T273-3 проверки PR №273).

Установщик папку lab/ не ставит, поэтому в установленной копии (selfcheck.py) набор пропускается (T273-2)."""

import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "lab"
HAVE_LAB = (LAB / "lab_sandbox.py").is_file()
if HAVE_LAB:
    sys.path.insert(0, str(LAB))
    import lab_sandbox  # noqa: E402  (не импортирует paths: импорт paths создаёт папки)

NO_LAB = "папки lab/ нет (установленная копия): проверки лаборатории пропущены"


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


@unittest.skipUnless(HAVE_LAB, NO_LAB)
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


@unittest.skipUnless(HAVE_LAB, NO_LAB)
class InternalNamesTest(unittest.TestCase):
    """Л-7: внутренние имена программы, на которые опирается лаборатория. Падение — сигнал поправить lab/."""

    USED = {"words": ["_ops", "SAME", "norm_word", "combine_hypotheses", "third_text", "mark_alt"],
            "hypstore": ["_run_files"],
            "storage": ["open_snapshot_readonly", "_connect", "_readonly_store"],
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


def _folder_hashes(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}


@unittest.skipUnless(HAVE_LAB, NO_LAB)
class CopyRacesTest(unittest.TestCase):
    """Гонки copy_database с писателем программы; синтетическая база во временной папке."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.storage = lab_sandbox._import_repo_module("storage")
        self.src = base / "data" / "state.sqlite3"
        self.src.parent.mkdir()
        self.storage.initialize(self.src).close()
        self.dest, self.staging = base / "copy.sqlite3", base / "staging"
        self.writers = []

    def tearDown(self):
        for w in self.writers:
            w.close()
        self.tmp.cleanup()

    def write_late(self, value):
        w = self.storage.open_store(self.src)
        self.writers.append(w)
        w.db.executescript(f"CREATE TABLE lab_late(x); INSERT INTO lab_late VALUES ('{value}');")

    def copy_has_late(self):
        store = self.storage.open_snapshot_readonly(self.dest)
        try:
            return store.db.execute("SELECT x FROM lab_late").fetchone()[0]
        finally:
            store.close()

    def test_journal_appearing_before_open_leaves_source_untouched(self):
        """T273-1: служебные файлы появились после проверки copy_database — рядом с источником ничего не меняется."""
        self.write_late("журнал")                      # писатель держит базу: есть -wal и -shm
        before = _folder_hashes(self.src.parent)
        real, calls = lab_sandbox._side_files, []

        def first_misses(db):                          # первая проверка «опоздала»: журнала ещё не видит
            calls.append(db)
            return [] if len(calls) == 1 else real(db)
        with mock.patch.object(lab_sandbox, "_side_files", first_misses):
            _, method = lab_sandbox.copy_database(self.src, self.dest, self.staging)
        self.assertEqual(_folder_hashes(self.src.parent), before, "папка источника не изменилась (и -shm тоже)")
        self.assertEqual(method, "bytes")
        self.assertEqual(self.copy_has_late(), "журнал")

    def test_wal_appearing_during_byte_copy_is_reread(self):
        """T273-3: -wal появился сразу после проверки при побайтовом чтении — копия перечитана и полна."""
        real_is_file, done = pathlib.Path.is_file, []

        def is_file(path):
            found = real_is_file(path)
            if path.name == "state.sqlite3-wal" and not done:
                done.append(path)
                self.write_late("поздняя")
            return found
        with mock.patch.object(lab_sandbox, "_side_files", lambda db: [db]), \
                mock.patch.object(pathlib.Path, "is_file", is_file):
            _, method = lab_sandbox.copy_database(self.src, self.dest, self.staging)
        self.assertTrue(done, "гонка разыграна")
        self.assertEqual(method, "bytes")
        self.assertEqual(self.copy_has_late(), "поздняя")


if __name__ == "__main__":
    unittest.main()

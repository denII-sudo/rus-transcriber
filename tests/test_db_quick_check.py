"""БД-4(а): PRAGMA quick_check главной базы при первом открытии на запись; провал — запрет записи, не чтения.

Синтетические базы во временной папке: целая проходит, база с испорченной страницей отказывает при открытии на запись
(русский текст), но читается; вердикт «цела» не перепроверяется, вердикт «повреждена» снимается заменой файла;
занятость — не вердикт; самопроверка показывает часть `database`.
"""
import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="rt-quick-check-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
if "paths" not in sys.modules:                       # данные программы — во временную папку до любого импорта
    os.environ["RUS_TRANSCRIBER_DATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import selfcheck  # noqa: E402
import storage  # noqa: E402

PAGE = 4096


def damage(path):
    """Заполнить страницу в середине файла: схема читается, обход страниц — нет."""
    with open(path, "r+b") as file:
        file.seek(PAGE * 40)
        file.write(b"\xff" * PAGE)


class QuickCheckCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="case-", dir=_TMP))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def database(self, name="state.sqlite3", users=30):
        seed = self.base / (name + ".seed")      # initialize открывает базу, и вердикт «цела» запоминается за путём
        store = storage.initialize(seed, initial_display_name="Тест")
        for number in range(users):
            store.create_user(f"u{number}" + "x" * 3000)
        store.close()
        path = self.base / name
        shutil.copy2(seed, path)
        return path


class WriteBanTests(QuickCheckCase):
    def test_good_database_opens_for_writing(self):
        store = storage.open_store(self.database())
        try:
            store.create_user("ещё один")
        finally:
            store.close()

    def test_damaged_database_refuses_writing_in_russian(self):
        path = self.database()
        damage(path)
        with self.assertRaises(storage.DatabaseDamaged) as caught:
            storage.open_store(path)
        text = str(caught.exception)
        self.assertIn("Запись в неё запрещена", text)
        self.assertIn("rt.py db-restore", text)
        self.assertIsInstance(caught.exception, storage.StorageError)

    def test_damaged_database_is_still_readable_and_checkable(self):
        path = self.database()
        damage(path)
        store = storage.open_store_readonly(path)         # чтение не запрещено
        try:
            store.db.execute("SELECT count(*) FROM local_users").fetchone()
        finally:
            store.close()
        db = storage._connect_readonly(path)
        try:
            self.assertTrue(storage.quick_check(db))
        finally:
            db.close()

    def test_good_verdict_is_not_rechecked_and_bad_verdict_follows_the_file(self):
        path = self.database()
        storage.open_store(path).close()
        with mock.patch.object(storage, "quick_check", side_effect=AssertionError("повторная проверка")):
            storage.open_store(path).close()
        bad = self.database("bad.sqlite3")
        damage(bad)
        with self.assertRaises(storage.DatabaseDamaged):
            storage.open_store(bad)
        with mock.patch.object(storage, "quick_check", side_effect=AssertionError("повторная проверка")):
            with self.assertRaises(storage.DatabaseDamaged):      # тот же файл: вердикт из памяти
                storage.open_store(bad)
        good = self.database("good2.sqlite3")
        bad.unlink()
        os.replace(good, bad)                                     # файл заменён (восстановление): проверка заново
        storage.open_store(bad).close()

    def test_busy_is_not_a_verdict(self):
        path = self.database()
        with mock.patch.object(storage, "quick_check", side_effect=storage.Busy("busy")):
            with self.assertRaises(storage.Busy):
                storage.open_store(path)
        storage.open_store(path).close()                          # занятость ничего не запомнила

    def test_restore_target_check_does_not_block_new_copy(self):
        """Подготовленная копия восстановления — новый файл: проверяется сама, а не по месту прежней базы."""
        path = self.database()
        copy = self.base / "copy.sqlite3"
        store = storage.open_store(path)
        try:
            store.backup(copy)
        finally:
            store.close()
        damage(path)
        storage.open_store(copy).close()


class SelfCheckPartTests(QuickCheckCase):
    def run_part(self, path):
        import paths
        with mock.patch.object(paths, "STATE_DB", path):
            return selfcheck.run_database()

    def test_good_and_damaged(self):
        good = self.run_part(self.database("a.sqlite3"))
        self.assertEqual((good["ok"], good["quick_check"]), (True, "ok"))
        bad_path = self.database("b.sqlite3")
        damage(bad_path)
        bad = self.run_part(bad_path)
        self.assertFalse(bad["ok"])
        self.assertTrue(bad["quick_check"])

    def test_no_database_no_part(self):
        self.assertIsNone(self.run_part(self.base / "none.sqlite3"))

    def test_standalone_run_does_not_import_paths(self):
        with mock.patch.dict(sys.modules, {"paths": None}):
            self.assertIsNone(selfcheck.run_database())


if __name__ == "__main__":
    unittest.main()

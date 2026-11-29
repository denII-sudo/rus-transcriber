"""БД-4(б): автоматический резерв базы раз в рабочий день, прореживание И-1а, замена копии дня, опись, вопрос о пределе.

Эталон прореживания — таблицы шагов для N=9 и N=8 из решения владельца 28.11.2026: они проверяются
пошагово на настоящем коде удаления, но с поддельными файлами копий в несколько байт (ротация не открывает базы).
Остальное — на синтетических базах во временной папке, с подменёнными часами и поясом. Настоящая папка данных не
используется.
"""
import atexit
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="rt-autobackup-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
if "paths" not in sys.modules:                       # данные программы — во временную папку до любого импорта
    os.environ["RUS_TRANSCRIBER_DATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import autobackup  # noqa: E402
import jobslots  # noqa: E402
import selfcheck  # noqa: E402
import settings  # noqa: E402
import storage  # noqa: E402

TZ = timezone(timedelta(hours=3))
HUGE = 10 ** 12


def at(day, hour=0, minute=0, second=0, month=11):
    return datetime(2026, month, day, hour, minute, second, tzinfo=TZ)


def stamp(db, moment):
    """Время последней записи базы: единственный источник времени в свежей базе — local_users."""
    value = moment.astimezone(timezone.utc).isoformat()
    con = sqlite3.connect(db)
    try:
        con.execute("UPDATE local_users SET created_at=?, updated_at=?", (value, value))
        con.commit()
    finally:
        con.close()


class FakeCopies(unittest.TestCase):
    """Опись с поддельными файлами: ротация сверяет размер и хэш, а не открывает базы."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="fake-", dir=_TMP))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.folder = self.base / "db-backups" / "auto"
        self.folder.mkdir(parents=True)

    def auto(self, limit):
        auto = autobackup._Auto(self.folder, at(1), TZ, limit)
        auto.m = autobackup._blank("store")
        return auto

    def grow(self, auto):
        """Новая копия, как после add(): файл, строка описи, ротация."""
        m = auto.m
        m["seq"] += 1
        content = f"copy {m['seq']}".encode().ljust(100, b".")
        name = f"state-{2000 + m['seq']}-01-01.sqlite3"
        (self.folder / name).write_bytes(content)
        m["copies"].append({"file": name, "seq": m["seq"], "workday": f"{2000 + m['seq']}-01-01", "state": "ok",
                            "last_write": "2026-01-01T00:00:00+00:00", "size": len(content),
                            "sha256": hashlib.sha256(content).hexdigest(), "created": "x",
                            "summary": {"counts": {}, "installations": []}})
        auto.rotate()

    def seqs(self, auto):
        return [copy["seq"] for copy in auto.m["copies"]]

    def files(self):
        return sorted(item.name for item in self.folder.glob("state-*"))


class ThinningTableTests(FakeCopies):
    TABLE_9 = {10: [1, 3, 4, 5, 6, 7, 8, 9, 10], 11: [1, 3, 5, 6, 7, 8, 9, 10, 11], 12: [1, 3, 5, 7, 8, 9, 10, 11, 12],
               13: [1, 3, 5, 7, 9, 10, 11, 12, 13], 14: [1, 3, 5, 7, 9, 11, 12, 13, 14],
               15: [1, 3, 5, 7, 9, 11, 13, 14, 15], 16: [1, 3, 5, 7, 9, 11, 14, 15, 16],
               17: [1, 3, 5, 7, 9, 11, 15, 16, 17], 18: [1, 3, 5, 7, 9, 11, 16, 17, 18],
               19: [1, 3, 5, 7, 9, 11, 17, 18, 19]}
    TABLE_8 = {9: [1, 3, 4, 5, 6, 7, 8, 9], 10: [1, 3, 5, 6, 7, 8, 9, 10], 11: [1, 3, 5, 7, 8, 9, 10, 11],
               12: [1, 3, 5, 7, 9, 10, 11, 12], 13: [1, 3, 5, 7, 9, 11, 12, 13], 14: [1, 3, 5, 7, 9, 12, 13, 14],
               15: [1, 3, 5, 7, 9, 13, 14, 15]}

    def run_table(self, n, table):
        auto = self.auto(100 * n + 50)          # в предел по размеру помещаются ровно n копий
        for step in range(1, max(table) + 1):
            self.grow(auto)
            if step in table:
                self.assertEqual(self.seqs(auto), table[step], f"шаг {step}")
            if step <= n:
                self.assertEqual(self.seqs(auto), list(range(1, step + 1)))
        return auto

    def test_table_for_nine_copies(self):
        auto = self.run_table(9, self.TABLE_9)
        self.assertEqual(auto.m["question"]["reason"], "limit")
        self.assertTrue(auto.m["thin"]["done"])

    def test_table_for_eight_copies(self):
        self.run_table(8, self.TABLE_8)

    def test_question_starts_with_step_2n_minus_2(self):
        for n in range(4, 11):
            with self.subTest(n=n):
                self.folder_clean()
                auto = self.auto(100 * n + 50 if n < 10 else HUGE)
                first = None
                for step in range(1, 6 * n):
                    self.grow(auto)
                    if first is None and auto.m["question"]:
                        first = step
                self.assertEqual(first, 2 * n - 2)

    def folder_clean(self):
        for item in self.folder.iterdir():
            item.unlink()

    def test_oldest_and_three_freshest_always_stay_and_count_is_within_the_limit(self):
        for n in range(4, 11):
            with self.subTest(n=n):
                self.folder_clean()
                auto = self.auto(100 * n + 50 if n < 10 else HUGE)       # N=10 — предел по числу копий
                for step in range(1, 6 * n + 1):
                    self.grow(auto)
                    seqs = self.seqs(auto)
                    self.assertEqual(seqs[0], 1)
                    self.assertEqual(seqs[-3:], [s for s in (step - 2, step - 1, step) if s >= 1])
                    self.assertLessEqual(len(seqs), n)
                    self.assertEqual(self.files(), sorted(c["file"] for c in auto.m["copies"]), "файлы = опись")

    def test_limit_too_small_for_four_copies_keeps_them_over_the_limit_and_asks(self):
        auto = self.auto(150)                     # одна копия
        for _ in range(9):
            self.grow(auto)
        self.assertEqual(self.seqs(auto), [1, 7, 8, 9])
        self.assertEqual(auto.m["question"]["reason"], "small")
        self.assertIn("не может", autobackup.question_text(auto.m, 150))

    def test_shrinking_limit_deletes_in_the_same_order_without_a_new_copy(self):
        auto = self.auto(HUGE)
        for _ in range(9):
            self.grow(auto)
        auto.limit = 100 * 6 + 50
        auto.rotate()
        self.assertEqual(len(auto.m["copies"]), 6)
        self.assertEqual(self.seqs(auto)[0], 1)
        self.assertEqual(self.seqs(auto)[-3:], [7, 8, 9])


class DeletionSafetyTests(FakeCopies):
    def filled(self, count=6):
        auto = self.auto(HUGE)
        for _ in range(count):
            self.grow(auto)
        return auto

    def test_protected_copies_cannot_be_deleted_by_any_caller(self):
        auto = self.filled()
        copies = auto.m["copies"]
        for victim in (copies[0], *copies[-3:]):
            with self.subTest(seq=victim["seq"]), self.assertRaises(autobackup.Stop):
                auto.delete(victim)
        self.assertEqual(len(self.files()), 6)

    def test_pending_replace_and_foreign_names_are_not_deletable(self):
        auto = self.filled()
        middle = auto.m["copies"][2]
        middle["pending_replace"] = {"old_file": "x"}
        with self.assertRaises(autobackup.Stop):
            auto.delete(middle)
        middle.pop("pending_replace")
        middle["file"] = "..\\..\\state.sqlite3"
        with self.assertRaises(autobackup.Stop):
            auto.delete(middle)

    def test_changed_file_or_link_is_not_deleted(self):
        auto = self.filled()
        victim = auto.m["copies"][2]
        (self.folder / victim["file"]).write_bytes(b"other bytes")
        with self.assertRaises(autobackup.Stop) as caught:
            auto.delete(victim)
        self.assertEqual(caught.exception.kind, "manifest_mismatch")
        (self.folder / victim["file"]).write_bytes(f"copy {victim['seq']}".encode().ljust(100, b"."))
        with mock.patch.object(autobackup, "_is_link", return_value=True), self.assertRaises(autobackup.Stop):
            auto.delete(victim)
        self.assertTrue((self.folder / victim["file"]).exists())

    def test_missing_file_only_drops_the_entry(self):
        auto = self.filled()
        victim = auto.m["copies"][2]
        (self.folder / victim["file"]).unlink()
        auto.delete(victim)
        self.assertNotIn(victim, auto.m["copies"])

    def test_lost_cursor_stops_rotation_without_deleting(self):
        auto = self.filled(5)
        auto.m["thin"] = {"cursor": 99, "done": False}
        auto.limit = 100
        before = self.files()
        with self.assertRaises(autobackup.Stop) as caught:
            auto.rotate()
        self.assertEqual(caught.exception.kind, "rotation_stopped")
        self.assertEqual(self.files(), before)

    def test_foreign_files_survive_a_long_rotation(self):
        keep = {self.folder / "notes.txt": b"n", self.folder.parent / "state-before-hypotheses-x.sqlite3": b"b",
                self.folder.parent / "manual.sqlite3": b"m", self.folder / "state-2026-01-01.sqlite3.bak": b"x"}
        for path, data in keep.items():
            path.write_bytes(data)
        auto = self.auto(100 * 5 + 50)
        for _ in range(40):
            self.grow(auto)
        for path, data in keep.items():
            self.assertEqual(path.read_bytes(), data)


class WorkdayTests(unittest.TestCase):
    def test_boundary_is_four_in_the_morning_local_time(self):
        self.assertEqual(str(autobackup.workday(at(30, 3, 59, 59), TZ)), "2026-11-29")
        self.assertEqual(str(autobackup.workday(at(30, 4, 0, 0), TZ)), "2026-11-30")
        self.assertEqual(str(autobackup.workday(at(30, 0, 40), TZ)), "2026-11-29")
        self.assertEqual(str(autobackup.workday(at(30, 23, 59), TZ)), "2026-11-30")

    def test_time_zone_changes_the_day_of_the_same_moment(self):
        moment = datetime(2026, 11, 30, 0, 30, tzinfo=timezone.utc)
        self.assertEqual(str(autobackup.workday(moment, timezone.utc)), "2026-11-29")      # 00:30 — ещё вчера
        self.assertEqual(str(autobackup.workday(moment, timezone(timedelta(hours=5)))), "2026-11-30")   # 05:30

    def test_database_times_are_compared_as_times(self):
        self.assertEqual(autobackup.parse_time("2026-11-28T10:00:00Z"), autobackup.parse_time("2026-11-28T13:00:00+03:00"))
        self.assertEqual(autobackup.parse_time("2026-11-28T10:00:00").tzinfo, timezone.utc)


class RealDatabaseCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="real-", dir=_TMP))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.db = self.base / "state.sqlite3"
        storage.initialize(self.db, initial_display_name="Тест").close()
        self.folder = self.base / "db-backups" / "auto"
        autobackup._SEEN.clear()
        self.limit = HUGE

    def go(self, now, **kwargs):
        autobackup._SEEN.clear()
        autobackup.launch(self.db, background=False, now=now, tz=TZ, limit=kwargs.pop("limit", self.limit), **kwargs)
        return self.manifest()

    def manifest(self):
        path = self.folder / "manifest.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def names(self):
        return sorted(item.name for item in self.folder.glob("state-*"))

    def leftovers(self):
        return sorted(item.name for item in self.folder.iterdir()
                      if item.name.startswith(".new-") or ".replaced-" in item.name or ".tmp-" in item.name)


class DailyStepTests(RealDatabaseCase):
    def test_first_launch_makes_a_checked_inactive_copy_dated_by_the_last_write(self):
        stamp(self.db, at(28, 20, 0))
        m = self.go(at(29, 9, 0))
        self.assertEqual(self.names(), ["state-2026-11-28.sqlite3"])
        self.assertEqual((m["checked_workday"], m["failure"], m["copies"][0]["seq"]), ("2026-11-29", None, 1))
        self.assertEqual(m["copies"][0]["last_write"], at(28, 20, 0).astimezone(timezone.utc).isoformat())
        self.assertEqual(m["last_ok"]["workday"], "2026-11-28")
        copy = self.folder / "state-2026-11-28.sqlite3"
        self.assertEqual(m["copies"][0]["sha256"], hashlib.sha256(copy.read_bytes()).hexdigest())
        report = storage.validate_copy(copy, allow_damaged_copies=True)
        self.assertTrue(report["inactive"])
        self.assertEqual(self.leftovers(), [])

    def test_live_database_is_not_changed_by_the_step(self):
        stamp(self.db, at(28, 20, 0))
        before = sqlite3.connect(self.db).execute("SELECT count(*), max(updated_at) FROM local_users").fetchone()
        self.go(at(29, 9, 0))
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(con.execute("SELECT count(*), max(updated_at) FROM local_users").fetchone(), before)
            self.assertEqual(con.execute("SELECT count(*) FROM installations WHERE active=1").fetchone()[0], 1)
        finally:
            con.close()

    def test_second_process_of_the_same_workday_does_not_repeat_the_step(self):
        stamp(self.db, at(28, 20, 0))
        self.go(at(29, 9, 0))
        before = (self.names(), (self.folder / "manifest.json").read_bytes())
        with mock.patch.object(storage.Store, "snapshot", side_effect=AssertionError("повторный снимок")):
            self.go(at(29, 15, 0))
        self.assertEqual((self.names(), (self.folder / "manifest.json").read_bytes()), before)

    def test_no_changes_means_no_step(self):
        stamp(self.db, at(28, 20, 0))
        self.go(at(29, 9, 0))
        m = self.go(at(30, 9, 0))
        self.assertEqual(self.names(), ["state-2026-11-28.sqlite3"])
        self.assertEqual(m["checked_workday"], "2026-11-30")
        self.assertEqual(m["seq"], 1)

    def test_new_day_with_changes_is_a_new_step(self):
        stamp(self.db, at(28, 20, 0))
        self.go(at(29, 9, 0))
        stamp(self.db, at(29, 18, 0))
        m = self.go(at(30, 9, 0))
        self.assertEqual(self.names(), ["state-2026-11-28.sqlite3", "state-2026-11-29.sqlite3"])
        self.assertEqual([c["seq"] for c in m["copies"]], [1, 2])

    def test_same_working_day_later_write_replaces_the_copy_of_that_day(self):
        stamp(self.db, at(28, 20, 0))
        self.go(at(28, 21, 0))
        first = self.manifest()["copies"][0]
        stamp(self.db, at(28, 23, 0))
        m = self.go(at(29, 9, 0))
        self.assertEqual(self.names(), ["state-2026-11-28.sqlite3"], "число копий то же")
        self.assertEqual(len(m["copies"]), 1)
        self.assertNotEqual(m["copies"][0]["sha256"], first["sha256"])
        self.assertEqual(m["copies"][0]["last_write"], at(28, 23, 0).astimezone(timezone.utc).isoformat())
        self.assertEqual(m["copies"][0]["seq"], first["seq"])
        self.assertEqual(self.leftovers(), [], "прежняя копия дня убрана после публикации новой")

    def test_writes_after_midnight_belong_to_the_previous_day_and_the_afternoon_is_not_lost(self):
        stamp(self.db, at(30, 0, 40))                      # понедельник 20:00 — вторник 00:40
        self.go(at(30, 9, 0))
        self.assertEqual(self.names(), ["state-2026-11-29.sqlite3"])
        stamp(self.db, at(30, 18, 0))                      # работа вторника
        self.go(at(1, 9, 0, month=12))
        self.assertEqual(self.names(), ["state-2026-11-29.sqlite3", "state-2026-11-30.sqlite3"])

    def test_launch_at_two_in_the_morning_after_the_session_is_still_the_same_day(self):
        stamp(self.db, at(29, 21, 0))
        self.go(at(29, 22, 0))
        with mock.patch.object(storage.Store, "snapshot", side_effect=AssertionError("копия посреди ночного сеанса")):
            m = self.go(at(30, 2, 0))
        self.assertEqual((m["checked_workday"], len(m["copies"])), ("2026-11-29", 1))

    def test_database_is_found_by_the_installed_path_and_disabled_by_the_setting(self):
        stamp(self.db, at(28, 20, 0))
        with mock.patch.object(settings, "load_config", return_value={"db_backup_auto": False}):
            self.go(at(29, 9, 0))
        self.assertEqual(self.names(), [])
        self.assertIsNone(autobackup.launch(self.base / "none.sqlite3", background=False, now=at(29, 9)))

    def test_snapshot_is_taken_synchronously_and_the_rest_runs_in_the_background(self):
        stamp(self.db, at(28, 20, 0))
        seen = []
        real = autobackup._Auto.finish

        def spy(auto, staged, lock):
            seen.append(staged.exists())
            return real(auto, staged, lock)
        with mock.patch.object(autobackup._Auto, "finish", spy):
            autobackup._SEEN.clear()
            thread = autobackup.launch(self.db, background=True, now=at(29, 9), tz=TZ, limit=HUGE)
            self.assertIsInstance(thread, threading.Thread)
            thread.join(60)
        self.assertEqual(seen, [True])
        self.assertEqual(self.names(), ["state-2026-11-28.sqlite3"])

    def test_launch_never_raises(self):
        stamp(self.db, at(28, 20, 0))
        with mock.patch.object(autobackup, "_Auto", side_effect=RuntimeError("boom")):
            self.assertIsNone(autobackup.launch(self.db, background=False, now=at(29, 9)))

    def test_parallel_process_holding_the_lock_makes_us_skip_without_marking_the_day(self):
        stamp(self.db, at(28, 20, 0))
        self.folder.mkdir(parents=True)
        with open(self.folder / ".lock", "a+b") as held:
            self.assertTrue(jobslots._try_lock(held))
            self.assertIsNone(self.go(at(29, 9, 0)))
        self.assertEqual(self.names(), [])
        m = self.go(at(29, 9, 30))
        self.assertEqual(len(m["copies"]), 1)


class GuardTests(RealDatabaseCase):
    def start(self):
        stamp(self.db, at(28, 20, 0))
        return self.go(at(29, 9, 0))

    def tamper(self, **changes):
        m = self.manifest()
        m["copies"][-1].update(changes)
        (self.folder / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")

    def test_suspect_copy_with_fewer_rows_is_set_aside_and_nothing_is_deleted(self):
        self.start()
        m = self.manifest()
        counts = m["copies"][-1]["summary"]["counts"]
        counts["operations"] += 5
        self.tamper(summary=m["copies"][-1]["summary"])
        stamp(self.db, at(29, 18, 0))
        before = self.names()
        m = self.go(at(30, 9, 0), limit=1)
        self.assertEqual(self.names(), before, "подозрительная копия не вытесняет и не добавляется")
        self.assertEqual(len(m["suspects"]), 1)
        self.assertEqual(m["failure"]["kind"], "suspect_copy")
        self.assertEqual(len(list((self.folder / "suspect").glob("state-*.sqlite3"))), 1)
        self.assertIn("operations", autobackup.status(self.db)["failure"]["text"])
        self.assertEqual(m["checked_workday"], "2026-11-30")

    def test_rolled_back_database_is_suspect(self):
        self.start()
        self.tamper(last_write=at(29, 20, 0).astimezone(timezone.utc).isoformat())    # копия «из будущего»
        m = self.go(at(30, 9, 0))
        self.assertEqual(m["failure"]["kind"], "suspect_copy")
        self.assertEqual(len(m["copies"]), 1)

    def test_restore_changes_installations_and_starts_comparison_anew(self):
        self.start()
        self.tamper(summary={"counts": {"operations": 50}, "installations": ["some-old-installation"]})
        stamp(self.db, at(29, 18, 0))
        m = self.go(at(30, 9, 0))
        self.assertEqual(m["failure"], None)
        self.assertEqual(len(m["copies"]), 2)

    def test_suspects_are_limited(self):
        self.start()
        m = self.manifest()
        m["suspects"] = [{"file": f"state-2026-11-2{i}-0000000{i}.sqlite3", "workday": "x", "reason": "r", "created": "c"}
                         for i in range(autobackup.MAX_SUSPECT)]
        (self.folder / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        self.tamper(last_write=at(29, 20, 0).astimezone(timezone.utc).isoformat())
        m = self.go(at(30, 9, 0))
        self.assertEqual(len(m["suspects"]), autobackup.MAX_SUSPECT)
        self.assertFalse((self.folder / "suspect").exists())

    def test_damaged_live_database_makes_no_copy_and_deletes_nothing(self):
        self.start()
        keep = self.names()
        with mock.patch.object(storage, "open_store", side_effect=storage.DatabaseDamaged("x")):
            m = self.go(at(30, 9, 0))
        self.assertEqual((m["failure"]["kind"], self.names(), self.leftovers()), ("database_damaged", keep, []))
        self.assertIn("целостности", autobackup.status(self.db)["failure"]["text"])

    def test_copy_that_fails_validation_is_not_saved_and_staging_is_removed(self):
        stamp(self.db, at(28, 20, 0))
        with mock.patch.object(storage, "validate_copy", side_effect=storage.StorageError("integrity check failed")):
            m = self.go(at(29, 9, 0))
        self.assertEqual((m["failure"]["kind"], self.names(), self.leftovers()), ("copy_invalid", [], []))

    def test_not_enough_space_is_a_failure_and_is_retried_at_the_next_launch(self):
        stamp(self.db, at(28, 20, 0))
        with mock.patch.object(autobackup.shutil, "disk_usage", return_value=mock.Mock(free=1)):
            m = self.go(at(29, 9, 0))
        self.assertEqual((m["failure"]["kind"], m["checked_workday"]), ("no_space", None))
        m = self.go(at(29, 9, 5))
        self.assertEqual((m["failure"], len(m["copies"])), (None, 1))

    def test_unreadable_or_missing_manifest_changes_nothing(self):
        self.start()
        keep = self.names()
        manifest = self.folder / "manifest.json"
        for case in ("{broken", None):
            with self.subTest(case=case):
                original = manifest.read_bytes() if manifest.exists() else None
                if case is None:
                    manifest.unlink()
                else:
                    manifest.write_text(case, encoding="utf-8")
                stamp(self.db, at(29, 18, 0))
                autobackup._SEEN.clear()
                autobackup.launch(self.db, background=False, now=at(30, 9), tz=TZ, limit=1)
                self.assertEqual(self.names(), keep)
                self.assertEqual(self.leftovers(), [])
                self.assertTrue(autobackup.status(self.db)["problem"])
                if original is not None:
                    manifest.write_bytes(original)

    def test_other_database_is_not_mixed_in(self):
        self.start()
        m = self.manifest()
        m["store_id"] = "someone-else"
        (self.folder / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        stamp(self.db, at(29, 18, 0))
        m = self.go(at(30, 9, 0))
        self.assertEqual((m["failure"]["kind"], len(m["copies"])), ("other_database", 1))

    def test_symlinked_folder_is_refused(self):
        stamp(self.db, at(28, 20, 0))
        with mock.patch.object(autobackup, "_is_link", return_value=True):
            self.go(at(29, 9, 0))
        self.assertFalse(self.folder.exists())

    def test_rotation_stuck_does_not_fill_the_disk(self):
        self.start()
        m = self.manifest()
        for number in range(autobackup.MAX_COPIES - 1):
            clone = dict(m["copies"][0], seq=number + 2, file=f"state-2026-12-{number + 1:02d}.sqlite3")
            m["copies"].append(clone)
        m["seq"] = len(m["copies"])
        (self.folder / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
        for entry in m["copies"][1:]:       # файлов нет — записи будут сняты восстановлением; поэтому делаем файлы
            shutil.copy2(self.folder / m["copies"][0]["file"], self.folder / entry["file"])
        stamp(self.db, at(29, 18, 0))
        with mock.patch.object(autobackup, "choose_victim", side_effect=autobackup.Stop("rotation_stopped")):
            m = self.go(at(30, 9, 0))
        self.assertEqual(m["failure"]["kind"], "rotation_stopped")
        before = len(m["copies"])
        stamp(self.db, at(30, 18, 0))
        with mock.patch.object(autobackup, "choose_victim", side_effect=autobackup.Stop("rotation_stopped")):
            m = self.go(at(1, 9, 0, month=12))
        self.assertEqual(m["failure"]["kind"], "no_room")
        self.assertEqual(len(m["copies"]), before)


class InterruptionTests(RealDatabaseCase):
    """Процесс оборвался между шагами: следующий запуск доводит или откатывает, ничего не теряя."""

    def start(self):
        stamp(self.db, at(28, 20, 0))
        self.go(at(28, 21, 0))
        return self.manifest()["copies"][0]

    def write_manifest(self, m):
        (self.folder / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")

    def new_content_copy(self):
        """Файл «новой» копии дня: настоящая база с более поздней записью."""
        stamp(self.db, at(28, 23, 0))
        staged = self.base / "newer.sqlite3"
        store = storage.open_store(self.db)
        try:
            store.snapshot(staged)
        finally:
            store.close()
        storage._release_wal_files(staged)
        return staged

    def test_crash_after_the_old_copy_was_set_aside_rolls_back(self):
        old = self.start()
        m = self.manifest()
        aside = f"{old['file']}.replaced-{'a' * 32}"
        m["copies"][0]["pending_replace"] = {"old_file": aside, "old_sha256": old["sha256"],
                                             "new": {**old, "sha256": "f" * 64}}
        self.write_manifest(m)
        os.rename(self.folder / old["file"], self.folder / aside)
        m = self.go(at(29, 9, 0))              # записей с тех пор не было: после отката шага нет
        self.assertEqual([c["file"] for c in m["copies"]], [old["file"]])
        self.assertFalse(any("pending_replace" in c for c in m["copies"]))
        self.assertEqual(autobackup._digest(self.folder / old["file"])[1], old["sha256"])
        self.assertFalse((self.folder / aside).exists())

    def test_crash_after_the_new_copy_was_published_completes_the_replacement(self):
        old = self.start()
        newer = self.new_content_copy()
        size, sha = autobackup._digest(newer)
        aside = f"{old['file']}.replaced-{'b' * 32}"
        m = self.manifest()
        new = {**old, "sha256": sha, "size": size, "last_write": at(28, 23, 0).astimezone(timezone.utc).isoformat()}
        m["copies"][0]["pending_replace"] = {"old_file": aside, "old_sha256": old["sha256"], "new": new}
        self.write_manifest(m)
        os.rename(self.folder / old["file"], self.folder / aside)
        os.link(newer, self.folder / old["file"])
        m = self.go(at(29, 9, 0))
        self.assertEqual(m["copies"][0]["sha256"], sha)
        self.assertFalse((self.folder / aside).exists(), "прежняя копия дня убрана после сверки хэша")
        self.assertEqual(self.leftovers(), [])

    def test_unclear_replacement_stops_and_keeps_every_file(self):
        old = self.start()
        aside = f"{old['file']}.replaced-{'c' * 32}"
        m = self.manifest()
        m["copies"][0]["pending_replace"] = {"old_file": aside, "old_sha256": old["sha256"],
                                             "new": {**old, "sha256": "e" * 64}}
        self.write_manifest(m)
        os.rename(self.folder / old["file"], self.folder / aside)
        (self.folder / old["file"]).write_bytes(b"unknown contents")
        before = sorted(item.name for item in self.folder.iterdir())
        self.go(at(29, 9, 0))
        self.assertEqual(sorted(item.name for item in self.folder.iterdir() if not item.name.startswith("manifest.json.")),
                         before)
        self.assertEqual((self.folder / old["file"]).read_bytes(), b"unknown contents")
        self.assertEqual(autobackup.status(self.db)["failure"]["kind"], "manifest_mismatch")

    def test_interrupted_publication_is_completed_or_dropped(self):
        old = self.start()
        stamp(self.db, at(29, 18, 0))
        # а) файл опубликован, опись не обновлена: запись «publishing» и файл с тем же хэшем становятся копией
        m = self.manifest()
        twin = dict(old, seq=2, file="state-2026-11-29.sqlite3", state="publishing")
        shutil.copy2(self.folder / old["file"], self.folder / twin["file"])
        m["copies"].append(twin)
        m["seq"] = 2
        # б) файла нет: запись снимается
        ghost = dict(old, seq=3, file="state-2026-11-30.sqlite3", state="publishing")
        m["copies"].append(ghost)
        m["seq"] = 3
        self.write_manifest(m)
        (self.folder / (".new-" + "d" * 32 + ".sqlite3")).write_bytes(b"orphan staging")
        (self.folder / "foreign.txt").write_bytes(b"mine")
        stamp(self.db, at(28, 20, 0))
        m = self.go(at(29, 9, 0))
        states = {c["file"]: c["state"] for c in m["copies"]}
        self.assertEqual(states, {old["file"]: "ok", twin["file"]: "ok"})
        self.assertEqual(self.leftovers(), [])
        self.assertEqual((self.folder / "foreign.txt").read_bytes(), b"mine")

    def test_deleting_flag_without_deletion_is_cleared_and_the_copy_stays(self):
        old = self.start()
        m = self.manifest()
        m["copies"][0]["deleting"] = True
        self.write_manifest(m)
        self.go(at(29, 9, 0))
        self.assertTrue((self.folder / old["file"]).exists())
        self.assertNotIn("deleting", self.manifest()["copies"][0])

    def test_failure_of_the_replacement_publication_restores_the_previous_copy(self):
        old = self.start()
        stamp(self.db, at(28, 23, 0))
        with mock.patch.object(storage, "publish_new_file", side_effect=OSError("disk error")):
            m = self.go(at(29, 9, 0))
        self.assertEqual(m["failure"]["kind"], "unexpected")
        self.assertEqual(self.names(), [old["file"]])
        self.assertEqual(autobackup._digest(self.folder / old["file"])[1], old["sha256"])
        self.assertFalse(any("pending_replace" in c for c in m["copies"]))
        self.assertEqual(self.leftovers(), [])


class QuestionTests(RealDatabaseCase):
    def with_question(self):
        stamp(self.db, at(28, 20, 0))
        self.go(at(29, 9, 0))
        m = self.manifest()
        m["question"] = {"since": "2026-11-29T00:00:00+00:00", "reason": "limit"}
        m["thin"] = {"cursor": None, "done": True}
        (self.folder / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")

    def test_status_shows_question_and_launch_repeats_it(self):
        self.with_question()
        info = autobackup.status(self.db)
        self.assertIn("поднять предел", info["question"]["text"])
        self.assertEqual(info["limit_gb"], 1.0)
        with mock.patch.object(sys, "stderr") as err:
            self.go(at(30, 9, 0))
        self.assertIn("нужен ответ человека", "".join(call.args[0] for call in err.write.call_args_list))

    def test_raise_changes_the_limit_and_restarts_the_pass(self):
        self.with_question()
        with mock.patch.object(settings, "update") as update:
            info = autobackup.answer("raise", 2.5, self.db)
        update.assert_called_once_with(db_backup_max_gb=2.5)
        self.assertIsNone(info["question"])
        self.assertEqual(self.manifest()["thin"], {"cursor": None, "done": False})

    def test_thin_again_and_keep(self):
        self.with_question()
        autobackup.answer("keep", None, self.db)
        self.assertTrue(self.manifest()["question"])
        autobackup.answer("thin", None, self.db)
        self.assertIsNone(self.manifest()["question"])
        self.assertFalse(self.manifest()["thin"]["done"])

    def test_bad_answers_are_refused(self):
        self.with_question()
        for choice, gb in (("other", None), ("raise", None), ("raise", 0), ("raise", True), ("raise", 5000)):
            with self.subTest(choice=choice, gb=gb), self.assertRaises(ValueError):
                autobackup.answer(choice, gb, self.db)
        self.assertTrue(self.manifest()["question"])

    def test_answer_while_a_step_is_running_is_refused(self):
        self.with_question()
        with open(self.folder / ".lock", "a+b") as held:
            self.assertTrue(jobslots._try_lock(held))
            with self.assertRaises(ValueError):
                autobackup.answer("keep", None, self.db)

    def test_limit_setting_is_read_in_gibibytes(self):
        with mock.patch.object(settings, "load_config", return_value={"db_backup_max_gb": 2}):
            self.assertEqual(autobackup.limit_bytes(), 2 * 2 ** 30)
        with mock.patch.object(settings, "load_config", return_value={}):
            self.assertEqual(autobackup.limit_bytes(), 2 ** 30)

    def test_setting_types_are_accepted_in_config(self):
        self.assertTrue(settings._valid_config_value("db_backup_max_gb", 2))
        self.assertTrue(settings._valid_config_value("db_backup_max_gb", 0.5))
        self.assertFalse(settings._valid_config_value("db_backup_auto", "yes"))


class SelfCheckAndEntryPointTests(RealDatabaseCase):
    def test_selfcheck_database_part_reports_the_auto_backup(self):
        import paths
        stamp(self.db, at(28, 20, 0))
        self.go(at(29, 9, 0))
        with mock.patch.object(paths, "STATE_DB", self.db):
            part = selfcheck.run_database()
        self.assertEqual(part["autobackup"]["copies"], 1)
        self.assertIsNone(part["autobackup"]["failure"])

    def test_entry_points_start_it(self):
        root = Path(__file__).resolve().parent.parent
        server = (root / "server.py").read_text(encoding="utf-8")
        self.assertRegex(server, r"autobackup\.launch\(\)[^\n]*\n\s+mcp\.run\(\)")
        self.assertIn("autobackup.launch()", (root / "workflow_page.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

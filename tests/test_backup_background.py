"""БД-4(а) и БД-7: резерв по просьбе человека идёт в фоне с ходом на экране; публикация без жёстких ссылок;
съёмный диск как назначение резерва.

Синтетические базы во временной папке. Поведение типов дисков и переименования — Windows (на другой системе эти
тесты пропускаются или проверяют отказ).
"""
import errno
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import core
import storage
import test_conflict_replace as fixtures
import workflow_page

WINDOWS = os.name == "nt"


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="rt-publish-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.staged = self.base / "staged.bin"
        self.staged.write_bytes(b"data")
        self.target = self.base / "target.bin"

    def no_links(self):
        return mock.patch.object(storage.os, "link", side_effect=OSError(errno.EXDEV, "no links"))

    def test_normal_publication_keeps_the_second_name(self):
        self.assertEqual(storage.publish_new_file(self.staged, self.target), "link")
        self.assertTrue(self.staged.exists())
        self.assertEqual(self.target.read_bytes(), b"data")

    def test_existing_target_is_never_replaced(self):
        self.target.write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            storage.publish_new_file(self.staged, self.target)
        self.assertEqual(self.target.read_bytes(), b"old")
        with self.no_links(), mock.patch.object(storage, "_WINDOWS", True):
            with self.assertRaises(FileExistsError):                  # и после отказа ссылок: rename не заменяет
                storage.publish_new_file(self.staged, self.target)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertTrue(self.staged.exists())

    @unittest.skipUnless(WINDOWS, "переименование без замены гарантирует только Windows")
    def test_volume_without_links_publishes_by_rename(self):
        with self.no_links():
            self.assertEqual(storage.publish_new_file(self.staged, self.target), "rename")
        self.assertFalse(self.staged.exists())
        self.assertEqual(self.target.read_bytes(), b"data")

    def test_windows_error_codes_of_fat_volumes_are_recognised(self):
        for code in (1, 50, 1142):
            error = OSError(0, "x")
            error.winerror = code
            with self.subTest(winerror=code), mock.patch.object(storage.os, "link", side_effect=error), \
                    mock.patch.object(storage, "_WINDOWS", True), mock.patch.object(storage.os, "rename") as rename:
                self.assertEqual(storage.publish_new_file(self.staged, self.target), "rename")
                rename.assert_called_once()

    def test_outside_windows_a_volume_without_links_is_a_refusal(self):
        with self.no_links(), mock.patch.object(storage, "_WINDOWS", False), \
                mock.patch.object(storage.os, "rename") as rename:
            with self.assertRaises(OSError):
                storage.publish_new_file(self.staged, self.target)
        rename.assert_not_called()

    def test_other_errors_are_not_swallowed(self):
        with mock.patch.object(storage.os, "link", side_effect=PermissionError(errno.EACCES, "denied")), \
                mock.patch.object(storage, "_WINDOWS", True), mock.patch.object(storage.os, "rename") as rename:
            with self.assertRaises(PermissionError):
                storage.publish_new_file(self.staged, self.target)
        rename.assert_not_called()


@unittest.skipUnless(WINDOWS, "типы дисков — только Windows")
class DriveTypeTests(unittest.TestCase):
    def check(self, kind, **flags):
        with mock.patch.object(storage, "_drive_type", return_value=kind):
            return storage.check_local_path(Path("C:/x/file.sqlite3"), **flags)

    def test_removable_drive_only_for_a_backup_destination(self):
        with self.assertRaises(ValueError):
            self.check(2)
        self.assertEqual(self.check(2, allow_removable=True).name, "file.sqlite3")
        self.assertEqual(self.check(3).name, "file.sqlite3")

    def test_network_and_other_drives_stay_refused(self):
        for kind in (4, 5, 6, 0):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.check(kind, allow_removable=True)

    def test_backup_destination_on_removable_drive_is_accepted_by_backup_but_database_is_not(self):
        base = Path(tempfile.mkdtemp(prefix="rt-removable-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        store = storage.initialize(base / "state.sqlite3", initial_display_name="Тест")
        self.addCleanup(store.close)
        real = storage.check_local_path

        def removable(path, *, allow_removable=False):
            if not allow_removable and Path(path).parent.name == "usb":
                raise ValueError("only local fixed drives are supported")
            return real(path, allow_removable=allow_removable)
        (base / "usb").mkdir()
        with mock.patch.object(storage, "check_local_path", removable):
            report = store.backup(base / "usb" / "backup.sqlite3")
            self.assertEqual(report["integrity"], "ok")
            with self.assertRaises(ValueError):
                storage.open_store(base / "usb" / "backup.sqlite3")      # открыть как базу — нельзя


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="rt-progress-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.store = storage.initialize(self.base / "state.sqlite3", initial_display_name="Тест")
        self.addCleanup(self.store.close)
        for number in range(80):
            self.store.create_user(f"u{number}" + "x" * 4000)

    def test_progress_runs_copy_check_publish_in_order(self):
        events = []
        with mock.patch.object(storage, "BACKUP_STEP_PAGES", 8):
            self.store.backup(self.base / "b.sqlite3", progress=lambda *args: events.append(args))
        stages = [event[0] for event in events]
        self.assertEqual(stages[0], "copy")
        self.assertEqual(stages[-2:], ["check", "publish"])
        copies = [event for event in events if event[0] == "copy"]
        self.assertGreater(len(copies), 1, "копирование идёт шагами, а не одним куском")
        self.assertEqual([c[1] for c in copies], sorted(c[1] for c in copies))
        self.assertEqual(copies[-1][1], copies[-1][2])

    def test_backup_without_progress_is_as_before(self):
        report = self.store.backup(self.base / "b.sqlite3")
        self.assertEqual(report["integrity"], "ok")
        self.assertEqual(sorted(p.name for p in self.base.iterdir() if "incomplete" in p.name), [])
        check = sqlite3.connect(self.base / "b.sqlite3")
        try:
            self.assertEqual(check.execute("SELECT locked FROM restore_guard").fetchone()[0], 1)
            self.assertEqual(check.execute("SELECT count(*) FROM installations WHERE active=1").fetchone()[0], 0)
        finally:
            check.close()


class BackgroundJobTests(fixtures.ScreenCase):
    def wait(self, job, state="running", seconds=60):
        deadline = time.time() + seconds
        while time.time() < deadline:
            status = job.status()
            if status["state"] != state:
                return status
            time.sleep(0.02)
        self.fail("резерв не закончился")

    def test_job_reports_stages_and_result(self):
        job = workflow_page.BackupJob()
        seen = []
        original = core.backup_store

        def spy(destination, progress=None):
            return original(destination, progress=lambda *args: (seen.append(job.status()), progress(*args))[1])
        with mock.patch.object(core, "backup_store", spy):
            self.assertEqual(job.start(str(self.base / "b.sqlite3"))["state"], "running")
            final = self.wait(job)
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["result"]["report"]["integrity"], "ok")
        self.assertTrue((self.base / "b.sqlite3").is_file())
        self.assertTrue(all(item["state"] == "running" for item in seen))

    def test_second_start_during_a_backup_is_refused(self):
        job = workflow_page.BackupJob()
        gate = threading.Event()

        def slow(destination, progress=None):
            gate.wait(30)
            return {"destination": destination, "report": {"integrity": "ok"}}
        with mock.patch.object(core, "backup_store", slow):
            job.start("one")
            with self.assertRaises(core.CoreError):
                job.start("two")
            gate.set()
            self.assertEqual(self.wait(job)["state"], "done")
            job.start("three")                       # после конца — можно снова
            self.assertEqual(self.wait(job)["state"], "done")

    def test_failure_is_reported_in_russian_and_does_not_hang(self):
        job = workflow_page.BackupJob()
        for error, expected in ((core.CoreError("нет места"), "нет места"),
                                (storage.StorageError("integrity check failed"), "Ошибка базы записей")):
            with self.subTest(error=type(error).__name__), mock.patch.object(core, "backup_store", side_effect=error):
                job.start("x")
                final = self.wait(job)
                self.assertEqual(final["state"], "failed")
                self.assertIn(expected, final["error"])

    def test_screen_endpoints(self):
        status = self.ok("GET", "api/backup/status")
        self.assertEqual(status["state"], "idle")
        destination = str(self.base / "screen.sqlite3")
        started = self.ok("POST", "api/backup/start", {"destination": destination})
        self.assertIn(started["state"], ("running", "done"))
        deadline = time.time() + 60
        while self.ok("GET", "api/backup/status")["state"] == "running" and time.time() < deadline:
            time.sleep(0.05)
        final = self.ok("GET", "api/backup/status")
        self.assertEqual(final["state"], "done")
        self.assertEqual(final["result"]["destination"], destination)
        status, _, _ = self.request("POST", "api/backup/start", {})
        self.assertEqual(status, 400)

    def test_synchronous_endpoint_keeps_its_contract(self):
        answer = self.ok("POST", "api/backup", {"destination": str(self.base / "sync.sqlite3")})
        self.assertEqual(answer["report"]["integrity"], "ok")


if __name__ == "__main__":
    unittest.main()

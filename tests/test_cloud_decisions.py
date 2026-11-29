"""БД-8б (а): вопрос до запуска записи в облачной папке, таблица ответов, точные теги Cloud Files в защите пути.

Только синтетика во временной папке: признак облака подменяется (cloudpaths.classify), настоящие облачные папки
не проверяются (Д8-2 — только код: на компьютере с клиентом облака — отдельная проверка владельца). Настоящий
junction создаётся во временной папке (только Windows).
"""
import asyncio
import atexit
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="rt-cloud-dec-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
if "paths" not in sys.modules:
    os.environ["RUS_TRANSCRIBER_DATA"] = _TMP

import cloud_decisions  # noqa: E402
import cloudpaths  # noqa: E402
import documents  # noqa: E402
import storage  # noqa: E402

CLOUD = {"kind": "cloud", "client": "OneDrive", "basis": "registry"}


def classify_as(mapping, default=None):
    """Подмена cloudpaths.classify: папка → ответ; прочее — local."""
    def fake(path):
        key = os.path.normcase(str(path))
        for folder, info in mapping.items():
            if key == os.path.normcase(str(folder)):
                return dict(info)
        return dict(default or {"kind": "local", "client": None, "basis": None})
    return mock.patch.object(cloudpaths, "classify", side_effect=fake)


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="case-", dir=_TMP))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.db = self.root / "data" / "state.sqlite3"
        self.db.parent.mkdir()
        storage.initialize(self.db).close()
        self.cloud_a = self.root / "OneDrive" / "a"
        self.cloud_b = self.root / "OneDrive" / "b"
        self.other = self.root / "Dropbox" / "c"
        for folder in (self.cloud_a, self.cloud_b, self.other):
            folder.mkdir(parents=True)
            (folder / "rec.wav").write_bytes(b"RIFF")
        cloud_decisions._BACKUP_DONE.clear()

    def store(self):
        store = storage.open_store(self.db)
        self.addCleanup(store.close)
        return store

    def drop_table(self):
        db = sqlite3.connect(self.db)
        try:
            db.execute("DROP TABLE cloud_decisions")
            db.commit()
        finally:
            db.close()

    def clouds(self):
        return classify_as({self.cloud_a: CLOUD, self.cloud_b: CLOUD,
                            self.other: {"kind": "cloud", "client": "Dropbox", "basis": "tag"}})


class TableTests(Base):
    def test_new_store_has_table_and_schema_stays_4(self):
        store = self.store()
        self.assertTrue(store.has_cloud_decisions())
        self.assertEqual(store.db.execute("SELECT schema_version FROM store_meta").fetchone()[0], 4)
        self.assertIsNone(store.cloud_decision("folder", "x"))

    def test_old_store_without_table_opens_reads_none_and_reader_does_not_write(self):
        self.drop_table()
        store = self.store()
        self.assertFalse(store.has_cloud_decisions())
        self.assertIsNone(store.cloud_decision("client", "onedrive"))
        with self.assertRaises(storage.StorageError):
            store.record_cloud_decision("folder", "x", "OneDrive", "registry", "dialog")
        before = self.db.read_bytes()
        reader = storage.open_store_readonly(self.db)
        try:
            self.assertFalse(reader.has_cloud_decisions())
            self.assertIsNone(reader.cloud_decision("folder", "x"))
        finally:
            reader.close()
        self.assertEqual(self.db.read_bytes(), before)

    def test_old_store_gets_backup_then_empty_table_once(self):
        self.drop_table()
        store = self.store()
        with mock.patch.object(storage.Store, "backup", side_effect=OSError("диск полон")):
            with self.assertRaises(OSError):
                cloud_decisions.ensure_table(store)
        self.assertFalse(store.has_cloud_decisions())             # резерв не удался — таблицы нет
        cloud_decisions.ensure_table(store)
        self.assertTrue(store.has_cloud_decisions())
        backups = sorted((self.db.parent / "db-backups").glob("state-before-cloud-decisions-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        old = storage.open_snapshot_readonly(backups[0])
        try:
            self.assertFalse(old.has_cloud_decisions())           # резерв — база как была до таблицы
        finally:
            old.close()
        cloud_decisions.ensure_table(store)
        self.assertEqual(len(list((self.db.parent / "db-backups").glob("state-before-cloud-decisions-*"))), 1)

    def test_table_created_but_backup_kept_on_retry_after_table_failure(self):
        self.drop_table()
        store = self.store()
        with mock.patch.object(storage.Store, "create_cloud_decisions_table", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                cloud_decisions.ensure_table(store)
        cloud_decisions.ensure_table(store)                        # повтор только создаёт таблицу
        self.assertTrue(store.has_cloud_decisions())
        self.assertEqual(len(list((self.db.parent / "db-backups").glob("state-before-cloud-decisions-*"))), 1)

    def test_only_human_answers_are_stored(self):
        store = self.store()
        for how in ("off", "model", "agent", ""):
            with self.assertRaises(ValueError):
                store.record_cloud_decision("folder", "x", "OneDrive", "registry", how)
        with self.assertRaises(sqlite3.IntegrityError):
            store.db.execute("INSERT INTO cloud_decisions VALUES ('folder', 'y', '', 'no_files', '', 'dialog', 'now')")


class GateTests(Base):
    def test_local_is_ok_without_question(self):
        with classify_as({}):
            self.assertEqual(cloud_decisions.require(self.store(), self.cloud_a / "rec.wav"), ([], False))

    def test_incomplete_check_warns_without_question(self):
        with classify_as({}, {"kind": "unknown", "client": None, "basis": "incomplete"}):
            warnings, allowed = cloud_decisions.require(self.store(), self.cloud_a / "rec.wav")
        self.assertEqual(len(warnings), 1)
        self.assertIn("Не удалось до конца проверить", warnings[0])
        self.assertFalse(allowed)
        with classify_as({}, {"kind": "unknown", "client": None, "basis": None}):   # не Windows — без шума
            self.assertEqual(cloud_decisions.require(self.store(), self.cloud_a / "rec.wav"), ([], False))

    def test_network_is_refused(self):
        with classify_as({}, {"kind": "network", "client": None, "basis": "unc"}):
            with self.assertRaises(cloud_decisions.CloudRefusal):
                cloud_decisions.require(self.store(), self.cloud_a / "rec.wav", {"scope": "folder", "how": "dialog"})

    def test_cloud_asks_and_text_has_no_path(self):
        with self.clouds():
            with self.assertRaises(cloud_decisions.CloudQuestion) as caught:
                cloud_decisions.require(self.store(), self.cloud_a / "rec.wav")
        question = caught.exception.question
        self.assertEqual((question["client"], question["scopes"]), ("OneDrive", ["folder", "client"]))
        self.assertNotIn(str(self.root), question["text"])
        self.assertIn("OneDrive", question["text"])

    def test_folder_answer_covers_only_that_folder(self):
        store = self.store()
        with self.clouds():
            self.assertEqual(cloud_decisions.require(store, self.cloud_a / "rec.wav",
                                                     {"scope": "folder", "how": "dialog"}), ([], True))
            self.assertEqual(cloud_decisions.require(store, self.cloud_a / "rec.wav"), ([], False))
            with self.assertRaises(cloud_decisions.CloudQuestion):
                cloud_decisions.require(store, self.cloud_b / "rec.wav")
        row = store.cloud_decision("folder", cloud_decisions.folder_key(self.cloud_a.resolve()))
        self.assertEqual((row["decision"], row["client"], row["how"]), ("files", "OneDrive", "dialog"))

    def test_client_answer_covers_other_folders_of_that_client_only(self):
        store = self.store()
        with self.clouds():
            cloud_decisions.require(store, self.cloud_a / "rec.wav", {"scope": "client", "how": "screen"})
            self.assertEqual(cloud_decisions.require(store, self.cloud_b / "rec.wav"), ([], False))
            with self.assertRaises(cloud_decisions.CloudQuestion):
                cloud_decisions.require(store, self.other / "rec.wav")      # другой клиент — свой вопрос

    def test_off_mode_starts_but_stores_nothing(self):
        store = self.store()
        with self.clouds():
            warnings, allowed = cloud_decisions.require(store, self.cloud_a / "rec.wav",
                                                        {"scope": "folder", "how": "off"})
            self.assertTrue(allowed)
            self.assertIn("не записан", warnings[0])
            with self.assertRaises(cloud_decisions.CloudQuestion):          # при следующем запуске — снова вопрос
                cloud_decisions.require(store, self.cloud_a / "rec.wav")
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM cloud_decisions").fetchone()[0], 0)

    def test_answer_not_from_human_is_a_question(self):
        store = self.store()
        with self.clouds():
            for answer in ({"scope": "folder", "how": "model"}, {"scope": "all", "how": "dialog"}, {}):
                with self.assertRaises(cloud_decisions.CloudQuestion):
                    cloud_decisions.require(store, self.cloud_a / "rec.wav", answer)
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM cloud_decisions").fetchone()[0], 0)

    def test_unknown_client_allows_only_folder(self):
        with classify_as({self.cloud_a: {"kind": "cloud", "client": None, "basis": "tag"}}):
            with self.assertRaises(cloud_decisions.CloudQuestion) as caught:
                cloud_decisions.require(self.store(), self.cloud_a / "rec.wav", {"scope": "client", "how": "dialog"})
        self.assertEqual(caught.exception.question["scopes"], ["folder"])

    def test_name_basis_is_also_asked_with_note(self):
        with classify_as({self.cloud_a: {"kind": "cloud", "client": "Dropbox", "basis": "name"}}):
            with self.assertRaises(cloud_decisions.CloudQuestion) as caught:
                cloud_decisions.require(self.store(), self.cloud_a / "rec.wav")
        self.assertIn("если эта папка не синхронизируется", caught.exception.question["text"])

    def test_first_answer_on_old_store_makes_backup_and_table(self):
        self.drop_table()
        store = self.store()
        with self.clouds():
            cloud_decisions.require(store, self.cloud_a / "rec.wav", {"scope": "folder", "how": "terminal"})
        self.assertTrue(store.has_cloud_decisions())
        self.assertEqual(len(list((self.db.parent / "db-backups").glob("state-before-cloud-decisions-*"))), 1)


class WorkerFolderTests(Base):
    def test_folder_is_not_created_without_answer(self):
        out_dir = self.cloud_a / "rec.rus-transcriber"
        with self.clouds():
            with self.assertRaises(RuntimeError) as caught:
                cloud_decisions.prepare_folder(self.store(), self.cloud_a / "rec.wav", out_dir)
        self.assertIn("Документы записи не созданы", str(caught.exception))
        self.assertFalse(os.path.lexists(out_dir))

    def test_folder_is_created_with_answer_or_allowed_start(self):
        store = self.store()
        with self.clouds():
            cloud_decisions.prepare_folder(store, self.cloud_b / "rec.wav", self.cloud_b / "rec.rus-transcriber",
                                           cloud_allowed=True)
            cloud_decisions.require(store, self.cloud_a / "rec.wav", {"scope": "folder", "how": "dialog"})
            cloud_decisions.prepare_folder(store, self.cloud_a / "rec.wav", self.cloud_a / "rec.rus-transcriber")
        self.assertTrue((self.cloud_a / "rec.rus-transcriber").is_dir())
        self.assertTrue((self.cloud_b / "rec.rus-transcriber").is_dir())

    def test_place_that_root_check_refuses_gets_no_folder(self):
        out_dir = self.cloud_a / "rec.rus-transcriber"
        with classify_as({}), mock.patch.object(documents, "checked_root",
                                                side_effect=ValueError("only local fixed drives are supported")):
            with self.assertRaises(RuntimeError) as caught:
                cloud_decisions.prepare_folder(self.store(), self.cloud_a / "rec.wav", out_dir, cloud_allowed=True)
        self.assertIn("создать нельзя", str(caught.exception))
        self.assertFalse(os.path.lexists(out_dir))

    def test_network_gets_no_folder(self):
        out_dir = self.cloud_a / "rec.rus-transcriber"
        with classify_as({}, {"kind": "network", "client": None, "basis": "drive"}):
            with self.assertRaises(RuntimeError):
                cloud_decisions.prepare_folder(self.store(), self.cloud_a / "rec.wav", out_dir)
        self.assertFalse(os.path.lexists(out_dir))


class ReparseTagTests(unittest.TestCase):
    """А6: в _not_reparse разрешены только точные значения тегов Cloud Files; иное — отказ, у корня и у родителя."""

    REFUSED = {"MOUNT_POINT (junction)": 0xA0000003, "SYMLINK": 0xA000000C, "DEDUP": 0x80000013,
               "WOF": 0x80000017, "APPEXECLINK": 0x8000001B, "почти облако 0x9000101B": 0x9000101B,
               "маска 0x9000FFFA": 0x9000FFFA, "облако без бита 0x1000001A": 0x1000001A,
               "тег не прочитан": None, "тег 0": 0}

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="reparse-", dir=_TMP))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.parent = self.base / "parent"
        self.root = self.parent / "root"
        self.root.mkdir(parents=True)

    def test_exactly_sixteen_cloud_tags(self):
        self.assertEqual(len(documents.CLOUD_REPARSE_TAGS), 16)
        self.assertEqual(sorted(documents.CLOUD_REPARSE_TAGS),
                         [0x9000001A + n * 0x1000 for n in range(16)])
        for tag in documents.CLOUD_REPARSE_TAGS:
            self.assertEqual(tag & 0x20000000, 0, hex(tag))     # не «name surrogate»: не ссылка на другое место

    def marked(self, target, tag):
        """target получает атрибут 0x400 и тег tag; остальные пути — как есть."""
        real_lstat = Path.lstat
        target_key = os.path.normcase(str(target))

        def lstat(path):
            info = real_lstat(path)
            if os.path.normcase(str(path)) != target_key:
                return info
            return types.SimpleNamespace(st_mode=info.st_mode,
                                         st_file_attributes=getattr(info, "st_file_attributes", 0) | 0x400)

        def reparse_tag(path):
            return tag if os.path.normcase(str(path)) == target_key else 0
        return (mock.patch.object(Path, "lstat", lstat), mock.patch.object(documents, "_reparse_tag", reparse_tag))

    def check(self, target, tag):
        first, second = self.marked(target, tag)
        with first, second:
            return documents.checked_root(self.root)

    def test_other_tags_refused_at_root_and_parent(self):
        for where, target in (("корень", self.root), ("родитель", self.parent)):
            for name, tag in self.REFUSED.items():
                with self.subTest(where=where, tag=name):
                    with self.assertRaisesRegex(ValueError, "reparse point not allowed"):
                        self.check(target, tag)

    def test_cloud_tags_accepted_at_root_and_parent(self):
        for where, target in (("корень", self.root), ("родитель", self.parent)):
            for tag in (0x9000001A, 0x9000101A, 0x9000701A, 0x9000F01A):
                with self.subTest(where=where, tag=hex(tag)):
                    self.assertEqual(self.check(target, tag), self.root.resolve())

    def test_cloud_tag_on_file_is_accepted_other_refused(self):
        target = self.root / "doc.md"
        target.write_text("x", encoding="utf-8")
        for tag, ok in ((0x9000001A, True), (0xA0000003, False), (0x9000101B, False)):
            first, second = self.marked(target, tag)
            with self.subTest(tag=hex(tag)), first, second:
                if ok:
                    documents._not_reparse(target)
                else:
                    with self.assertRaises(ValueError):
                        documents._not_reparse(target)

    def test_symlink_mode_refused_even_with_cloud_tag(self):
        real_lstat = Path.lstat
        import stat as stat_mod

        def lstat(path):
            info = real_lstat(path)
            if path == self.root:
                return types.SimpleNamespace(st_mode=stat_mod.S_IFLNK | 0o777, st_file_attributes=0x400)
            return info
        with mock.patch.object(Path, "lstat", lstat), mock.patch.object(documents, "_reparse_tag",
                                                                       return_value=0x9000001A):
            with self.assertRaises(ValueError):
                documents._not_reparse(self.root)

    @unittest.skipUnless(os.name == "nt", "только Windows: настоящий junction")
    def test_real_junction_refused_at_root_and_parent(self):
        import _winapi
        target = self.base / "target"
        (target / "inner").mkdir(parents=True)
        link = self.base / "link"
        _winapi.CreateJunction(str(target), str(link))
        self.addCleanup(lambda: os.rmdir(link) if os.path.lexists(link) else None)
        self.assertEqual(documents._reparse_tag(link), 0xA0000003)    # тег настоящий, читается без открытия
        with self.assertRaisesRegex(ValueError, "reparse point not allowed"):
            documents.checked_root(link)
        with self.assertRaisesRegex(ValueError, "reparse point not allowed"):
            documents.checked_root(link / "inner")


class EntryTests(Base):
    """Входы: ядро, MCP, экран, rt.py — вопрос до запуска, ответ только человека."""

    def core_patches(self, store_path):
        import core
        import recordings
        return [mock.patch.object(core.settings, "recording_backend", return_value="sqlite"),
                mock.patch.object(recordings, "SQLITE_RUNTIME_READY", True),
                mock.patch.object(recordings, "open_store", side_effect=lambda *a, **k: storage.open_store(store_path)),
                mock.patch.object(recordings, "operation_context", return_value={"actor_kind": "model"}),
                mock.patch.object(storage.Store, "current_identity", return_value={})]

    def run_core(self, fn):
        from contextlib import ExitStack
        import core
        with ExitStack() as stack:
            for patch in self.core_patches(self.db):
                stack.enter_context(patch)
            launch = stack.enter_context(mock.patch.object(core, "launch", return_value="job-1"))
            stack.enter_context(self.clouds())
            return fn(core), launch

    def test_core_transcription_asks_before_launch_and_passes_permission(self):
        import core
        audio = str(self.cloud_a / "rec.wav")
        with self.assertRaises(core.CloudQuestion):
            self.run_core(lambda c: c.start_transcription(audio))
        result, launch = self.run_core(lambda c: c.start_transcription(
            audio, cloud_answer={"scope": "folder", "how": "dialog"}))
        self.assertEqual(result["job_id"], "job-1")
        self.assertTrue(launch.call_args.kwargs["initial_state"]["cloud_allowed"])
        _, launch = self.run_core(lambda c: c.start_transcription(audio))       # ответ запомнен
        launch.assert_called_once()

    def test_core_workflow_asks_before_request_is_created(self):
        import core
        import workflow
        with mock.patch.object(workflow, "create") as create:
            with self.assertRaises(core.CloudQuestion):
                self.run_core(lambda c: c.start_workflow(str(self.cloud_a / "rec.wav"), {}))
        create.assert_not_called()

    def test_core_network_is_refused_before_launch(self):
        import core
        with mock.patch.object(cloudpaths, "classify", return_value={"kind": "network", "client": None,
                                                                    "basis": "unc"}):
            for patch in self.core_patches(self.db):
                patch.start()
                self.addCleanup(patch.stop)
            with mock.patch.object(core, "launch") as launch:
                with self.assertRaisesRegex(core.CoreError, "сетевом диске"):
                    core.start_transcription(str(self.cloud_a / "rec.wav"))
            launch.assert_not_called()

    def test_mcp_answer_goes_through_confirm_and_refusal_starts_nothing(self):
        import confirm
        import core
        import server
        audio = str(self.cloud_a / "rec.wav")
        question = {"text": "Запись лежит в облачной папке OneDrive.", "client": "OneDrive",
                    "scopes": ["folder", "client"]}
        with mock.patch.object(core, "cloud_question", return_value=question), \
                mock.patch.object(core, "start_transcription", return_value={"job_id": "j", "file": audio}) as start, \
                mock.patch.object(confirm, "require", return_value="dialog") as req:
            out = asyncio.run(server.start_transcription(audio, cloud_documents="client"))
        self.assertEqual(json.loads(out)["job_id"], "j")
        self.assertEqual(start.call_args.kwargs["cloud_answer"], {"scope": "client", "how": "dialog"})
        self.assertIn("всех папках OneDrive", "\n".join(req.call_args.args[2]))
        with mock.patch.object(core, "cloud_question", return_value=question), \
                mock.patch.object(core, "start_transcription") as start, \
                mock.patch.object(confirm, "require", side_effect=confirm.NotConfirmed("Человек не подтвердил")):
            out = asyncio.run(server.start_transcription(audio, cloud_documents="folder"))
        self.assertIn("не подтвердил", out)
        start.assert_not_called()

    def test_mcp_without_answer_explains_and_off_mode_passes_off(self):
        import confirm
        import core
        import server
        audio = str(self.cloud_a / "rec.wav")
        question = {"text": "Запись лежит в облачной папке OneDrive.", "client": "OneDrive",
                    "scopes": ["folder", "client"]}
        with mock.patch.object(core, "start_transcription", side_effect=core.CloudQuestion(question)):
            out = asyncio.run(server.start_transcription(audio))
        self.assertIn('cloud_documents="folder"', out)
        self.assertIn("Не отвечайте за него", out)
        with mock.patch.object(core, "cloud_question", return_value=question), \
                mock.patch.object(core, "start_workflow", return_value={"request_id": "r"}) as start, \
                mock.patch.object(confirm, "require", return_value="off"):
            out = asyncio.run(server.start_workflow(audio, cloud_documents="folder"))
        self.assertEqual(json.loads(out)["request_id"], "r")
        self.assertEqual(start.call_args.kwargs["cloud_answer"], {"scope": "folder", "how": "off"})
        out = asyncio.run(server.start_workflow(audio, cloud_documents="всё"))
        self.assertIn("error", json.loads(out))

    def test_rt_without_terminal_refuses_with_code_2(self):
        import core
        import rt
        question = {"text": "Запись лежит в облачной папке OneDrive.", "client": "OneDrive",
                    "scopes": ["folder", "client"]}
        calls = []

        def start(answer):
            calls.append(answer)
            if answer is None:
                raise core.CloudQuestion(question)
            return {"job_id": "j"}
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err), mock.patch.object(sys, "stdin", io.StringIO("1\n")):
            self.assertIsNone(rt.start_with_cloud_answer(start))          # «1» без терминала не принимается
        self.assertEqual(calls, [None])
        self.assertIn("Нужен настоящий терминал", err.getvalue())

    def test_rt_terminal_answers(self):
        import core
        import rt
        question = {"text": "Запись лежит в облачной папке OneDrive.", "client": "OneDrive",
                    "scopes": ["folder", "client"]}

        class Tty(io.StringIO):
            def isatty(self):
                return True
        for reply, expected in (("2", {"scope": "client", "how": "terminal"}), ("нет", None), ("", None)):
            calls = []

            def start(answer):
                calls.append(answer)
                if answer is None:
                    raise core.CloudQuestion(question)
                return {"job_id": "j"}
            with self.subTest(reply=reply), mock.patch.object(sys, "stdin", Tty(reply + "\n")), \
                    mock.patch.object(sys, "stdout", Tty()), mock.patch.object(sys, "stderr", io.StringIO()), \
                    mock.patch.object(rt, "log"):
                result = rt.start_with_cloud_answer(start)
            self.assertEqual(calls[1:], [expected] if expected else [])
            self.assertEqual(result is None, expected is None)


class ScreenTests(Base):
    def setUp(self):
        super().setUp()
        import http.client
        import threading
        from urllib.parse import urlsplit
        import paths
        import workflow_page
        self.http = http.client
        patcher = mock.patch.object(paths, "STATE_DB", self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.srv, url, _ = workflow_page.make_server(8790)
        self.prefix = urlsplit(url).path
        self.host = f"127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, path, body):
        conn = self.http.HTTPConnection(self.host, timeout=10)
        try:
            conn.request("POST", self.prefix + path, body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                         headers={"Host": self.host, "Content-Type": "application/json",
                                  "Origin": f"http://{self.host}"})
            response = conn.getresponse()
            return response.status, json.loads(response.read().decode("utf-8"))
        finally:
            conn.close()

    def test_screen_asks_and_server_requires_answer(self):
        import core
        audio = str(self.cloud_a / "rec.wav")
        body = {"audio": audio, "require_conspect": False, "allow_cloud_model": False}
        with self.clouds():
            status, checked = self.post("api/start/check", {"audio": audio})
            self.assertEqual(status, 200)
            self.assertEqual(checked["cloud_question"]["scopes"], ["folder", "client"])
            def fake_start(audio_path, policy, cloud_answer=None):
                if cloud_answer is None:
                    raise core.CloudQuestion(checked["cloud_question"])
                return {"request_id": "r"}
            with mock.patch.object(core, "start_workflow", side_effect=fake_start) as start:
                status, refused = self.post("api/start", body)
                self.assertEqual(status, 409)
                self.assertIn("cloud_question", refused)
                status, bad = self.post("api/start", {**body, "cloud_answer": "всё"})
                self.assertEqual(status, 400)
                status, started = self.post("api/start", {**body, "cloud_answer": "folder"})
                self.assertEqual((status, started["request_id"]), (200, "r"))
            self.assertEqual(start.call_args.kwargs["cloud_answer"], {"scope": "folder", "how": "screen"})

    def test_page_uses_own_buttons_not_browser_dialogs(self):
        page = (Path(__file__).resolve().parent.parent / "workflow.html").read_text(encoding="utf-8")
        start = page.index("function showCloudQuestion")
        block = page[start:page.index('$("refresh").onclick')]
        for word in ("confirm(", "alert(", "prompt("):
            self.assertNotIn(word, block)
        self.assertIn('post("api/start/check"', block)


if __name__ == "__main__":
    unittest.main()

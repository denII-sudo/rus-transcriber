"""Сбой выгрузки файлов конспекта после записи ревизии в базу: человек и агент получают понятную ошибку.

Ревизия конспекта фиксируется в базе раньше, чем пишутся его файлы (`recordings.save_conspect_files`). Если запись
файлов падает, наружу раньше уходил голый OSError или ValueError, и казалось, что конспект пропал. Теперь это
`documents.NotSynced` со словами: ревизия сохранена, файлы не обновлены, что делать. Три исхода:
сбой записи (программа допишет файлы сама), остановка журналом из-за правки файлов вне программы (выхода на экране
нет), внешняя правка файла без журнала (открытый конфликт, его решают на экране). Ошибки до записи в базу остаются
прежними. MCP-инструменты `conspect_link` и `conspect_render` возвращают такие ошибки строкой.
Синтетические записи; данные и установленная программа не затрагиваются.
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if "paths" not in sys.modules:   # папка данных — временная ДО первого импорта программы (test_data_safety)
    os.environ["RUS_TRANSCRIBER_DATA"] = tempfile.mkdtemp(prefix="rt-export-error-data-")
    atexit.register(shutil.rmtree, os.environ["RUS_TRANSCRIBER_DATA"], ignore_errors=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db_record as DB  # noqa: E402
import conspect  # noqa: E402
import core  # noqa: E402
import documents  # noqa: E402
import recordings  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402

NAME = "demo"
FILES = (".conspect.pending", ".conspect.json", ".conspect.md")
SAVED = "Свёртка записана в базу, но её файлы не обновлены"
SECRET = "Секретный текст свёртки"


def fail_replace(when):
    """Сбой os.replace на замене файла `conspect*`: when(номер замены с 1) -> нужно ли сбоить. Ошибка несёт путь."""
    real = os.replace
    calls = [0]

    def replace(src, dst):
        if Path(dst).name.endswith(FILES):
            calls[0] += 1
            if when(calls[0]):
                raise PermissionError(13, "Отказано в доступе", str(dst))
        return real(src, dst)

    return patch.object(os, "replace", side_effect=replace)


class ConspectExportErrorBase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.jp, _, self.rid = DB.new_record(self, {"segments": [], "review": []}, self.dir.name, "demo")
        self.cj, self.cm = conspect.path_for(self.jp, NAME)

    def saved(self):
        return recordings.conspect_for_document(self.jp, NAME)

    def outbox(self):
        store, _ = recordings.open_for_document(self.jp)
        try:
            return [(row["revision"], row["state"]) for row in store.db.execute(
                "SELECT revision, state FROM conspect_outbox ORDER BY revision")]
        finally:
            store.close()

    def materialize(self):
        store, binding = recordings.open_for_document(self.jp)
        try:
            return recordings.materialize_conspects(store, binding["recording_id"])
        finally:
            store.close()

    def assert_clean_text(self, text):
        """Без путей к данным, без текста исходной ошибки и без содержимого конспекта."""
        for forbidden in (self.dir.name, str(self.jp), self.jp.name, "Errno", "Отказано в доступе", SECRET):
            self.assertNotIn(forbidden, text)

    def advance_source(self):
        """Новая ревизия стенограммы: пересборка даст следующую ревизию конспекта."""
        DB.put(self.jp, {"segments": [], "review": [], "speakers": ["Анна"]})


class ExportFailureAfterCommit(ConspectExportErrorBase):
    def test_creation_failure_says_saved_and_what_to_do(self):
        with fail_replace(lambda n: n == 3), self.assertRaises(documents.NotSynced) as caught:
            conspect.save_linked(self.jp, NAME, SECRET)
        error = caught.exception
        text = str(error)
        self.assertIsInstance(error, storage.StorageError)
        self.assertEqual(error.status, "error")
        self.assertIsInstance(error.__cause__, PermissionError)
        self.assertIn(SAVED, text)
        self.assertIn("Ничего не потеряно", text)
        self.assertIn("программа допишет файлы при следующей записи", text)
        self.assertIn("sync_recording_documents", text)
        self.assertNotIn("ручное восстановление", text)
        self.assert_clean_text(text)
        saved = self.saved()                                   # ревизия в базе, файлы ждут
        self.assertEqual((saved["revision"], saved["payload"]["template"]), (1, SECRET))
        self.assertEqual(self.outbox(), [(1, "pending")])
        self.assertTrue(conspect._journal_path(self.jp).exists())

    def test_next_export_completes_the_files(self):
        with fail_replace(lambda n: n == 3), self.assertRaises(documents.NotSynced):
            conspect.save_linked(self.jp, NAME, SECRET)
        self.assertEqual(self.materialize(), [(self.saved()["conspect_id"], 1)])
        saved = self.saved()
        self.assertEqual((self.cj.read_bytes(), self.cm.read_bytes()), (saved["json"], saved["md"]))
        self.assertEqual(self.outbox(), [(1, "synced")])
        self.assertFalse(conspect._journal_path(self.jp).exists())

    def test_repeat_of_creation_is_refused_without_a_second_revision(self):
        """Повтор создания под тем же названием отказывает прежним кодом: ревизия 1 уже в базе."""
        with fail_replace(lambda n: n == 3), self.assertRaises(documents.NotSynced):
            conspect.save_linked(self.jp, NAME, SECRET)
        with self.assertRaisesRegex(storage.Conflict, "conspect already exists"):
            conspect.save_linked(self.jp, NAME, "Другой текст")
        self.assertEqual(self.saved()["revision"], 1)
        self.assertEqual(self.saved()["payload"]["template"], SECRET)

    def test_rerender_failure_keeps_new_revision_and_says_so(self):
        conspect.save_linked(self.jp, NAME, SECRET)
        self.advance_source()
        with fail_replace(lambda n: n == 2), self.assertRaises(documents.NotSynced) as caught:
            conspect.rerender(self.jp, NAME)
        self.assertIn(SAVED, str(caught.exception))
        self.assert_clean_text(str(caught.exception))
        self.assertEqual(self.saved()["revision"], 2)
        self.assertEqual(self.outbox(), [(1, "synced"), (2, "pending")])

    def test_refresh_of_pending_revision_failure_is_clear(self):
        """refresh_conspects (sync_recording_documents, применение ответов): дописывание прежней очереди."""
        with fail_replace(lambda n: n == 3), self.assertRaises(documents.NotSynced):
            conspect.save_linked(self.jp, NAME, SECRET)
        store, binding = recordings.open_for_document(self.jp)
        try:
            with fail_replace(lambda n: n == 2), self.assertRaises(documents.NotSynced) as caught:
                recordings.refresh_conspects(store, binding["recording_id"], self.jp)
        finally:
            store.close()
        self.assertIn(SAVED, str(caught.exception))
        self.assert_clean_text(str(caught.exception))
        self.assertEqual(self.outbox(), [(1, "pending")])

    def test_journal_stop_after_commit_is_named_and_gives_no_false_advice(self):
        """Файлы пары изменены вне программы после прерванной записи, журнал не восстановлен: ревизия в базе,
        сказано, что выхода на экране нет. Правка вне программы появляется между проверкой в начале пересборки и
        записью: проверка в начале пересборки здесь пропущена."""
        conspect.save_linked(self.jp, NAME, SECRET)
        self.advance_source()
        with fail_replace(lambda n: n == 3), self.assertRaises(documents.NotSynced):
            conspect.rerender(self.jp, NAME)
        self.cm.write_bytes(b"external-edit")
        snapshot = (self.cj.read_bytes(), self.cm.read_bytes())
        journal = conspect._journal_path(self.jp)
        journal_bytes = journal.read_bytes()
        before = self.saved()["revision"]
        real = conspect.recover_pending
        calls = []

        def skip_first(path):
            calls.append(path)
            return False if len(calls) == 1 else real(path)

        self.advance_source_again()
        with patch.object(conspect, "recover_pending", side_effect=skip_first), \
                self.assertRaises(documents.NotSynced) as caught:
            conspect.rerender(self.jp, NAME)
        error = caught.exception
        text = str(error)
        self.assertEqual(error.status, "stopped")
        self.assertIsInstance(error.__cause__, ValueError)
        self.assertIn(SAVED, text)
        self.assertIn("изменены вне программы", text)
        self.assertIn("ручное восстановление", text)
        self.assertIn("не помогут", text)                      # повтор и синхронизация здесь не помогут
        self.assertNotIn("допишет файлы", text)
        self.assertNotIn("Откройте экран", text)
        self.assert_clean_text(text)
        self.assertGreater(self.saved()["revision"], before)    # ревизия записана
        self.assertEqual((self.cj.read_bytes(), self.cm.read_bytes()), snapshot)    # файлы и журнал не тронуты
        self.assertEqual(journal.read_bytes(), journal_bytes)
        self.assertEqual(self.outbox()[-1], (self.saved()["revision"], "pending"))
        self.assertEqual(core.list_conspect_conflicts(self.rid), [])     # на экране конфликтов этого случая нет
        with self.assertRaisesRegex(ValueError, "изменились после сбоя"):    # а сама проверка журнала прежняя
            self.materialize()

    def advance_source_again(self):
        DB.put(self.jp, {"segments": [], "review": [], "speakers": ["Анна", "Борис"]})

    def test_outside_edit_without_journal_points_to_conflict_screen(self):
        """Файл правили вне программы, журнала нет: исключения нет, ревизия в базе, конфликт открыт на экране."""
        conspect.save_linked(self.jp, NAME, SECRET)
        self.cm.write_bytes(b"external-edit")
        self.advance_source()
        with self.assertRaises(documents.NotSynced) as caught:
            conspect.rerender(self.jp, NAME)
        error = caught.exception
        text = str(error)
        self.assertEqual(error.status, "changed")
        self.assertIsNone(error.__cause__)
        self.assertIn(SAVED, text)
        self.assertIn("изменили вне программы", text)
        self.assertIn("экран конфликтов", text)
        self.assertIn("list_conspect_conflicts", text)
        self.assertNotIn("допишет файлы", text)
        self.assert_clean_text(text)
        self.assertEqual(self.saved()["revision"], 2)
        self.assertEqual(self.outbox(), [(1, "synced"), (2, "conflict")])
        self.assertEqual(self.cm.read_bytes(), b"external-edit")              # файл не тронут
        self.assertEqual(len(core.list_conspect_conflicts(self.rid)), 1)       # и выход действительно есть

    def test_refresh_error_report_has_no_class_name(self):
        """Правка стенограммы сохранена, пересборка конспекта не записала файлы: в отчёте слова, без имени класса."""
        conspect.save_linked(self.jp, NAME, SECRET)
        import transcript
        with fail_replace(lambda n: n == 2):
            report = transcript._refresh_conspects(self.jp)
        self.assertEqual(set(report), {"error"})
        self.assertTrue(report["error"].startswith(SAVED), report)
        self.assertNotIn("NotSynced", report["error"])


class ErrorsBeforeCommitAreUnchanged(ConspectExportErrorBase):
    def assert_no_revision(self):
        self.assertIsNone(self.saved())
        self.assertEqual(self.outbox(), [])

    def test_foreign_recording_is_refused_as_before(self):
        payload = json.dumps({"recording_id": "another", "name": NAME}).encode("utf-8")
        with self.assertRaises(storage.Conflict) as caught:
            recordings.save_conspect_files(self.jp, [(self.cj, payload), (self.cm, b"md")], create=True)
        self.assertEqual(str(caught.exception), "conspect belongs to another recording")
        self.assertNotIsInstance(caught.exception, documents.NotSynced)
        self.assert_no_revision()

    def test_bad_pair_and_bad_json_are_refused_as_before(self):
        with self.assertRaisesRegex(ValueError, "one JSON/Markdown pair"):
            recordings.save_conspect_files(self.jp, [(self.cj, b"{}")], create=True)
        with self.assertRaisesRegex(ValueError, "invalid conspect JSON"):
            recordings.save_conspect_files(self.jp, [(self.cj, b"not json"), (self.cm, b"md")], create=True)
        self.assert_no_revision()

    def test_corrupt_journal_before_commit_is_refused_as_before(self):
        """Журнал виден до записи в базу (проверка в начале save_linked): ValueError прежнего вида, ревизии нет."""
        conspect._journal_path(self.jp).write_bytes(b"not json")
        with self.assertRaises(ValueError) as caught:
            conspect.save_linked(self.jp, NAME, SECRET)
        self.assertNotIsInstance(caught.exception, documents.NotSynced)
        self.assertNotIn(SAVED, str(caught.exception))
        self.assert_no_revision()


class McpToolsReturnText(ConspectExportErrorBase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(server, "_status", return_value={"state": "done", "json": str(self.jp)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_link_failure_after_commit_is_a_string(self):
        with fail_replace(lambda n: n == 3):
            reply = server.conspect_link("job", SECRET, NAME)
        self.assertIsInstance(reply, str)
        self.assertTrue(reply.startswith("Ошибка: " + SAVED), reply)
        self.assert_clean_text(reply)
        self.assertEqual(self.saved()["revision"], 1)

    def test_repeat_of_link_explains_what_to_do(self):
        with fail_replace(lambda n: n == 3):
            server.conspect_link("job", SECRET, NAME)
        reply = server.conspect_link("job", "Другой текст", NAME)
        self.assertIsInstance(reply, str)
        self.assertTrue(reply.startswith("Ошибка: "), reply)
        self.assertIn("с таким названием уже есть", reply)
        self.assertIn("conspect_render", reply)
        self.assertIn("другим названием", reply)
        self.assertNotIn("already exists", reply)
        self.assertEqual(self.saved()["payload"]["template"], SECRET)

    def test_render_rebuilds_and_returns_markdown_after_failed_link(self):
        """Совет из ответа работает: conspect_render дописывает файлы и возвращает markdown."""
        with fail_replace(lambda n: n == 3):
            server.conspect_link("job", SECRET, NAME)
        reply = server.conspect_render("job", NAME)
        report = json.loads(reply)
        self.assertIn(SECRET, report[NAME]["markdown"])
        saved = self.saved()
        self.assertEqual((self.cj.read_bytes(), self.cm.read_bytes()), (saved["json"], saved["md"]))

    def test_render_failure_is_a_string(self):
        server.conspect_link("job", SECRET, NAME)
        self.advance_source()
        with fail_replace(lambda n: n == 2):
            reply = server.conspect_render("job", NAME)
        self.assertIsInstance(reply, str)
        self.assertTrue(reply.startswith("Ошибка: " + SAVED), reply)
        self.assert_clean_text(reply)
        self.assertEqual(self.saved()["revision"], 2)

    def test_successful_calls_keep_their_answer(self):
        linked = json.loads(server.conspect_link("job", SECRET, NAME))
        self.assertEqual(Path(linked["conspect_md"]), self.cm)
        rendered = json.loads(server.conspect_render("job", NAME, include_markdown=False))
        self.assertIn(NAME, rendered)
        self.assertNotIn("markdown", rendered[NAME])


if __name__ == "__main__":
    unittest.main()

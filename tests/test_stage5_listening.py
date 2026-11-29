"""Явное прослушивание проблемного интервала не является автоматическим решением."""
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import db_record as DB
import review_pack
import transcript
import core


class ListeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.data = {"duration": "00:00:02", "speakers": [],
                     "segments": [], "quality": {"missed_speech_diagnostics": {
                         "schema_version": 1, "algorithm": "diarization-turn-uncovered-gaps",
                         "threshold_seconds": 1.0,
                         "speech_intervals": [{"id": "turn-0001", "start": 0.0, "end": 1.2}],
                         "candidates": [{"id": "missed-0001", "turn_id": "turn-0001",
                                         "start": 0.0, "end": 1.0, "duration_seconds": 1.0,
                                         "threshold_seconds": 1.0, "meets_threshold": True,
                                         "left_boundary": "turn_start", "right_boundary": "word_start",
                                         "decision": "warning"}]}},
                     "review": [{"id": "r1", "t": 0.0, "t1": 0.0, "t2": 1.0,
                                  "gap": [0.0, 1.0], "speaker": None, "text": "", "reasons": ["asr"],
                                  "diagnostic_id": "missed-0001",
                                  "asr_problem": {"model": "whisper", "state": "empty_unknown", "words_from": []}}]}
        self.jp, self.md, _ = DB.new_record(self, self.data, root, "test")      # запись в базе (У-2а-2)

    def test_only_explicit_human_silence_confirmation(self):
        with patch.object(transcript, "_refresh_conspects", return_value=None):
            data, rep = transcript.apply_review(self.jp, self.md, [{"id": "r1", "listened": "silence"}], by="claude")
            self.assertNotIn("listening", data["review"][0])
            self.assertTrue(rep["conflicts"])
            data, rep = transcript.apply_review(self.jp, self.md, [{"id": "r1", "listened": "silence"}], by="human")
        self.assertEqual(data["review"][0]["listening"]["result"], "silence")
        self.assertEqual(data["review"][0]["listening"]["by"], "human")

    def test_changed_words_invalidate_silence(self):
        with patch.object(transcript, "_refresh_conspects", return_value=None):
            data, _ = transcript.apply_review(self.jp, self.md, [{"id": "r1", "listened": "silence"}], by="human")
        data["segments"] = [{"speaker": "S", "start": 0.1, "end": 0.2, "text": "да",
                             "words": [{"w": "да", "s": 0.1, "e": 0.2}]}]
        transcript.save(data, self.jp, self.md)
        item = transcript.load(self.jp)["review"][0]
        self.assertEqual(item["status"], "open")
        self.assertNotIn("listening", item)

    def test_silence_cannot_override_existing_words(self):
        self.data["segments"] = [{"speaker": "S", "start": 0.1, "end": 0.2, "text": "да",
                                  "words": [{"w": "да", "s": 0.1, "e": 0.2}]}]
        DB.put(self.jp, self.data)
        with patch.object(transcript, "_refresh_conspects", return_value=None):
            data, report = transcript.apply_review(self.jp, self.md, [{"id": "r1", "listened": "silence"}], by="human")
        self.assertTrue(report["conflicts"])
        self.assertNotIn("listening", data["review"][0])

    def test_silence_cannot_override_word_crossing_boundary(self):
        self.data["review"][0].update(t=0.5, t1=0.5, gap=[0.5, 1.0])
        self.data["segments"] = [{"speaker": "S", "start": 0.4, "end": 0.6, "text": "да",
                                  "words": [{"w": "да", "s": 0.4, "e": 0.6}]}]
        DB.put(self.jp, self.data)
        with patch.object(transcript, "_refresh_conspects", return_value=None):
            data, report = transcript.apply_review(self.jp, self.md, [{"id": "r1", "listened": "silence"}], by="human")
        self.assertTrue(report["conflicts"])
        self.assertNotIn("listening", data["review"][0])

    def test_card_options_are_explicit_and_stale_pack_is_rejected(self):
        with patch.object(review_pack, "cut_clip", return_value=0):
            review_pack.build(self.jp, [{"id": "r1", "options": [{"label": "OK", "decision": {}}]}])
        man = review_pack.manifest(self.jp)
        self.assertEqual(man["items"][0]["options"][1]["decision"], {"listened": "silence"})
        self.assertEqual(man["items"][0]["diagnostic_id"], "missed-0001")
        self.assertEqual(man["items"][0]["automation_diagnostic"]["candidate"]["decision"], "warning")
        # played — место прослушано на странице (раздел 10)
        review_pack.add_answers(self.jp, [{"id": "r1", "version": man["version"], "option": 1, "played": True}],
                                "local", trusted_actor="human")
        stored = review_pack.answers_state(self.jp)
        self.assertEqual(stored["answers"]["r1"]["diagnostic_id"], "missed-0001")
        # К-5: сохранение без смены слов интервала кнопку не отклоняет, смена слов интервала — отклоняет
        transcript.save(transcript.load(self.jp), self.jp, self.md)
        decisions, report = review_pack.decisions(self.jp)
        self.assertEqual([d["id"] for d in decisions], ["r1"])
        self.assertNotIn("source_conflict", report)
        data = transcript.load(self.jp)
        data["segments"] = [{"speaker": "S", "start": 0.1, "end": 0.2, "text": "да",
                             "words": [{"w": "да", "s": 0.1, "e": 0.2}]}]
        transcript.save(data, self.jp, self.md)
        decisions, report = review_pack.decisions(self.jp)
        self.assertEqual(decisions, [])
        self.assertIn("source_conflict", report)

    def _answer_option(self, option):
        """Собрать карточку места, ответить вариантом `option`; -> manifest."""
        with patch.object(review_pack, "cut_clip", return_value=0):
            review_pack.build(self.jp, [{"id": "r1", "options": [{"label": "OK", "decision": {}}]}])
        man = review_pack.manifest(self.jp)
        review_pack.add_answers(self.jp, [{"id": "r1", "version": man["version"], "option": option, "played": True}],
                                "local", trusted_actor="human")
        return man

    def test_silence_on_a_place_without_words_is_refused_today(self):
        """U2A2-1 (находка У-2а-2; план — ops `research/2026-11-29-u2a2-silence-plan.md`): карточка места без слов
        (`asr_problem`, пусто, без `missed`) собрана без word_ids; в базе «Применить» сверяет её по времени
        (`review_pack.answer_revision_conflicts`, `select_by_time`), слов нет ни тогда, ни сейчас, но `None` читается
        как «слова изменились». Файловый режим «тишину» вносил. Тест фиксирует нынешний отказ точно: исход, текст
        причины и то, что в записи ничего не изменилось. Когда отказ уберут (U2A2-1), он станет красным — тогда его
        заменяет `test_silence_on_a_place_without_words_applies_and_reverts`."""
        man = self._answer_option(1)
        self.assertNotIn("word_ids", man["items"][0])
        before = (transcript.load(self.jp), review_pack.answers_state(self.jp).get("applied_answers"))
        with patch.object(transcript, "_refresh_conspects", return_value=None):
            report = core.apply_answers_files(self.jp, self.md)
        self.assertEqual([r["id"] for r in report["revision_conflicts"]], ["r1"])
        self.assertEqual(report["revision_conflicts"][0]["why"],
                         "слова этого места изменились после того, как собрали карточку")
        row = next(r for r in report["outcomes"] if r["id"] == "r1")
        self.assertEqual(row["outcome"], "apply_conflict")
        item = transcript.load(self.jp)["review"][0]
        self.assertNotIn("listening", item)
        self.assertNotEqual(item.get("status"), "resolved")
        self.assertEqual(review_pack.answers_state(self.jp).get("applied_answers"), before[1])   # ничего не внесено
        self.assertEqual(transcript.load(self.jp)["segments"], before[0]["segments"])

    @unittest.skip("U2A2-1: в базе «Применить» отказывает «тишине» на месте без слов; снять вместе с исправлением "
                   "review_pack.select_by_time (см. test_silence_on_a_place_without_words_is_refused_today)")
    def test_silence_on_a_place_without_words_applies_and_reverts(self):
        self._answer_option(1)
        with patch.object(transcript, "_refresh_conspects", return_value=None):
            core.apply_answers_files(self.jp, self.md)
            self.assertEqual(transcript.load(self.jp)["review"][0]["listening"]["result"], "silence")
            self._check_applied_then_reverted()

    def test_card_answer_applies_and_can_be_reverted(self):
        """Применение и отмена ответа карточки интервала со словами: «слова верны» (вариант 0) вносится как
        прослушанное «words», событие применения называет диагностику, отмена возвращает место открытым."""
        self.data["segments"] = [{"speaker": "S", "start": 0.1, "end": 0.2, "text": "да",
                                  "words": [{"w": "да", "s": 0.1, "e": 0.2}]}]
        DB.put(self.jp, self.data)
        man = self._answer_option(0)
        self.assertEqual(man["items"][0]["options"][0]["decision"], {"listened": "words"})
        with patch.object(transcript, "_refresh_conspects", return_value=None):
            core.apply_answers_files(self.jp, self.md)
            self.assertEqual(transcript.load(self.jp)["review"][0]["listening"]["result"], "words")
            self._check_applied_then_reverted()

    def _check_applied_then_reverted(self):
        man = review_pack.manifest(self.jp)
        stored = review_pack.answers_state(self.jp)
        self.assertEqual(stored["application_events"][-1]["diagnostic_id"], "missed-0001")
        self.assertEqual(stored["application_events"][-1]["action"], "applied")
        review_pack.add_answers(self.jp, [{"id": "r1", "version": man["version"], "kind": "revert"}],
                                "local", trusted_actor="human")
        core.apply_answers_files(self.jp, self.md)
        item = transcript.load(self.jp)["review"][0]
        self.assertEqual(item["status"], "open")
        self.assertNotIn("listening", item)
        stored = review_pack.answers_state(self.jp)
        self.assertEqual(stored["application_events"][-1]["action"], "reverted")
        self.assertEqual(stored["application_events"][-1]["diagnostic_id"], "missed-0001")


if __name__ == "__main__":
    unittest.main()

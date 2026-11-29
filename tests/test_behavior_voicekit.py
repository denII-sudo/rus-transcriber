"""Помощник голосов эталонных сценариев (`tests/behavior/voicekit.py`): профиль группы в песочнице, `FakeEmbedder`,
запуск настоящего `worker.main` с подменой разметки, звука и моделей. Проверяется сам помощник и то, что через
него видно поведение голосов, на котором стоят сценарии S02, S08, S10, S14 (план правил кодом, Б.4).

Все данные синтетические; модели, ffmpeg и сеть не нужны. Папка данных — временная, до импорта программы."""
import atexit
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="rt-behavior-voicekit-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
if "paths" not in sys.modules:
    os.environ["RUS_TRANSCRIBER_DATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent / "behavior"))

import numpy as np  # noqa: E402

import kit  # noqa: E402
import paths  # noqa: E402
import voicekit as V  # noqa: E402

T = V.Turn


class VoiceKitTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.groups_before = paths.GROUPS
        self.ctx = kit.Ctx("voicekit")
        self.addCleanup(self.ctx.close)
        self.world = V.World(self.ctx)

    def two_people(self):
        w = self.world
        w.vocab({"Анна": "f", "Борис": "m"})
        return w.recording("meet", [T(0.5, 8.0, "Анна", "SPEAKER_00"), T(8.5, 16.0, "Борис", "SPEAKER_01"),
                                    T(16.5, 22.0, "Анна", "SPEAKER_00")])

    def test_profile_is_written_inside_sandbox_and_passes_program_check(self):
        path = self.world.profile({"Анна": [("Анна", 40, "old1")], "Борис": [("Борис", 25, "old1")]})
        self.assertTrue(Path(path).is_relative_to(self.ctx.root))
        self.assertNotEqual(paths.GROUPS, self.groups_before)
        self.assertEqual(self.world.profile_lines(), [
            "Анна: из old1 — авто 40.0 с, человек 0.0 с; голос Анна 1.00",
            "Борис: из old1 — авто 25.0 с, человек 0.0 с; голос Борис 1.00",
            "полнота: Анна 40.0 с / 1 зап.; Борис 25.0 с / 1 зап.",
            "резервных копий: 0"])

    def test_sandbox_folders_are_restored_after_scenario(self):
        outer = paths.GROUPS, paths.JOBS, paths.STATE_DB
        ctx = kit.Ctx("voicekit-2")
        V.World(ctx)
        self.assertTrue(paths.GROUPS.is_relative_to(ctx.root))
        ctx.close()
        self.assertEqual((paths.GROUPS, paths.JOBS, paths.STATE_DB), outer)
        self.assertFalse(ctx.root.exists())

    def test_similar_voice_has_given_similarity(self):
        w = self.world
        self.assertAlmostEqual(float(w.voice("Анна") @ w.voice("Тёзка", like="Анна", sim=0.6)), 0.6, places=6)
        self.assertAlmostEqual(float(w.voice("Анна") @ w.voice("Борис")), 0.0, places=6)

    def test_fake_embedder_mixes_voices_by_time(self):
        rec = self.two_people()
        emb = type("E", (V.FakeEmbedder,), {"world": self.world})(None)
        piece = rec.audio[int(2 * V.SR):]                      # кусок со смещением 2 с, как режет программа
        anna, mix, short, silence = emb.spans(piece, [(0.0, 4.0), (5.5, 7.0), (1.0, 1.2), (20.1, 20.9)])
        np.testing.assert_allclose(anna, self.world.voice("Анна"), atol=1e-6)
        self.assertAlmostEqual(float(mix @ self.world.voice("Анна")), float(mix @ self.world.voice("Борис")), 6)
        self.assertIsNone(short)                               # короче voices.MIN_EMB
        self.assertIsNone(silence)                             # 22,1–22,9 с: тишина после последней реплики
        with self.assertRaises(AssertionError):
            emb.spans(rec.audio.copy(), [(0.0, 2.0)])          # копия звука — не срез записи: помощник говорит

    def test_profile_names_speakers_and_is_not_changed_without_confirmed_sources(self):
        rec = self.two_people()
        self.world.profile({"Анна": [("Анна", 40, "old1")], "Борис": [("Борис", 40, "old1")]})
        before = self.world.snapshot()
        run = self.world.run(rec, "--names", "Анна,Борис")
        self.assertEqual([line.split(":")[0].split(" ", 1)[1] for line in V.speakers_line(run)],
                         ["Анна [Спикер 1]", "Борис [Спикер 2]", "Анна [Спикер 1]"])
        self.assertEqual(run.diarize, {"num_speakers": 0, "max_speakers": 3, "min_speakers": 2})
        self.assertEqual(run.quality["match"], {"Спикер 1": {"name": "Анна", "sim": 1.0},
                                                "Спикер 2": {"name": "Борис", "sim": 1.0}})
        self.assertEqual(self.world.changed(before), "нет")
        self.assertTrue(run.job.startswith("recording:"))

    def test_unknown_voice_needs_ten_seconds_for_own_label_when_profiles_exist(self):
        """Регрессия №243 (порог опоры 3 с вместо 10 с при профилях) — основа S02."""
        w = self.world
        w.vocab({"Анна": "f", "Борис": "m"})
        w.profile({"Анна": [("Анна", 40, "old1")], "Борис": [("Борис", 40, "old1")]})
        speakers = {}
        for seconds in (5.0, 12.0):
            rec = w.recording(f"guest{int(seconds)}", [
                T(0.5, 8.0, "Анна", "SPEAKER_00"), T(8.5, 16.0, "Борис", "SPEAKER_01"),
                T(16.5, 16.5 + seconds, "Гость", "SPEAKER_02")])
            run = w.run(rec)
            speakers[seconds] = sorted({line.split(" ")[1] for line in V.speakers_line(run)})
        self.assertEqual(speakers[5.0], ["Анна", "Борис"])          # короткий гость — без своей опоры
        self.assertEqual(speakers[12.0], ["Анна", "Борис", "Спикер"])  # «Спикер 3»: своя опора от 10 с

    def test_profile_learns_from_earlier_recording_with_confirmed_names(self):
        """Основа S10: автопополнение берёт прежнюю запись с подтверждёнными именами."""
        w = self.world
        w.vocab({"Анна": "f", "Борис": "m"})
        one = w.recording("one", [T(0.5, 12.0, "Анна", "SPEAKER_00"), T(12.5, 24.0, "Борис", "SPEAKER_01")])
        first = w.run(one, "--names", "Анна,Борис")
        self.assertEqual(w.profile_lines(), ["профиля нет"])
        data, unknown = V.confirm_names(first, {"Спикер 1": "Анна", "Спикер 2": "Борис"})
        self.assertEqual((data["speaker_names"], unknown), ({"Спикер 1": "Анна", "Спикер 2": "Борис"}, []))
        two = w.recording("two", [T(0.5, 8.0, "Борис", "SPEAKER_00"), T(8.5, 16.0, "Анна", "SPEAKER_01")])
        before = w.snapshot()
        second = w.run(two, "--names", "Анна,Борис")
        self.assertEqual(w.changed(before), "да")
        self.assertEqual(second.quality["learned_from"], ["one.transcript.json"])
        self.assertEqual([line.split(";")[0] for line in w.profile_lines()[:2]],
                         ["Анна: из one — авто 11.1 с, человек 0 с", "Борис: из one — авто 11.1 с, человек 0 с"])
        self.assertEqual(second.quality["match"], {"Спикер 1": {"name": "Борис", "sim": 1.0},
                                                   "Спикер 2": {"name": "Анна", "sim": 1.0}})

    def test_no_enroll_keeps_profile(self):
        """Основа S14 (галочка пополнения выключена): профиль не пишется."""
        w = self.world
        w.vocab({"Анна": "f", "Борис": "m"})
        one = w.recording("one", [T(0.5, 12.0, "Анна", "SPEAKER_00"), T(12.5, 24.0, "Борис", "SPEAKER_01")])
        V.confirm_names(w.run(one), {"Спикер 1": "Анна", "Спикер 2": "Борис"})
        two = w.recording("two", [T(0.5, 8.0, "Борис", "SPEAKER_00"), T(8.5, 16.0, "Анна", "SPEAKER_01")])
        run = w.run(two, "--no-enroll")
        self.assertEqual(w.profile_lines(), ["профиля нет"])
        self.assertEqual(run.quality["voice_auto_learn"], {"enabled": False, "reason": "enroll_off"})

    def test_launched_arguments_go_to_worker(self):
        """Основа S14: аргументы настоящего запуска (`core.start_transcription`) и границы числа голосов."""
        import core
        rec = self.two_people()
        argv, state = self.world.launched(core.start_transcription, str(rec.path), names="Анна, Борис",
                                          group=self.world.group)
        self.assertIn("--names", argv)
        self.assertEqual(state["recording_context"]["actor_kind"], "model")
        run = self.world.run(rec, *argv)
        self.assertEqual(run.diarize, {"num_speakers": 0, "max_speakers": 3, "min_speakers": 2})


if __name__ == "__main__":
    unittest.main()

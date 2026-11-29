"""Помощник голосов эталонных сценариев (`tests/behavior/voicekit.py`): профиль группы в песочнице, `FakeEmbedder`,
запуск настоящего `worker.main` с подменой разметки, звука и моделей. Проверяется сам помощник и то, что через
него видно поведение голосов, на котором стоят сценарии S02, S08, S10, S14 (план правил кодом, Б.4).

Все данные синтетические; модели, ffmpeg и сеть не нужны. Папка данных для импорта программы — временная, задаётся
до импорта, если `paths` ещё не загружен; прежнее значение `RUS_TRANSCRIBER_DATA` возвращается и папка удаляется в
`tearDownModule` (T296-4). Сценарий от этой папки не зависит: `voicekit.World` переносит все пути папки данных и
временную папку в свою песочницу, с какой бы папкой ни был импортирован `paths` (T296-1)."""
import os
import subprocess
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="rt-behavior-voicekit-")
_ENV_BEFORE = os.environ.get("RUS_TRANSCRIBER_DATA")
if "paths" not in sys.modules:
    os.environ["RUS_TRANSCRIBER_DATA"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent / "behavior"))

import numpy as np  # noqa: E402

import kit  # noqa: E402
import paths  # noqa: E402
import voicekit as V  # noqa: E402

T = V.Turn
G = ("--group", "g")


def tearDownModule():  # noqa: N802 — имя из unittest
    """Вернуть `RUS_TRANSCRIBER_DATA` как было и удалить временную папку; ошибка уборки не глушится."""
    if _ENV_BEFORE is None:
        os.environ.pop("RUS_TRANSCRIBER_DATA", None)
    else:
        os.environ["RUS_TRANSCRIBER_DATA"] = _ENV_BEFORE
    if os.path.isdir(_TMP):
        shutil.rmtree(_TMP)


def tree(folder, skip=()):
    """{путь: (размер, mtime)} файлов и папок под `folder`, кроме `skip` и всего под ними."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if Path(dirpath, d) not in skip]
        for name in dirnames + filenames:
            st = os.stat(Path(dirpath, name))
            out[str(Path(dirpath, name))] = (st.st_size if name in filenames else 0, st.st_mtime_ns)
    return out


class VoiceKitTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.groups_before = paths.GROUPS
        self.outer_data, self.outer_temp = Path(paths.DATA_DIR), Path(tempfile.gettempdir())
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

    def test_similar_voice_created_before_its_original(self):
        """T296-2: «Тёзка» раньше «Анны» — у каждого своя координата, сходство заданное."""
        w = self.world
        twin = w.voice("Тёзка", like="Анна", sim=0.6)
        self.assertAlmostEqual(float(twin @ w.voice("Анна")), 0.6, places=6)
        self.assertAlmostEqual(float(w.voice("Тёзка") @ w.voice("Тёзка")), 1.0, places=6)
        with self.assertRaises(ValueError):
            w.voice("Тёзка", like="Анна", sim=0.9)             # голос уже задан с другим сходством
        with self.assertRaises(ValueError):
            w.voice("Вика", like="Анна")                       # сходство не названо

    def test_nothing_is_written_outside_sandbox(self):
        """T296-1: папка данных, с которой загружен `paths`, и временная папка процесса не меняются; программа
        видит папку данных и TEMP песочницы."""
        import confirm
        import core
        skip = {Path(self.ctx.root)}
        data_before, temp_before = tree(self.outer_data, skip), tree(self.outer_temp, skip)
        w = self.world
        for name in ("paths.DATA_DIR", "paths.BENCH", "paths.CONFIG_FILE", "paths.HYPOTHESES", "core.JOBS",
                     "confirm.LOG"):
            self.assertIn(name, w.redirected)
        for value in (paths.DATA_DIR, paths.BENCH, paths.CONFIG_FILE, core.JOBS, confirm.LOG,
                      Path(tempfile.gettempdir()), Path(os.environ["TEMP"]), Path(os.environ["TMP"])):
            self.assertTrue(Path(value).is_relative_to(self.ctx.root), value)
        w.vocab({"Анна": "f", "Борис": "m"})
        one = w.recording("one", [T(0.5, 12.0, "Анна", "SPEAKER_00"), T(12.5, 24.0, "Борис", "SPEAKER_01")])
        V.confirm_names(w.run(one, "--names", "Анна,Борис", *G), {"Спикер 1": "Анна", "Спикер 2": "Борис"})
        two = w.recording("two", [T(0.5, 8.0, "Борис", "SPEAKER_00"), T(8.5, 16.0, "Анна", "SPEAKER_01")])
        w.run(two, "--names", "Анна,Борис", *G)
        self.assertEqual(tree(self.outer_data, skip), data_before)
        self.assertEqual(tree(self.outer_temp, skip), temp_before)
        self.assertTrue((w.data / "state.sqlite3").exists())
        self.assertTrue(w.profile_path().is_relative_to(w.data))

    def test_module_returns_environment_and_removes_its_folder(self):
        """T296-4: отдельный процесс без RUS_TRANSCRIBER_DATA: после tearDownModule переменной нет, папки нет."""
        code = ("import os, sys; sys.path[:0] = ['tests']; import test_behavior_voicekit as m; "
                "inside = os.environ.get('RUS_TRANSCRIBER_DATA'); m.tearDownModule(); "
                "print(inside == m._TMP, os.environ.get('RUS_TRANSCRIBER_DATA'), os.path.exists(m._TMP))")
        env = {k: v for k, v in os.environ.items() if k != "RUS_TRANSCRIBER_DATA"}
        env.update(TEMP=str(self.world.temp), TMP=str(self.world.temp), PYTHONDONTWRITEBYTECODE="1")
        out = subprocess.run([sys.executable, "-B", "-c", code], cwd=kit.PROJECT, env=env, capture_output=True,
                             text=True, encoding="utf-8", timeout=120)
        self.assertEqual(out.stdout.split(), ["True", "None", "False"], out.stderr[-2000:])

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
        run = self.world.run(rec, "--names", "Анна,Борис", *G)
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
            run = w.run(rec, *G)
            speakers[seconds] = sorted({line.split(" ")[1] for line in V.speakers_line(run)})
        self.assertEqual(speakers[5.0], ["Анна", "Борис"])          # короткий гость — без своей опоры
        self.assertEqual(speakers[12.0], ["Анна", "Борис", "Спикер"])  # «Спикер 3»: своя опора от 10 с

    def test_profile_learns_from_earlier_recording_with_confirmed_names(self):
        """Основа S10: автопополнение берёт прежнюю запись с подтверждёнными именами."""
        w = self.world
        w.vocab({"Анна": "f", "Борис": "m"})
        one = w.recording("one", [T(0.5, 12.0, "Анна", "SPEAKER_00"), T(12.5, 24.0, "Борис", "SPEAKER_01")])
        first = w.run(one, "--names", "Анна,Борис", *G)
        self.assertEqual(w.profile_lines(), ["профиля нет"])
        data, unknown = V.confirm_names(first, {"Спикер 1": "Анна", "Спикер 2": "Борис"})
        self.assertEqual((data["speaker_names"], unknown), ({"Спикер 1": "Анна", "Спикер 2": "Борис"}, []))
        two = w.recording("two", [T(0.5, 8.0, "Борис", "SPEAKER_00"), T(8.5, 16.0, "Анна", "SPEAKER_01")])
        before = w.snapshot()
        second = w.run(two, "--names", "Анна,Борис", *G)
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
        V.confirm_names(w.run(one, *G), {"Спикер 1": "Анна", "Спикер 2": "Борис"})
        two = w.recording("two", [T(0.5, 8.0, "Борис", "SPEAKER_00"), T(8.5, 16.0, "Анна", "SPEAKER_01")])
        run = w.run(two, "--no-enroll", *G)
        self.assertEqual(w.profile_lines(), ["профиля нет"])
        self.assertEqual(run.quality["voice_auto_learn"], {"enabled": False, "reason": "enroll_off"})

    def test_launched_arguments_go_to_worker(self):
        """Основа S14: аргументы настоящего запуска (`core.start_transcription`) и границы числа голосов."""
        import core
        rec = self.two_people()
        argv, state = self.world.launched(core.start_transcription, str(rec.path), names="Анна, Борис",
                                          group=self.world.group)
        self.assertIn("--names", argv)
        self.assertEqual(argv[argv.index("--group") + 1], "g")      # группу передаёт запуск, а не помощник
        self.assertEqual(state["recording_context"]["actor_kind"], "model")
        run = self.world.run(rec, *argv)
        self.assertEqual(run.diarize, {"num_speakers": 0, "max_speakers": 3, "min_speakers": 2})
        self.assertEqual(run.group, "g")
        self.assertEqual(run.argv, argv)                              # помощник ничего не дописывает
        other = self.world.recording("other", [T(0.5, 8.0, "Анна", "SPEAKER_00"), T(8.5, 16.0, "Борис", "SPEAKER_01")])
        bare = self.world.run(other, "--names", "Анна,Борис")      # без группы: worker выбирает её сам
        self.assertEqual(bare.argv, ["--names", "Анна,Борис"])     # помощник «--group» не дописал (T296-3)
        self.assertEqual(bare.group, "g")                          # единственная группа папки данных


if __name__ == "__main__":
    unittest.main()

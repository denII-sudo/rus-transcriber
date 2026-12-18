"""Опциональные границы речи для одноголосого запуска worker."""
import argparse
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import settings  # noqa: E402
import worker  # noqa: E402


class Annotation:
    def __init__(self, spans):
        self.spans = spans

    def itertracks(self, yield_label=False):
        return iter((types.SimpleNamespace(start=start, end=end), None, label)
                    for start, end, label in self.spans)


class Pipe:
    segmentation_batch_size = 1

    def __init__(self, annotation):
        self.annotation = annotation

    def to(self, _device):
        return self

    def __call__(self, _audio, hook=None, **_kwargs):
        return types.SimpleNamespace(
            exclusive_speaker_diarization=self.annotation,
            speaker_diarization=self.annotation,
        )


class SingleSpeakerVadTests(unittest.TestCase):
    def test_setting_is_disabled_by_default(self):
        self.assertIs(settings.DEFAULTS["single_speaker_vad"], False)

    def test_only_exact_single_speaker_no_voice_run_requests_vad(self):
        enabled = {"single_speaker_vad": True}
        disabled = {"single_speaker_vad": False}
        args = argparse.Namespace(speakers=1, no_voices=True)
        self.assertFalse(worker.single_speaker_vad_requested(disabled, args))
        self.assertFalse(worker.single_speaker_vad_requested(
            enabled, argparse.Namespace(speakers=0, no_voices=True)))
        self.assertFalse(worker.single_speaker_vad_requested(
            enabled, argparse.Namespace(speakers=1, no_voices=False)))
        self.assertTrue(worker.single_speaker_vad_requested(enabled, args))

    def diarize_with_modules(self, audio, annotation, silero_module, vad_only=True):
        pipe = Pipe(annotation)
        fake_audio = types.ModuleType("pyannote.audio")
        fake_audio.Pipeline = mock.Mock()
        fake_audio.Pipeline.from_pretrained.return_value = pipe
        fake_torch = types.ModuleType("torch")
        fake_torch.set_num_threads = mock.Mock()
        fake_torch.get_num_threads = mock.Mock(return_value=1)
        fake_torch.device = mock.Mock(return_value="cpu")
        fake_torch.from_numpy = mock.Mock(return_value=mock.Mock())
        fake_diar_fast = types.ModuleType("diar_fast")
        fake_diar_fast.install = mock.Mock()
        modules = {
            "torch": fake_torch,
            "pyannote": types.ModuleType("pyannote"),
            "pyannote.audio": fake_audio,
            "diar_fast": fake_diar_fast,
        }
        if silero_module is ...:
            modules["silero_vad"] = None
        else:
            modules["silero_vad"] = silero_module
        with mock.patch.dict(sys.modules, modules):
            return worker.diarize(
                audio, 1, "synthetic-token", {"torch_threads": 1}, mock.Mock(), vad_only=vad_only)

    def test_silero_boundaries_are_reported_for_synthetic_audio(self):
        silero = types.ModuleType("silero_vad")
        silero.load_silero_vad = mock.Mock(return_value=object())
        silero.get_speech_timestamps = mock.Mock(return_value=[
            {"start": 0.2, "end": 0.7}, {"start": 1.0, "end": 1.4}])
        audio = np.zeros(2 * worker.SR, dtype=np.float32)
        cfg = {"single_speaker_vad": True}
        args = argparse.Namespace(speakers=1, no_voices=True)
        vad_only = worker.single_speaker_vad_requested(cfg, args)
        raw, info, _pipe, full = self.diarize_with_modules(
            audio, Annotation([]), silero, vad_only=vad_only)
        self.assertEqual(raw, [(0.2, 0.7, "SPEAKER_00"), (1.0, 1.4, "SPEAKER_00")])
        self.assertEqual(info["vad_path"], "silero")
        self.assertIsNone(full)
        silero.get_speech_timestamps.assert_called_once()
        self.assertEqual(silero.get_speech_timestamps.call_args.kwargs["sampling_rate"], 16000)
        self.assertTrue(silero.get_speech_timestamps.call_args.kwargs["return_seconds"])

    def test_missing_silero_falls_back_to_merged_pyannote_segments(self):
        annotation = Annotation([
            (0.2, 0.5, "speaker-a"), (0.45, 0.8, "speaker-b"), (1.0, 1.3, "speaker-a")])
        audio = np.zeros(worker.SR, dtype=np.float32)
        raw, info, _pipe, full = self.diarize_with_modules(audio, annotation, ...)
        self.assertEqual(raw, [(0.2, 0.8, "SPEAKER_00"), (1.0, 1.3, "SPEAKER_00")])
        self.assertEqual(info["vad_path"], "pyannote")
        self.assertEqual(info["vad_fallback"], "silero_vad_unavailable")
        self.assertIsNone(full)

    def test_disabled_vad_keeps_original_pyannote_speakers(self):
        annotation = Annotation([(0.2, 0.5, "speaker-a"), (0.6, 0.8, "speaker-b")])
        raw, info, _pipe, full = self.diarize_with_modules(
            np.zeros(worker.SR, dtype=np.float32), annotation, ..., vad_only=False)
        self.assertEqual(raw, [(0.2, 0.5, "speaker-a"), (0.6, 0.8, "speaker-b")])
        self.assertNotIn("vad_path", info)
        self.assertIsNotNone(full)


if __name__ == "__main__":
    unittest.main()

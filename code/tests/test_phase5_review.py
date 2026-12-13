"""Regression checks for inference-free replay and model defaults after review."""
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evaluation import media_pilot as pilot
from providers.cache import ObservationCache
from providers.registry import create_vision_adapter


class ReviewTests(unittest.TestCase):
    def test_selected_default_is_measured_qwen_candidate(self):
        adapter = create_vision_adapter(provider="local")
        self.assertEqual(adapter.candidate, "qwen3_vl")
        self.assertEqual(adapter.ctx_size, 8192)

    def test_audio_replay_miss_cannot_run_asr_or_pass_a_negative_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            probe = {"probe_id": "p09_silent_audio_negative", "question": "Is the audio silent?",
                     "modality": "audio", "routes": ["uniform_frames"]}
            case, request = pilot._build_synthetic_probe_case(probe, root)
            asr, audio = Mock(), Mock(model="test-audio")
            result, metrics = pilot._inspect_audio_local(
                case=case, req=request, dataset_dir=root, asr=asr,
                audio_adapter=audio, prompt_text="", prompt_sha="test",
                cache=ObservationCache(root / "cache"), replay_only=True)
            self.assertEqual(result.status, "cache_miss")
            asr.transcribe_wav_file.assert_not_called()
            audio.call_observe.assert_not_called()
            self.assertEqual(metrics, {})

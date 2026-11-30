from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(PROJECT_ROOT))

from modules.stt import (  # noqa: E402
    clear_model_cache,
    format_stt_result,
    run_whisper_stt,
)


class FakeModel:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append((audio, kwargs))
        return {
            "language": kwargs.get("language", "ko"),
            "segments": [
                {"start": 0.0, "end": 1.2, "text": " 안녕하세요 "},
                {"start": 1.2, "end": 2.0, "text": ""},
            ],
            "text": "안녕하세요",
        }


class SttFormatterTests(unittest.TestCase):
    def test_format_stt_result_filters_empty_segments(self):
        result = format_stt_result(
            {
                "language": "ko",
                "segments": [
                    {"start": 0, "end": 1.234, "text": " 첫 문장 "},
                    {"start": 2, "end": 3, "text": " "},
                    {"start": 3, "end": 4, "text": "둘째 문장"},
                ],
            }
        )

        self.assertEqual(result["segment_count"], 2)
        self.assertEqual(result["full_text"], "첫 문장 둘째 문장")
        self.assertEqual(result["segments"][0]["end"], 1.23)

    def test_format_stt_result_collapses_repeated_hallucination(self):
        segments = [{"start": 0, "end": 1, "text": "강의 시작"}]
        segments += [{"start": 1 + i, "end": 2 + i, "text": "반지인가요?"} for i in range(50)]
        segments += [{"start": 60, "end": 61, "text": "네 맞아요"}, {"start": 61, "end": 62, "text": "네 맞아요"}]

        result = format_stt_result({"language": "ko", "segments": segments})

        texts = [segment["text"] for segment in result["segments"]]
        self.assertEqual(texts, ["강의 시작", "반지인가요?", "네 맞아요", "네 맞아요"])
        self.assertEqual(result["removed_repeated_segments"], 49)
        self.assertEqual([s["segment_id"] for s in result["segments"]], [0, 1, 2, 3])


class WhisperSttTests(unittest.TestCase):
    def tearDown(self):
        clear_model_cache()

    def test_run_whisper_stt_loads_model_lazily(self):
        fake_model = FakeModel()
        fake_whisper = types.SimpleNamespace(load_model=lambda *args, **kwargs: fake_model)

        with patch.dict(sys.modules, {"whisper": fake_whisper}):
            result = run_whisper_stt(
                __file__,
                model_size="tiny",
                language="ko",
                device="cpu",
                temperature=0.0,
                beam_size=None,
            )

        self.assertEqual(result["language"], "ko")
        self.assertEqual(fake_model.calls[0][1]["language"], "ko")
        options = fake_model.calls[0][1]
        self.assertEqual(options["temperature"], (0.0, 0.2, 0.4, 0.6, 0.8, 1.0))
        self.assertFalse(options["condition_on_previous_text"])
        self.assertEqual(options["compression_ratio_threshold"], 2.4)
        self.assertNotIn("beam_size", options)

    def test_explicit_option_overrides_anti_hallucination_default(self):
        fake_model = FakeModel()
        fake_whisper = types.SimpleNamespace(load_model=lambda *args, **kwargs: fake_model)

        with patch.dict(sys.modules, {"whisper": fake_whisper}):
            run_whisper_stt(__file__, model_size="tiny", temperature=0.6,
                            condition_on_previous_text=True)

        options = fake_model.calls[0][1]
        self.assertEqual(options["temperature"], (0.6, 0.8, 1.0))
        self.assertTrue(options["condition_on_previous_text"])

if __name__ == "__main__":
    unittest.main()

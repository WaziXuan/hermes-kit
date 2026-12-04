"""Tests for providers/agy_vision/vision_util.py (no Hermes needed)."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("vision_util", ROOT / "providers" / "agy_vision" / "vision_util.py")
vu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vu)


class SplitTests(unittest.TestCase):
    def test_images_become_blocks_and_text_stays(self):
        msgs = [{"role": "system", "content": "Be exact."},
                {"role": "user", "content": [
                    {"type": "text", "text": "Title?"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
                    {"type": "image_url", "image_url": "https://x/y.png"}]}]
        text, images = vu.split_messages(msgs)
        self.assertEqual(images, [("image/png", "QUJD")])
        self.assertIn("Instructions:\nBe exact.", text)
        self.assertIn("Title?", text)
        self.assertIn("[image: https://x/y.png]", text)

    def test_plain_string_content(self):
        self.assertEqual(vu.split_messages([{"role": "user", "content": "hi"}]), ("hi", []))


class ModelTests(unittest.TestCase):
    SESSION = {"models": {"availableModels": [{"modelId": "gemini-4-hydrogen-high"},
                                              {"modelId": "gemini-4-hydrogen-low"}]}}

    def test_pick(self):
        self.assertEqual(vu.pick_model("gemini-4-hydrogen-high", self.SESSION), "gemini-4-hydrogen-high")
        self.assertEqual(vu.pick_model("gemini-4-hydrogen", self.SESSION), "gemini-4-hydrogen-low")
        self.assertEqual(vu.pick_model("other", self.SESSION), "other")
        self.assertEqual(vu.pick_model("x", {}), "x")


if __name__ == "__main__":
    unittest.main()

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from news_agent.video import card, duration, render


class VideoTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_offline_audio_timing_produces_valid_video(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            audio = output / "fixture.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "anullsrc=r=22050:cl=mono", "-t", "60", "-c:a", "pcm_s16le",
                            str(audio)], check=True)

            async def fixture_speech(_sentences, _work, _voice):
                return [audio]

            def small_card(path, *_args):
                Image.new("RGB", (320, 180), "#101d2d").save(path)

            with patch("news_agent.video.speak", side_effect=fixture_speech):
                with patch("news_agent.video.card", side_effect=small_card):
                    render(output, "Fixture event", "2026-12-04T00:00:00+00:00",
                           [{"text": "A verified sentence.", "fact_id": "F1", "source_ids": ["S1"]}],
                           [{"id": "S1", "publisher": "example.org"}], 60, "fixture")
            self.assertTrue(59.5 <= duration(output / "news.mp4") <= 60.5)
            storyboard = json.loads((output / "storyboard.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(storyboard[0]["end"], 60, delta=0.1)
            subtitles = (output / "subtitles.srt").read_text(encoding="utf-8")
            self.assertIn("00:00:00,000 --> 00:01:00,000", subtitles)
            self.assertIn("A verified sentence.", subtitles)

    def test_chinese_card_renders_with_installed_font(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "card.png"
            card(image, "暴雨通报", "安置点已经开放。", "官方通报", "2026-12-04T00:00:00", 1, 1)
            self.assertTrue(image.is_file())


if __name__ == "__main__":
    unittest.main()

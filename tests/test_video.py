import asyncio
import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from news_agent.video import card, duration, font, render, speak, srt_time, validate_video_audio, visible_sources, wrap
from news_agent.production import supported_game_score, supported_share, supported_score


class VideoTests(unittest.TestCase):
    def test_on_screen_sources_remain_readable_with_full_citations_elsewhere(self):
        sources = {f"S{i}": {"publisher": publisher} for i, publisher in enumerate([
            "www.thepaper.cn", "szb.qzwb.com", "www.sport.gov.cn", "www.xinhuanet.com",
            "paper.people.com.cn", "www.nbd.com.cn", "sports.ycwb.com", "another.example",
        ], 1)}
        label = visible_sources(list(sources), sources)
        self.assertIn("sport.gov.cn", label)
        self.assertIn("xinhuanet.com", label)
        self.assertIn("另5家见新闻稿", label)
        self.assertEqual(len([item for item in label.split(" / ") if "见新闻稿" not in item]), 3)

    def test_chinese_sentence_does_not_leave_punctuation_alone(self):
        canvas = ImageDraw.Draw(Image.new("RGB", (1920, 1080)))
        lines = wrap(canvas, "樊振东在第五局以11比8锁定胜局。", font(66), 1020)
        self.assertEqual("".join(lines), "樊振东在第五局以11比8锁定胜局。")
        self.assertFalse(any(line in "，。；：！？、,.!?;:" for line in lines))

    def test_verified_score_and_milestone_have_distinct_visual_panels(self):
        with tempfile.TemporaryDirectory() as folder:
            score = Path(folder) / "score.png"
            milestone = Path(folder) / "milestone.png"
            card(score, "乒乓球男单决赛", "甲以4比1战胜乙。", "官方来源", "2026-12-12", 1, 2,
                 {"kind": "比分对比", "score": [4, 1]})
            card(milestone, "乒乓球男单决赛", "甲实现大满贯，成为第11位达成者。",
                 "官方来源", "2026-12-12", 2, 2)
            with Image.open(score) as a, Image.open(milestone) as b:
                self.assertNotEqual(a.crop((1225, 385, 1755, 780)).tobytes(),
                                    b.crop((1225, 385, 1755, 780)).tobytes())

    def test_model_audio_cache_changes_with_script_text(self):
        calls = []

        class FakeSpeech:
            def __init__(self, text, voice, rate):
                calls.append((text, voice, rate))
                self.text = text

            async def save(self, path):
                Path(path).write_bytes(self.text.encode("utf-8"))

        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            with patch("news_agent.video.edge_tts.Communicate", side_effect=FakeSpeech):
                first = asyncio.run(speak([{"text": "第一版新闻稿"}], work, "zh-CN-XiaoxiaoNeural"))[0]
                cached = asyncio.run(speak([{"text": "第一版新闻稿"}], work, "zh-CN-XiaoxiaoNeural"))[0]
                changed = asyncio.run(speak([{"text": "修订后的新闻稿"}], work, "zh-CN-XiaoxiaoNeural"))[0]
            self.assertEqual(first, cached)
            self.assertNotEqual(first, changed)
            self.assertEqual(changed.read_text(encoding="utf-8"), "修订后的新闻稿")
            self.assertEqual(len(calls), 2)

    def test_individual_game_score_chart_requires_two_independent_sources(self):
        refs = [{"source_id": domain, "url": f"https://{domain}.example", "origin": domain,
                 "passage_id": "P1", "stance": "supports", "quote": "甲第二局11比9获胜"}
                for domain in ("a", "b")]
        sentence = {"text": "甲在第二局以11比9战胜乙。", "claims": [{"id": "F1", "evidence": refs}]}
        self.assertEqual(supported_game_score(sentence)["score"], [11, 9])
        self.assertEqual(supported_game_score(sentence)["game"], "二")
        self.assertIsNone(supported_game_score({**sentence, "claims": [{"id": "F1", "evidence": refs[:1]}]}))

    def test_score_chart_requires_matching_win_context_in_both_quotes(self):
        refs = [{"source_id": domain, "url": f"https://{domain}.example", "origin": domain,
                 "passage_id": "P2", "stance": "supports", "quote": quote}
                for domain, quote in [("a", "甲以4∶1的大比分击败乙。"), ("b", "甲以4比1战胜乙。")]]
        sentence = {"text": "甲以4比1的比分击败乙。", "claims": [{"id": "F1", "evidence": refs}]}
        self.assertEqual(supported_score(sentence)["score"], [4, 1])
        refs[1]["quote"] = "首局甲4比1领先。"
        self.assertIsNone(supported_score(sentence))

    def test_chart_requires_two_quotes_with_the_same_denominator(self):
        statement = "铁路客流占全部客流的35%"
        refs = [dict(source_id=i, url=f"https://{i}.example", origin=i, passage_id="P1",
                     stance="supports", quote=statement) for i in ["a", "b"]]
        sentence = dict(text=statement + "。", claims=[dict(id="f", evidence=refs)])
        chart = supported_share(sentence)
        self.assertEqual(chart["percent"], 35)
        self.assertEqual(chart["passages"], [["a", "P1"], ["b", "P1"]])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "chart.png"
            card(path, "图表验证", statement, "样本", "", 1, 1, chart)
            with Image.open(path) as img:
                self.assertNotEqual(img.getpixel((699, 750)), img.getpixel((700, 750)))
        refs[1]["quote"] = "铁路客流占春运客流的35%"
        self.assertIsNone(supported_share(sentence))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_offline_audio_timing_produces_valid_video(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            audio = output / "fixture.wav"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=22050", "-t", "58.3", "-c:a", "pcm_s16le",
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
            adjusted = duration(output / "render_work/timed_voice_001.wav")
            self.assertTrue(60 <= adjusted <= 61)
            self.assertAlmostEqual(duration(output / "news.mp4"), adjusted, delta=0.1)
            self.assertGreater(validate_video_audio(output / "news.mp4")["max_volume"], -25)
            subtitle_track = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "s:0",
                "-show_entries", "stream=codec_name:stream_tags=language", "-of", "json",
                str(output / "news.mp4")])
            stream = json.loads(subtitle_track)["streams"][0]
            self.assertEqual((stream["codec_name"], stream["tags"]["language"]), ("mov_text", "zho"))
            storyboard = json.loads((output / "storyboard.json").read_text(encoding="utf-8"))
            self.assertAlmostEqual(storyboard[0]["end"], adjusted, delta=0.01)
            narration = json.loads((output / "narration.json").read_text(encoding="utf-8"))
            self.assertEqual(narration["segments"][0]["text_sha256"],
                             hashlib.sha256(b"A verified sentence.").hexdigest())
            self.assertEqual(narration["segments"][0]["rendered_audio"],
                             "render_work/timed_voice_001.wav")
            subtitles = (output / "subtitles.srt").read_text(encoding="utf-8")
            self.assertIn(f"00:00:00,000 --> {srt_time(adjusted)}", subtitles)
            self.assertIn("A verified sentence.", subtitles)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_silent_delivered_video_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            silent = Path(folder) / "silent.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                            "color=c=black:s=320x180:r=25", "-f", "lavfi", "-i",
                            "anullsrc=r=48000:cl=stereo", "-t", "60", "-c:v", "libx264",
                            "-c:a", "aac", "-shortest", str(silent)], check=True)
            with self.assertRaisesRegex(ValueError, "effectively silent"):
                validate_video_audio(silent)

    def test_chinese_card_renders_with_installed_font(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "card.png"
            card(image, "暴雨通报", "安置点已经开放。", "官方通报", "2026-12-04T00:00:00", 1, 1)
            self.assertTrue(image.is_file())

    def test_sports_diagram_is_labeled_and_drawn_without_external_footage(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "sports.png"
            card(image, "乒乓球男单决赛", "比赛结果已有两家来源证实。", "官方发布", "2026-12-04", 1, 1)
            with Image.open(image) as rendered:
                self.assertEqual(rendered.getpixel((1573, 501)), (232, 183, 91))


if __name__ == "__main__":
    unittest.main()

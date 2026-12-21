import tempfile
import unittest
import json
import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from news_agent.episode import (EpisodeStore, independently_supported,
                                stated_celsius_value_supported)
from news_agent.delivery import export_revision
from news_agent.production import render_revision
from tests.image_fixture import screenshot_png


class EpisodeTests(unittest.TestCase):
    def test_ntsb_full_name_and_acronym_are_one_origin(self):
        evidence = [
            {"source_id": "a", "stance": "supports", "origin": "National Transportation Safety Board (NTSB)",
             "quote": "The collision occurred on March 26, 2024."},
            {"source_id": "b", "stance": "supports", "origin": "NTSB",
             "quote": "The Dali struck the bridge on March 26, 2024."},
        ]
        urls = {"a": "https://www.ntsb.gov/news/report-a",
                "b": "https://www.ntsb.gov/investigations/report-b"}
        self.assertFalse(independently_supported(evidence, urls, "事故发生在2024年3月26日"))

    def test_global_surface_record_does_not_prove_land_record(self):
        from news_agent.episode import surface_metric_scope_supported

        statement = "2024年全球陆地表面成为有记录以来最热的一年"
        self.assertFalse(surface_metric_scope_supported(
            statement, "Earth's average surface temperature in 2024 was the warmest on record"))
        self.assertTrue(surface_metric_scope_supported(
            statement, "On land, 2024 was the warmest year directly observed"))
        self.assertFalse(surface_metric_scope_supported(
            "2024年全球海洋表面最热", "Global surface temperature was the warmest on record"))
        self.assertFalse(surface_metric_scope_supported(
            "2024年全球海洋表面温度为有记录以来最高",
            "Ocean temperatures were warm in 2024. The land surface had its warmest year on record."))

    def test_nearby_temperature_estimate_is_not_exact_confirmation(self):
        claim = "2024年全球平均气温比基准值高出约1.28摄氏度"
        self.assertFalse(stated_celsius_value_supported(
            claim, "global surface temperature was 1.29°C above the average"))
        self.assertTrue(stated_celsius_value_supported(
            claim, "Global temperatures were around 1.28 degrees Celsius above the baseline"))

    def test_ap_and_associated_press_are_one_reporting_origin(self):
        evidence = [{"source_id": "a", "stance": "supports", "origin": "AP",
                     "quote": "The final ended 6-3, 6-2."},
                    {"source_id": "b", "stance": "supports", "origin": "Associated Press",
                     "quote": "Sabalenka won the final 6-3, 6-2."}]
        urls = {"a": "https://one.example/ap", "b": "https://two.example/ap"}
        self.assertFalse(independently_supported(evidence, urls, "萨巴伦卡赢得决赛"))

    def test_wire_report_does_not_count_as_independent_seismic_measurement(self):
        evidence = [{"source_id": "jma", "stance": "supports", "origin": "jma",
                     "quote": "Magnitude 7.6 provisional"},
                    {"source_id": "ap", "stance": "supports", "origin": "ap",
                     "quote": "A magnitude 7.6 earthquake struck"}]
        urls = {"jma": "https://www.jma.go.jp/report.pdf",
                "ap": "https://ny1.com/ap-story"}
        self.assertFalse(independently_supported(evidence, urls, "地震震级为7.6"))
        self.assertTrue(independently_supported(evidence, urls, "地震发生后展开救援"))

    def test_refresh_requires_unchanged_cited_passage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = EpisodeStore(root)
            try:
                episode_id, base = store.new_episode("Flood update")
                captures = root / "fresh"
                captures.mkdir()
                old_sources = []
                for index in range(2):
                    url = f"https://source-{index}.example"
                    html = f"<article>{index}</article>"
                    snapshot_id = hashlib.sha256((url + html).encode()).hexdigest()[:16]
                    snapshot = {"id": snapshot_id, "url": url, "paragraphs": [
                        {"id": "P1", "text": "Ten people rescued."}]}
                    path = captures / f"{snapshot_id}.json"
                    path.write_text(json.dumps(snapshot), encoding="utf-8")
                    path.with_suffix(".html").write_text(html, encoding="utf-8")
                    path.with_suffix(".png").write_bytes(b"screenshot")
                    old_sources.append(store.add_source(episode_id, snapshot, path.with_suffix(".html"),
                                                        hashlib.sha256(html.encode()).hexdigest()))
                claim_id = store.add_claim(base, "Ten people rescued", [
                    {"source_id": source_id, "passage_id": "P1", "quote": "Ten people rescued",
                     "stance": "supports", "origin": f"reporter-{index}"}
                    for index, source_id in enumerate(old_sources)], "two reports")
                store.add_sentence(base, 1, "Ten people rescued.", [claim_id])
                refreshed = store.refresh_revision(base, captures)
                new_claim = store.manifest(refreshed)["sentences"][0]["claims"][0]
                self.assertEqual(new_claim["status"], "verified")
                self.assertTrue(all(e["source_id"] not in old_sources for e in new_claim["evidence"]))
                first = next(captures.glob("*.json"))
                changed = json.loads(first.read_text(encoding="utf-8"))
                changed["paragraphs"][0]["text"] = "Nine people rescued."
                first.write_text(json.dumps(changed), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "passage changed"):
                    store.refresh_revision(base, captures)
            finally:
                store.close()

    def test_fork_preserves_evidence_and_script_but_requires_fresh_review(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode_id, original = store.new_episode("Flood update")
                source_ids = [store.add_source(episode_id, {
                    "url": f"https://source-{i}.example", "paragraphs": [{"id": "P1", "text": "Ten people rescued."}]},
                    Path(folder) / f"source-{i}.html", "hash") for i in range(2)]
                claim = store.add_claim(original, "Ten people rescued", [
                    {"source_id": source_id, "passage_id": "P1", "quote": "Ten people rescued",
                     "stance": "supports", "origin": f"reporter-{i}"}
                    for i, source_id in enumerate(source_ids)], "two independent reports")
                store.add_sentence(original, 1, "Ten people rescued.", [claim])
                store.review_sentence(store.manifest(original)["sentences"][0]["id"], True, "editor")
                forked = store.fork_revision(original)
                old, new = store.manifest(original), store.manifest(forked)
                self.assertEqual(old["revision"]["episode_id"], new["revision"]["episode_id"])
                self.assertNotEqual(old["sentences"][0]["id"], new["sentences"][0]["id"])
                self.assertEqual(old["sentences"][0]["text"], new["sentences"][0]["text"])
                self.assertEqual(new["sentences"][0]["review_status"], "pending")
                self.assertIsNone(new["revision"]["checked_at"])
                self.assertEqual(len(new["sentences"][0]["claims"][0]["evidence"]), 2)
                self.assertEqual(new["sentences"][0]["claims"][0]["status"], "verified")
            finally:
                store.close()

    def test_new_revision_reuses_event_and_historical_links_are_leads(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode_id, first_revision = store.new_episode("Flood update")
                second_revision = store.new_revision(episode_id)
                self.assertNotEqual(first_revision, second_revision)
                self.assertEqual(store.manifest(second_revision)["revision"]["episode_id"], episode_id)
                store.add_source(episode_id, {"url": "https://example.org/old",
                    "paragraphs": [{"id": "P1", "text": "Old report."}]},
                    Path(folder) / "old.html", "hash")
                self.assertEqual(store.prior_source_leads(episode_id)[0]["url"],
                                 "https://example.org/old")
                with self.assertRaisesRegex(ValueError, "Unknown episode"):
                    store.new_revision("missing")
            finally:
                store.close()

    def test_existing_sentence_table_is_migrated_for_review(self):
        with tempfile.TemporaryDirectory() as folder:
            connection = sqlite3.connect(Path(folder) / "episodes.sqlite3")
            connection.execute("CREATE TABLE sentence (id TEXT PRIMARY KEY, revision_id TEXT, position INTEGER, text TEXT)")
            connection.commit()
            connection.close()
            store = EpisodeStore(Path(folder))
            try:
                columns = {row["name"] for row in store.connection.execute("PRAGMA table_info(sentence)")}
                self.assertTrue({"review_status", "reviewed_at", "reviewed_by"}.issubset(columns))
            finally:
                store.close()

    @patch("news_agent.video.validate_video_audio", return_value={"codec": "aac"})
    def test_reviewed_evidence_and_assets_gate_approval(self, _audio_probe):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode_id, revision_id = store.new_episode("暴雨进展")
                for index in range(2):
                    (Path(folder) / f"{index}.html").write_bytes(f"source-{index}".encode())
                    (Path(folder) / f"{index}.png").write_bytes(screenshot_png())
                source_ids = [store.add_source(episode_id, {
                    "url": f"https://example.org/{index}",
                    "paragraphs": [{"id": "P1", "text": "截至十点，安置点已经开放。"}]},
                    Path(folder) / f"{index}.html", hashlib.sha256(f"source-{index}".encode()).hexdigest())
                    for index in range(2)]
                evidence = [{"source_id": source_id, "passage_id": "P1", "quote": "安置点已经开放",
                             "stance": "supports", "origin": f"origin-{index}"}
                            for index, source_id in enumerate(source_ids)]
                claim_id = store.add_claim(revision_id, "安置点已经开放", evidence, "两处独立核实")
                store.add_claim(revision_id, "安置点仍未开放", [{
                    "source_id": source_ids[0], "passage_id": "P1", "quote": "安置点已经开放",
                    "stance": "contradicts", "origin": "origin-0",
                }], "与已采集通报冲突")
                with self.assertRaisesRegex(ValueError, "supported by its verified fact"):
                    store.add_sentence(revision_id, 1, "安置点已经开放，已有十人受伤。", [claim_id])
                sentence_id = store.add_sentence(revision_id, 1, "安置点已经开放。", [claim_id])
                store.mark_checked(revision_id)
                with self.assertRaisesRegex(ValueError, "rendered video"):
                    store.approve_revision(revision_id, "editor")
                def fake_render(destination, _topic, _checked, sentences, _sources, _target, _voice):
                    (destination / "render_work").mkdir(exist_ok=True)
                    (destination / "render_work/card_001.png").write_bytes(b"test-image")
                    (destination / "render_work/voice_001.mp3").write_bytes(b"test-model-audio")
                    (destination / "storyboard.json").write_text(json.dumps([{
                        "start": 0, "end": 4, "source_ids": sentences[0]["source_ids"],
                        "visual": "文字画面", "image": "card_001.png"}]), encoding="utf-8")
                    (destination / "news.mp4").write_bytes(b"test-video")
                    (destination / "subtitles.srt").write_text(
                        "1\n00:00:00,000 --> 00:00:04,000\n安置点已经开放。\n", encoding="utf-8")
                    (destination / "narration.json").write_text(json.dumps({
                        "provider": "edge-neural", "voice": "zh-CN-XiaoxiaoNeural", "rate": "-10%",
                        "segments": [{"index": 1,
                            "text_sha256": hashlib.sha256(sentences[0]["text"].encode()).hexdigest(),
                            "generated_audio": "render_work/voice_001.mp3",
                            "generated_sha256": hashlib.sha256(b"test-model-audio").hexdigest(),
                            "rendered_audio": "render_work/voice_001.mp3",
                            "rendered_sha256": hashlib.sha256(b"test-model-audio").hexdigest(),
                            "start": 0, "end": 4}],
                    }), encoding="utf-8")

                with patch("news_agent.production.render", side_effect=fake_render):
                    render_revision(store, revision_id, "暴雨进展")
                    render_revision(store, revision_id, "暴雨进展")
                self.assertEqual(len(store.manifest(revision_id)["sentences"][0]["shots"]), 1)
                with self.assertRaisesRegex(ValueError, "script sentence"):
                    store.approve_revision(revision_id, "editor")
                store.review_sentence(sentence_id, True, "editor")
                shot_id = store.manifest(revision_id)["sentences"][0]["shots"][0]["id"]
                with self.assertRaisesRegex(ValueError, "Every shot must pass editorial review"):
                    store.approve_revision(revision_id, "editor")
                store.review_shot(shot_id, True, "editor")
                with self.assertRaisesRegex(ValueError, "capture review"):
                    store.approve_revision(revision_id, "editor")
                for source_id in source_ids:
                    store.review_capture(source_id, True, "正文与截图核对")
                with self.assertRaisesRegex(ValueError, "origin must be reviewed"):
                    store.approve_revision(revision_id, "editor")
                for source_id in source_ids:
                    store.review_evidence_origin(claim_id, source_id, "P1", True)
                # Approval repeats the independence check on the stored evidence,
                # so an older or edited record cannot keep a single-origin claim.
                with store.connection:
                    store.connection.execute("UPDATE evidence SET origin='origin-0' WHERE claim_id=? AND source_id=?",
                                             (claim_id, source_ids[1]))
                with self.assertRaisesRegex(ValueError, "two independent"):
                    store.approve_revision(revision_id, "editor")
                with store.connection:
                    store.connection.execute("UPDATE evidence SET origin='origin-1' WHERE claim_id=? AND source_id=?",
                                             (claim_id, source_ids[1]))
                stale = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
                with store.connection:
                    store.connection.execute("UPDATE source SET captured_at=? WHERE id=?", (stale, source_ids[0]))
                with self.assertRaisesRegex(ValueError, "stale"):
                    store.approve_revision(revision_id, "editor")
                with store.connection:
                    store.connection.execute("UPDATE source SET captured_at=? WHERE id=?",
                                             (datetime.now(timezone.utc).isoformat(), source_ids[0]))
                audio_path = Path(folder) / episode_id / "revisions" / revision_id / "render_work/voice_001.mp3"
                audio_path.write_bytes(b"tampered-audio")
                with self.assertRaisesRegex(ValueError, "audio differs"):
                    store.approve_revision(revision_id, "editor")
                audio_path.write_bytes(b"test-model-audio")
                narration_path = audio_path.parents[1] / "narration.json"
                narration_record = json.loads(narration_path.read_text(encoding="utf-8"))
                narration_path.write_text(json.dumps({**narration_record, "provider": "espeak-ng-diagnostic"}),
                                          encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "neural TTS provider"):
                    store.approve_revision(revision_id, "editor")
                narration_path.write_text(json.dumps(narration_record), encoding="utf-8")
                subtitles_path = audio_path.parents[1] / "subtitles.srt"
                subtitles_path.write_text(
                    "1\n00:00:00,000 --> 00:00:04,000\n未经核实的新事实。\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "subtitle text differs"):
                    store.approve_revision(revision_id, "editor")
                subtitles_path.write_text(
                    "1\n00:00:00,000 --> 00:00:04,000\n安置点已经开放。\n", encoding="utf-8")
                image_path = audio_path.parent / "card_001.png"
                image_path.write_bytes(b"tampered-image")
                with self.assertRaisesRegex(ValueError, "Generated visual differs"):
                    store.approve_revision(revision_id, "editor")
                image_path.write_bytes(b"test-image")
                store.approve_revision(revision_id, "editor")
                manifest = store.manifest(revision_id)
                self.assertEqual(manifest["revision"]["status"], "approved")
                self.assertEqual(len(manifest["sentences"][0]["claims"][0]["evidence"]), 2)
                delivered = export_revision(store, revision_id, Path(folder) / "delivery-v1")
                self.assertIn("安置点已经开放", (delivered / "script.md").read_text(encoding="utf-8"))
                self.assertIn("https://example.org/0", (delivered / "script.md").read_text(encoding="utf-8"))
                report = (delivered / "verification.md").read_text(encoding="utf-8")
                self.assertIn("## 存在冲突的信息", report)
                self.assertIn("安置点仍未开放", report)
                self.assertTrue((delivered / "manifest.json").is_file())
                self.assertTrue((delivered / "subtitles.srt").is_file())
                self.assertTrue((delivered / "narration.json").is_file())
                self.assertTrue((delivered / "render_work/voice_001.mp3").is_file())
                visual = manifest["sentences"][0]["shots"][0]["generated_visual"]
                self.assertEqual(hashlib.sha256((delivered / visual["path"]).read_bytes()).hexdigest(), visual["sha256"])
                media_dir = store.root / episode_id / "revisions" / revision_id
                (media_dir / visual["path"]).write_bytes(b"replacement-image")
                with self.assertRaisesRegex(ValueError, "Generated image differs"):
                    export_revision(store, revision_id, Path(folder) / "modified-image")
                self.assertFalse((Path(folder) / "modified-image").exists())
                (media_dir / visual["path"]).write_bytes((delivered / visual["path"]).read_bytes())
                for name in ["news.mp4", "subtitles.srt"]:
                    with self.subTest(name=name):
                        (media_dir / name).write_bytes(b"replacement")
                        with self.assertRaisesRegex(ValueError, "differs from approved"):
                            export_revision(store, revision_id, Path(folder) / "modified")
                        self.assertFalse((Path(folder) / "modified").exists())
                        (media_dir / name).write_bytes((delivered / name).read_bytes())
                with self.assertRaises(ValueError):
                    store.add_sentence(revision_id, 2, "新句子。", [claim_id])
                store.review_capture(source_ids[0], False, "截图含弹窗")
                self.assertEqual(store.manifest(revision_id)["revision"]["status"], "needs_review")
                with self.assertRaises(ValueError):
                    export_revision(store, revision_id, Path(folder) / "delivery-v2")
            finally:
                store.close()

    def test_syndicated_passage_is_not_a_second_source(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode_id, revision_id = store.new_episode("赛事回顾")
                syndicated = ("记者从赛事组委会了解到，比赛自上午九点开始，来自十二个代表队的选手依次出场，"
                             "现场约有三千名观众观赛，组委会在赛后公布了下一站的举办时间。")
                own = ("本报记者在现场统计，上午九点开赛时看台上坐无虚席，十二支代表队先后入场，"
                       "据主办方给出的数字，当天入场观众约为三千人。")
                source_ids = []
                for index in range(2):
                    (Path(folder) / f"{index}.html").write_bytes(f"source-{index}".encode())
                    source_ids.append(store.add_source(episode_id, {
                        "url": f"https://example.org/{index}",
                        "paragraphs": [{"id": "P1", "text": syndicated}]},
                        Path(folder) / f"{index}.html",
                        hashlib.sha256(f"source-{index}".encode()).hexdigest()))
                quote = syndicated[24:48]
                self.assertIn(quote, syndicated)
                claim_id = store.add_claim(revision_id, "约三千名观众到场观赛", [{
                    "source_id": source_id, "passage_id": "P1", "quote": quote,
                    "stance": "supports", "origin": f"origin-{index}"}
                    for index, source_id in enumerate(source_ids)], "两段文字完全相同")
                self.assertEqual(store.manifest(revision_id)["claims"][0]["status"], "unverified")
                # A short quote does not hide that the whole paragraph is the same text.
                second = store.add_claim(revision_id, "比赛在上午九点开始", [{
                    "source_id": source_id, "passage_id": "P1", "quote": "观众观赛",
                    "stance": "supports", "origin": f"origin-{index}"} for index, source_id in enumerate(source_ids)],
                    "引文很短，但两段文字完全相同")
                self.assertEqual(store.manifest(revision_id)["claims"][1]["status"], "unverified")
                # The same wire text republished with minor edits is still one origin.
                with store.connection:
                    store.connection.execute("UPDATE passage SET text=? WHERE source_id=?",
                                             (syndicated.replace("上午九点", "早上九点"), source_ids[1]))
                third = store.add_claim(revision_id, "约三千名观众到场观赛", [{
                    "source_id": source_id, "passage_id": "P1", "quote": quote,
                    "stance": "supports", "origin": f"origin-{index}"} for index, source_id in enumerate(source_ids)],
                    "仅有零星改字")
                self.assertEqual(store.manifest(revision_id)["claims"][2]["status"], "unverified")
                with store.connection:
                    store.connection.execute("UPDATE passage SET text=? WHERE source_id=?", (own, source_ids[1]))
                fourth = store.add_claim(revision_id, "约三千名观众到场观赛", [{
                    "source_id": source_ids[0], "passage_id": "P1", "quote": quote,
                    "stance": "supports", "origin": "origin-0"},
                    {"source_id": source_ids[1], "passage_id": "P1", "quote": "观众约为三千人",
                     "stance": "supports", "origin": "origin-1"}], "两篇各自成稿")
                self.assertEqual(store.manifest(revision_id)["claims"][3]["status"], "verified")
            finally:
                store.close()

    def test_invalid_quote_rolls_back_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode_id, revision_id = store.new_episode("测试")
                source_id = store.add_source(episode_id, {"url": "https://example.org",
                    "paragraphs": [{"id": "P1", "text": "真实文字"}]}, Path(folder) / "source.html", "hash")
                with self.assertRaises(ValueError):
                    store.add_claim(revision_id, "错误文字", [{"source_id": source_id,
                        "passage_id": "P1", "quote": "编造摘录", "stance": "supports", "origin": "a"}], "测试")
                count = store.connection.execute("SELECT count(*) FROM claim").fetchone()[0]
                self.assertEqual(count, 0)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

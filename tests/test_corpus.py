import tempfile
import unittest
from pathlib import Path
from PIL import Image

from news_agent.cli import main as cli_main
from news_agent.corpus import inventory, resolve_capture_path, review_queue, validate_corpus
from news_agent.episode import EpisodeStore, file_sha256
from tests.image_fixture import screenshot_png


class CorpusTests(unittest.TestCase):
    def test_rejected_capture_does_not_support_old_verified_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("桥梁坍塌")
                sources = []
                for index in range(2):
                    html = root / f"source{index}.html"
                    html.write_text("The bridge collapsed.", encoding="utf-8")
                    html.with_suffix(".png").write_bytes(screenshot_png())
                    sources.append(store.add_source(episode, {
                        "url": f"https://agency{index}.example/bridge",
                        "paragraphs": [{"id": "P1", "text": "The bridge collapsed."}]},
                        html, file_sha256(html)))
                claim = store.add_claim(revision, "桥梁坍塌", [
                    {"source_id": source, "passage_id": "P1", "quote": "The bridge collapsed.",
                     "stance": "supports", "origin": f"agency{index}"}
                    for index, source in enumerate(sources)], "legacy")
                self.assertEqual(store.manifest(revision)["claims"][0]["status"], "verified")
                store.review_capture(sources[1], False, "Screenshot showed an access challenge")
            finally:
                store.close()
            record = inventory(runs)[0]
            self.assertEqual(record["policy_drift_claims"], 1)
            self.assertFalse(record["ready_for_freeze"])

    def test_policy_drift_rejects_mismatched_temperature_estimate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("2024年全球平均气温")
                passages = [
                    "NOAA reports 1.29°C above its 20th-century average.",
                    "NASA reports 1.28 degrees Celsius above its baseline.",
                ]
                evidence = []
                for index, passage in enumerate(passages):
                    html = root / f"source{index}.html"
                    html.write_text(passage, encoding="utf-8")
                    html.with_suffix(".png").write_bytes(screenshot_png())
                    source = store.add_source(episode, {
                        "url": f"https://agency{index}.example/climate",
                        "paragraphs": [{"id": "P1", "text": passage}]},
                        html, file_sha256(html))
                    evidence.append({"source_id": source, "passage_id": "P1",
                                     "quote": passage, "stance": "supports", "origin": f"agency{index}"})
                claim = store.add_claim(revision, "2024年全球气温高出基准值1.28摄氏度", evidence, "legacy")
                store.connection.execute("UPDATE claim SET status='verified' WHERE id=?", (claim,))
                store.connection.commit()
            finally:
                store.close()
            record = inventory(runs)[0]
            self.assertEqual(record["policy_drift_claims"], 1)
            self.assertFalse(record["ready_for_freeze"])

    def test_policy_drift_rejects_african_record_as_world_record(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("巴黎奥运会男子200米决赛")
                sources = []
                passages = [
                    "| 1 | Letsile TEBOGO | BOT | 19.46 AR | 0.162 |",
                    "Tebogo won in an African record time of 19.46.",
                ]
                for index, passage in enumerate(passages):
                    html = root / f"source{index}.html"
                    html.write_text(passage, encoding="utf-8")
                    html.with_suffix(".png").write_bytes(screenshot_png())
                    sources.append(store.add_source(episode, {
                        "url": f"https://results{index}.example/200m",
                        "paragraphs": [{"id": "P1", "text": passage}]},
                        html, file_sha256(html)))
                claim = store.add_claim(revision, "特博戈以19.46秒打破世界纪录", [
                    {"source_id": source, "passage_id": "P1", "quote": passage,
                     "stance": "supports", "origin": f"results{index}"}
                    for index, (source, passage) in enumerate(zip(sources, passages))], "legacy")
                store.connection.execute("UPDATE claim SET status='verified' WHERE id=?", (claim,))
                store.connection.commit()
            finally:
                store.close()
            record = inventory(runs)[0]
            self.assertEqual(record["policy_drift_claims"], 1)
            self.assertFalse(record["ready_for_freeze"])

    def test_policy_drift_invalidates_old_verified_forecast_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("2023年全球气温报告")
                sources = []
                passages = [
                    "NOAAGlobalTempv5 is expected to report 2023 as the warmest year on record.",
                    "NOAA ranks 2023 as the warmest year in its global temperature record.",
                ]
                for index, passage in enumerate(passages):
                    html = root / f"source{index}.html"
                    html.write_text(passage, encoding="utf-8")
                    html.with_suffix(".png").write_bytes(screenshot_png())
                    sources.append(store.add_source(episode, {
                        "url": f"https://agency{index}.example/report",
                        "paragraphs": [{"id": "P1", "text": passage}]},
                        html, file_sha256(html)))
                claim = store.add_claim(revision, "NOAA将2023年列为有记录以来最热的一年", [
                    {"source_id": source, "passage_id": "P1", "quote": passage,
                     "stance": "supports", "origin": f"agency{index}"}
                    for index, (source, passage) in enumerate(zip(sources, passages))], "legacy")
                store.connection.execute("UPDATE claim SET status='verified' WHERE id=?", (claim,))
                store.connection.commit()
            finally:
                store.close()
            record = inventory(runs)[0]
            self.assertEqual(record["policy_drift_claims"], 1)
            self.assertFalse(record["ready_for_freeze"])
            case = {"id": "climate_legacy", "event_key": "climate_2023", "split": "development",
                    "category": "statistics", "runs_dir": str(runs), "revision_id": revision,
                    "evidence_sha256": record["evidence_sha256"],
                    "source_urls": [f"https://agency{index}.example/report" for index in range(2)]}
            with self.assertRaisesRegex(ValueError, "fail current evidence policy"):
                validate_corpus([case], strict=False, base_dir=root)

    def test_review_queue_deduplicates_artifacts_but_keeps_each_source_decision(self):
        gap = {"url": "https://example.org/story", "snapshot_sha256_actual": "a" * 64,
               "screenshot_sha256_actual": "b" * 64, "reason": "capture_review_required",
               "snapshot_path": "/case/source.html", "screenshot_path": "/case/source.png"}
        records = [{"candidate": True, "runs_dir": f"/runs/case{index}",
                    "revision_id": f"revision-{index}", "topic": "same event",
                    "source_review_gaps": [{**gap, "source_id": f"source-{index}"}]}
                   for index in range(2)]
        queue = review_queue(records)
        self.assertEqual(len(queue), 1)
        self.assertEqual({item["source_id"] for item in queue[0]["instances"]},
                         {"source-0", "source-1"})

    def test_legacy_relative_capture_resolves_against_its_own_database(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder) / "news-agent"
            database = repo / "runs" / "case" / "episodes.sqlite3"
            database.parent.mkdir(parents=True)
            database.write_bytes(b"")
            capture = repo / "runs" / "case" / "evidence" / "source.html"
            capture.parent.mkdir()
            capture.write_text("source", encoding="utf-8")
            self.assertEqual(resolve_capture_path("runs/case/evidence/source.html", database),
                             capture.resolve())

    def test_capture_review_rejects_blank_or_undecodable_screenshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            html = root / "source.html"
            html.write_text("Visible source text", encoding="utf-8")
            store = EpisodeStore(root / "runs")
            try:
                episode, _revision = store.new_episode("Source review")
                source = store.add_source(episode, {
                    "url": "https://source.example/report",
                    "paragraphs": [{"id": "P1", "text": "Visible source text"}]},
                    html, file_sha256(html))
                Image.new("RGB", (16, 16), "white").save(html.with_suffix(".png"))
                with self.assertRaisesRegex(ValueError, "screenshot is blank"):
                    store.review_capture(source, True, "blank page")
                html.with_suffix(".png").write_bytes(b"not a PNG")
                with self.assertRaisesRegex(ValueError, "valid image"):
                    store.review_capture(source, True, "invalid page")
                html.with_suffix(".png").write_bytes(screenshot_png())
                store.review_capture(source, True, "visible source inspected")
            finally:
                store.close()

    def test_repeated_podium_wordings_do_not_meet_three_fact_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = EpisodeStore(root / "runs")
            try:
                episode, revision = store.new_episode("女子100米栏奥运决赛")
                sources = [store.add_source(episode, {
                    "url": f"https://independent{index}.example/results",
                    "paragraphs": [{"id": "P1", "text": "| 1 | Masai Russell | 12.33 |"}]},
                    root / f"source{index}.html", "digest") for index in range(2)]
                for statement in ("Masai Russell以12.33秒获得金牌",
                                  "美国选手Masai Russell以12.33秒获得金牌",
                                  "决赛中Masai Russell以12.33秒获得金牌"):
                    store.add_claim(revision, statement, [
                        {"source_id": source, "passage_id": "P1",
                         "quote": "| 1 | Masai Russell | 12.33 |", "stance": "supports",
                         "origin": f"independent{index}"}
                        for index, source in enumerate(sources)], "two sources")
            finally:
                store.close()
            record = inventory(root)[0]
            self.assertEqual(record["verified_claims"], 3)
            self.assertEqual(record["distinct_verified_claims"], 1)
            self.assertFalse(record["candidate"])
            self.assertFalse(record["ready_for_freeze"])
            case = {"id": "podium_case", "event_key": "hurdles_final", "split": "development",
                    "category": "sports", "runs_dir": str(root / "runs"),
                    "revision_id": revision, "evidence_sha256": record["evidence_sha256"],
                    "source_urls": record["source_urls"]}
            with self.assertRaisesRegex(ValueError, "three verified claims"):
                validate_corpus([case], strict=False, base_dir=root)

    def test_inventory_freezes_verified_evidence_and_rejects_drift(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("奥运决赛")
                sources = []
                for index in range(2):
                    snapshot = root / f"site{index}.html"
                    snapshot.write_text("甲获得金牌，乙获得银牌，比赛于8月4日举行。", encoding="utf-8")
                    snapshot.with_suffix(".png").write_bytes(screenshot_png())
                    source = store.add_source(episode, {"url": f"https://site{index}.example/report",
                        "paragraphs": [{"id": "P1", "text": "甲获得金牌，乙获得银牌，比赛于8月4日举行。"}]},
                        snapshot, file_sha256(snapshot))
                    store.review_capture(source, True, "snapshot checked")
                    sources.append(source)
                for fact in ("甲获得金牌", "乙获得银牌", "比赛于8月4日举行"):
                    evidence = [{"source_id": source, "passage_id": "P1", "quote": fact,
                                 "stance": "supports", "origin": f"site{index}"}
                                for index, source in enumerate(sources)]
                    store.add_claim(revision, fact, evidence, "two sources")
            finally:
                store.close()
            record = inventory(root)[0]
            self.assertTrue(record["candidate"])
            self.assertTrue(record["ready_for_freeze"])
            self.assertEqual(record["source_review_gaps"], [])
            self.assertEqual(record["verified_claims"], 3)
            case = {"id": "sports_01", "event_key": "olympic_final_2024", "split": "development",
                    "category": "sports", "runs_dir": str(runs), "revision_id": revision,
                    "evidence_sha256": record["evidence_sha256"],
                    "source_urls": record["source_urls"]}
            self.assertEqual(validate_corpus([case], strict=False, base_dir=root)["cases"], 1)
            (root / "site0.html").write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Source HTML"):
                validate_corpus([case], strict=False, base_dir=root)
            (root / "site0.html").write_text("甲获得金牌，乙获得银牌，比赛于8月4日举行。", encoding="utf-8")
            (root / "site0.png").write_bytes(b"altered screenshot")
            with self.assertRaisesRegex(ValueError, "Source screenshot changed"):
                validate_corpus([case], strict=False, base_dir=root)
            (root / "site0.png").write_bytes(screenshot_png())
            with self.assertRaisesRegex(ValueError, "Source URLs differ"):
                validate_corpus([{**case, "source_urls": ["https://unrelated.example/report",
                                                     case["source_urls"][0]]}],
                                strict=False, base_dir=root)
            with self.assertRaisesRegex(ValueError, "Unknown saved revision"):
                validate_corpus([{**case, "revision_id": "missing"}],
                                strict=False, base_dir=root)
            with self.assertRaisesRegex(ValueError, "18 development"):
                validate_corpus([case], strict=True, base_dir=root)
            store = EpisodeStore(runs)
            with store.connection:
                store.connection.execute("""UPDATE claim SET statement='Changed' WHERE id=(
                    SELECT id FROM claim WHERE revision_id=? LIMIT 1)""", (revision,))
            store.close()
            with self.assertRaisesRegex(ValueError, "Frozen evidence changed"):
                validate_corpus([case], strict=False, base_dir=root)

    def test_duplicate_event_rejected(self):
        sample = {"id": "case_a", "event_key": "same_event", "split": "development",
                  "category": "sports", "runs_dir": "runs/a", "revision_id": "r1",
                  "evidence_sha256": "0" * 64, "source_urls": ["https://a", "https://b"]}
        with self.assertRaisesRegex(ValueError, "event_key"):
            validate_corpus([sample, {**sample, "id": "case_b"}], strict=False)
        with self.assertRaisesRegex(ValueError, "Source URL reused"):
            validate_corpus([sample, {**sample, "id": "case_b", "event_key": "other_event"}],
                            strict=False)

    def test_inventory_lists_capture_review_gaps_and_cli_records_review(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("奥运决赛")
                source_ids = []
                for index in range(2):
                    snapshot = root / f"site{index}.html"
                    snapshot.write_text("甲获得金牌，乙获得银牌，比赛于8月4日举行。", encoding="utf-8")
                    snapshot.with_suffix(".png").write_bytes(screenshot_png())
                    source_ids.append(store.add_source(episode, {
                        "url": f"https://site{index}.example/report",
                        "paragraphs": [{"id": "P1", "text": "甲获得金牌，乙获得银牌，比赛于8月4日举行。"}]},
                        snapshot, file_sha256(snapshot)))
                for fact in ("甲获得金牌", "乙获得银牌", "比赛于8月4日举行"):
                    store.add_claim(revision, fact, [
                        {"source_id": source, "passage_id": "P1", "quote": fact,
                         "stance": "supports", "origin": f"site{index}"}
                        for index, source in enumerate(source_ids)], "two sources")
            finally:
                store.close()
            record = inventory(root)[0]
            self.assertEqual({gap["source_id"] for gap in record["source_review_gaps"]},
                             set(source_ids))
            self.assertFalse(record["ready_for_freeze"])
            broken = root / "site0.png"
            broken.write_bytes(b"not a screenshot")
            gaps = inventory(root)[0]["source_review_gaps"]
            self.assertEqual(next(gap["reason"] for gap in gaps if gap["source_id"] == source_ids[0]),
                             "source_artifact_changed_or_missing")
            broken.write_bytes(screenshot_png())
            for source_id in source_ids:
                self.assertEqual(cli_main(["--runs-dir", str(runs), "source-review", source_id,
                                           "--decision", "approve", "--note", "screenshot inspected"]), 0)
            self.assertTrue(inventory(root)[0]["ready_for_freeze"])

    def test_stale_verified_rows_do_not_bypass_current_independence_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("storm")
                source_ids = []
                for index, url in enumerate(("https://www.ncei.noaa.gov/story",
                                             "https://www.weather.gov/story")):
                    source_ids.append(store.add_source(episode, {
                        "url": url, "paragraphs": [{"id": "P1", "text": "Storm reached coast."}]},
                        root / f"source{index}.html", "digest"))
                for number in range(3):
                    store.add_claim(revision, f"Storm fact {number}", [
                        {"source_id": source_id, "passage_id": "P1",
                         "quote": "Storm reached coast.", "stance": "supports",
                         "origin": origin}
                        for source_id, origin in zip(source_ids, ("NCEI", "NWS"))], "reason")
                with store.connection:
                    store.connection.execute("UPDATE claim SET status='verified' WHERE revision_id=?",
                                             (revision,))
            finally:
                store.close()
            record = inventory(root)[0]
            self.assertEqual(record["verified_claims"], 0)
            self.assertFalse(record["candidate"])
            case = {"id": "storm_case", "event_key": "storm_event", "split": "development",
                    "category": "public_safety", "runs_dir": str(runs),
                    "revision_id": revision, "evidence_sha256": record["evidence_sha256"],
                    "source_urls": ["https://www.ncei.noaa.gov/story",
                                    "https://www.weather.gov/story"]}
            with self.assertRaisesRegex(ValueError, "fail current evidence policy"):
                validate_corpus([case], strict=False, base_dir=root)


if __name__ == "__main__":
    unittest.main()

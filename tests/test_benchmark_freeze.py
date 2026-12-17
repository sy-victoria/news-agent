import json
import tempfile
import unittest
from pathlib import Path

from news_agent.benchmark_freeze import freeze_case
from news_agent.episode import EpisodeStore, file_sha256
from tests.image_fixture import screenshot_png


class BenchmarkFreezeTests(unittest.TestCase):
    def test_requires_reviewed_sources_and_rejects_duplicate_case(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            runs = root / "runs"
            candidates = root / "candidates.json"
            manifest = root / "benchmarks" / "cases.json"
            candidates.write_text(json.dumps([{"id": "sports_final", "event_key": "final_2024",
                "category": "sports", "proposed_split": "development"}]), encoding="utf-8")
            store = EpisodeStore(runs)
            try:
                episode, revision = store.new_episode("奥运决赛")
                sources = []
                for index in range(2):
                    snapshot = root / f"source{index}.html"
                    snapshot.write_text("甲夺金。乙摘银。比赛于8月4日举行。", encoding="utf-8")
                    snapshot.with_suffix(".png").write_bytes(screenshot_png())
                    sources.append(store.add_source(episode, {"url": f"https://site{index}.example/report",
                        "paragraphs": [{"id": "P1", "text": "甲夺金。乙摘银。比赛于8月4日举行。"}]},
                        snapshot, file_sha256(snapshot)))
                for fact in ("甲夺金", "乙摘银", "比赛于8月4日举行"):
                    store.add_claim(revision, fact, [{"source_id": source, "passage_id": "P1",
                        "quote": fact, "stance": "supports", "origin": f"site{index}"}
                        for index, source in enumerate(sources)], "two sources")
                with self.assertRaisesRegex(ValueError, "not ready for freeze"):
                    freeze_case(candidates, "sports_final", runs, revision, manifest)
                self.assertFalse(manifest.exists())
                for source in sources:
                    store.review_capture(source, True, "source and screenshot inspected")
            finally:
                store.close()
            case = freeze_case(candidates, "sports_final", runs, revision, manifest)
            self.assertEqual(case["revision_id"], revision)
            self.assertEqual(case["source_urls"], ["https://site0.example/report",
                                                   "https://site1.example/report"])
            with self.assertRaisesRegex(ValueError, "unique identifiers"):
                freeze_case(candidates, "sports_final", runs, revision, manifest)
            self.assertEqual(len(json.loads(manifest.read_text(encoding="utf-8"))), 1)

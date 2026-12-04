import tempfile
import unittest
from pathlib import Path

from news_agent.episode import EpisodeStore
from news_agent.delivery import export_revision


class EpisodeTests(unittest.TestCase):
    def test_reviewed_evidence_and_assets_gate_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode_id, revision_id = store.new_episode("暴雨进展")
                source_ids = [store.add_source(episode_id, {
                    "url": f"https://example.org/{index}",
                    "paragraphs": [{"id": "P1", "text": "截至十点，安置点已经开放。"}]},
                    Path(folder) / f"{index}.html", str(index)) for index in range(2)]
                evidence = [{"source_id": source_id, "passage_id": "P1", "quote": "安置点已经开放",
                             "stance": "supports", "origin": f"origin-{index}"}
                            for index, source_id in enumerate(source_ids)]
                claim_id = store.add_claim(revision_id, "安置点已经开放", evidence, "两处独立核实")
                sentence_id = store.add_sentence(revision_id, 1, "安置点已经开放。", [claim_id])
                store.add_shot(revision_id, sentence_id, 0, 4000, "两处来源")
                store.mark_checked(revision_id)
                with self.assertRaisesRegex(ValueError, "capture review"):
                    store.approve_revision(revision_id, "editor")
                for source_id in source_ids:
                    store.review_capture(source_id, True, "正文与截图核对")
                store.approve_revision(revision_id, "editor")
                manifest = store.manifest(revision_id)
                self.assertEqual(manifest["revision"]["status"], "approved")
                self.assertEqual(len(manifest["sentences"][0]["claims"][0]["evidence"]), 2)
                video = Path(folder) / episode_id / "revisions" / revision_id / "news.mp4"
                video.write_bytes(b"test-video")
                delivered = export_revision(store, revision_id, Path(folder) / "delivery-v1")
                self.assertIn("安置点已经开放", (delivered / "script.md").read_text(encoding="utf-8"))
                self.assertTrue((delivered / "manifest.json").is_file())
                with self.assertRaises(ValueError):
                    store.add_sentence(revision_id, 2, "新句子。", [claim_id])
                store.review_capture(source_ids[0], False, "截图含弹窗")
                self.assertEqual(store.manifest(revision_id)["revision"]["status"], "needs_review")
                with self.assertRaises(ValueError):
                    export_revision(store, revision_id, Path(folder) / "delivery-v2")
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

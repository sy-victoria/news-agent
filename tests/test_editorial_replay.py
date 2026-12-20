import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.editorial_replay import lock_revision, run_editorial_lock
from news_agent.episode import EpisodeStore


class EditorialReplayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        store = EpisodeStore(self.root / "ledger")
        self.episode, self.revision = store.new_episode("甲队比赛结果")
        statement = "甲队以3比1战胜乙队。"
        evidence = []
        for index in range(2):
            snapshot = {"url": f"https://source{index}.example/report",
                        "publisher": f"source{index}",
                        "paragraphs": [{"id": "P1", "text": statement}]}
            html = self.root / f"source{index}.html"
            html.write_text(f"<article>{statement}</article>", encoding="utf-8")
            html.with_suffix(".json").write_text(json.dumps(snapshot), encoding="utf-8")
            source_id = store.add_source(self.episode, snapshot, html, "fixed-html-hash")
            evidence.append({"source_id": source_id, "passage_id": "P1",
                             "quote": statement, "stance": "supports",
                             "origin": f"source{index}.example"})
        claim_id = store.add_claim(self.revision, statement, evidence, "two independent sources")
        self.assertEqual(store.manifest(self.revision)["claims"][0]["status"], "verified")
        self.claim_id = claim_id
        store.close()
        self.lock_path = self.root / "fact-lock.json"
        self.result_path = self.root / "result.json"

    def test_replays_from_frozen_claims_without_modifying_ledger(self):
        lock = lock_revision(self.root / "ledger", self.revision, self.lock_path)
        self.assertEqual(lock["facts"][0]["claim_id"], self.claim_id)
        self.assertNotIn("quote", lock["claims"][0]["evidence"][0])
        self.assertEqual(len(lock["claims"][0]["evidence"][0]["quote_sha256"]), 64)
        with self.assertRaises(FileExistsError):
            lock_revision(self.root / "ledger", self.revision, self.lock_path)

        def writer(_topic, _style, _duration, approved):
            return ([{"text": approved[0]["fact"], "fact_id": approved[0]["id"]}],
                    {"writer": "fixture"})

        with patch("news_agent.editorial_replay.editorial_draft", side_effect=writer):
            result = run_editorial_lock(self.lock_path, self.result_path)
        self.assertEqual(result["status"], "writing_gate_failed")
        self.assertEqual(result["locked_fact_count"], 1)
        self.assertEqual(result["script"][0]["claims"][0]["id"], self.claim_id)
        self.assertEqual(result["editorial_audit"], {"writer": "fixture"})
        self.assertEqual(result["classification"], "fixed_claims_editorial_only_not_unattended_acceptance")
        self.assertEqual(json.loads(self.result_path.read_text(encoding="utf-8"))["lock_sha256"],
                         result["lock_sha256"])
        store = EpisodeStore(self.root / "ledger")
        try:
            self.assertEqual(len(store.manifest(self.revision)["sentences"]), 0)
        finally:
            store.close()

    def test_tampered_fact_link_is_rejected_before_writer(self):
        lock_revision(self.root / "ledger", self.revision, self.lock_path)
        lock = json.loads(self.lock_path.read_text(encoding="utf-8"))
        lock["facts"][0]["fact"] = "甲队以4比1战胜乙队。"
        self.lock_path.write_text(json.dumps(lock, ensure_ascii=False), encoding="utf-8")
        with patch("news_agent.editorial_replay.editorial_draft") as writer:
            with self.assertRaisesRegex(ValueError, "Fact links"):
                run_editorial_lock(self.lock_path, self.result_path)
            writer.assert_not_called()
        self.assertFalse(self.result_path.exists())


if __name__ == "__main__":
    unittest.main()

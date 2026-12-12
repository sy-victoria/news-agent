import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from news_agent.editorial import make_brief, write_from_brief, semantic_certificate, semantic_surface_guard
from news_agent.episode import EpisodeStore


class EditorialTests(unittest.TestCase):
    def setUp(self):
        self.facts = [
            {"id": "F1", "fact": "8月4日，甲队以3比1战胜乙队。", "evidence": [
                {"source_id": "S1", "stance": "supports"}, {"source_id": "S2", "stance": "supports"}]},
            {"id": "F2", "fact": "甲队获得冠军。", "evidence": [
                {"source_id": "S1", "stance": "supports"}, {"source_id": "S3", "stance": "supports"}]},
        ]

    def test_brief_drops_unknown_and_repeated_facts(self):
        with patch("news_agent.editorial.model_json", return_value={
            "angle": "冠军结果", "beats": [
                {"purpose": "导语", "fact_ids": ["F1", "F9"]},
                {"purpose": "经过", "fact_ids": ["F1", "F2"]}]}):
            brief = make_brief("比赛", "flash", 60, self.facts)
        self.assertEqual([beat["fact_ids"] for beat in brief["beats"]], [["F1"], ["F2"]])
        self.assertEqual(brief["omitted_fact_ids"], [])

    def test_invented_detail_falls_back_to_cited_fact(self):
        brief = {"duration_seconds": 60, "beats": [{"fact_ids": ["F1"]}]}
        with patch("news_agent.editorial.model_json", return_value={"sentences": [
            {"text": "甲队在加时赛中以3比1逆转乙队。", "fact_ids": ["F1"]},
            {"text": "甲队获胜。", "fact_ids": [{"bad": "id"}]},
        ]}):
            sentences, audit = write_from_brief(brief, self.facts)
        self.assertEqual(sentences[0]["text"], self.facts[0]["fact"])
        self.assertEqual(sentences[0]["source_ids"], ["S1", "S2"])
        self.assertEqual([item["reason"] for item in audit["rejected"]],
                         ["surface_guard_failed", "invalid_fact_links_or_length"])

    def test_checked_paraphrase_is_stored_and_survives_fork(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode, revision = store.new_episode("比赛")
                evidence = []
                for index in range(2):
                    source = store.add_source(episode, {"url": f"https://site{index}.example/report",
                        "publisher": f"site{index}", "paragraphs": [{"id": "P1", "text": self.facts[0]["fact"]}]},
                        Path(folder) / f"site{index}.html", "digest")
                    evidence.append({"source_id": source, "passage_id": "P1",
                        "quote": self.facts[0]["fact"], "stance": "supports", "origin": f"site{index}"})
                claim = store.add_claim(revision, self.facts[0]["fact"], evidence, "two sources")
                spoken = "甲队在8月4日以3比1击败乙队。"
                certificate = semantic_certificate(spoken, self.facts[0]["fact"], "direct paraphrase")
                with self.assertRaises(ValueError):
                    store.add_sentence(revision, 1, spoken, [claim])
                store.add_sentence(revision, 1, spoken, [claim], validation=certificate)
                fork = store.fork_revision(revision)
                self.assertEqual(store.manifest(fork)["sentences"][0]["text"], spoken)
                self.assertEqual(store.manifest(fork)["sentences"][0]["validation_json"],
                                 store.manifest(revision)["sentences"][0]["validation_json"])
            finally:
                store.close()

    def test_surface_guard_rejects_implied_lead_and_new_score(self):
        basis = "樊振东在第四局以11比8获胜。"
        self.assertFalse(semantic_surface_guard("樊振东扩大领先优势。", basis))
        self.assertFalse(semantic_surface_guard("樊振东以12比8获胜。", basis))
        self.assertTrue(semantic_surface_guard("第四局，樊振东以11比8获胜。", basis))


if __name__ == "__main__":
    unittest.main()

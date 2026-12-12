import unittest
from unittest.mock import patch

from news_agent.editorial import make_brief, write_from_brief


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
                         ["unsupported_wording", "invalid_fact_links_or_length"])


if __name__ == "__main__":
    unittest.main()

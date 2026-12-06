import unittest
from unittest.mock import patch

from news_agent.app import verify, check_script


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.sources = [
            {"id": "S1", "publisher": "official.example", "text": "截至今日，共有十人获救。"},
            {"id": "S2", "publisher": "reporter.example", "text": "记者核实，截至今日，共有十人获救。"},
            {"id": "S3", "publisher": "copy.example", "text": "转发通报：截至今日，共有十人获救。另一报道说共有九人获救。"},
        ]

    def test_two_independent_origins_required(self):
        claim = {"fact": "十人获救", "evidence": [
            {"source_id": "S1", "quote": "共有十人获救", "stance": "supports", "origin": "official"},
            {"source_id": "S3", "quote": "共有十人获救", "stance": "supports", "origin": "official"}]}
        self.assertEqual(verify([claim], self.sources)[0]["status"], "unverified")
        claim["evidence"].append({"source_id": "S2", "quote": "共有十人获救", "stance": "supports", "origin": "reporter"})
        self.assertEqual(verify([claim], self.sources)[0]["status"], "verified")

    def test_capture_ids_are_not_independent_origins(self):
        claim = {"fact": "十人获救", "evidence": [
            {"source_id": sid, "origin": sid, "quote": "共有十人获救", "stance": "supports"}
            for sid in ["S1", "S2"]]}
        self.assertEqual(verify([claim], self.sources)[0]["status"], "unverified")

    def test_single_page_with_two_origins(self):
        sources = [{"id": "S1", "publisher": "example.org", "text": "A report says ten people were rescued."}]
        claim = {"fact": "Ten people were rescued", "evidence": [
            {"source_id": "S1", "quote": "ten people were rescued", "stance": "supports", "origin": "agency-a"},
            {"source_id": "S1", "quote": "ten people were rescued", "stance": "supports", "origin": "agency-b"},
        ]}
        self.assertEqual(verify([claim], sources)[0]["status"], "unverified")

    def test_duplicate_url_cannot_count_as_two_sources(self):
        sources = [{"id": "S1", "publisher": "example.org", "url": "https://example.org/report",
                    "text": "Ten people were rescued."},
                   {"id": "S2", "publisher": "example.org", "url": "https://example.org/report",
                    "text": "Ten people were rescued."}]
        claim = {"fact": "Ten people were rescued", "evidence": [
            {"source_id": "S1", "quote": "Ten people were rescued.", "stance": "supports", "origin": "a"},
            {"source_id": "S2", "quote": "Ten people were rescued.", "stance": "supports", "origin": "b"},
        ]}
        self.assertEqual(verify([claim], sources)[0]["status"], "unverified")

    def test_rejects_fabricated_quote_and_conflict(self):
        claim = {"fact": "十人获救", "evidence": [
            {"source_id": "S1", "quote": "实际上有二十人获救", "stance": "supports", "origin": "official"},
            {"source_id": "S2", "quote": "共有十人获救", "stance": "supports", "origin": "reporter"}]}
        self.assertEqual(verify([claim], self.sources)[0]["status"], "unverified")
        claim["evidence"][0]["quote"] = "共有十人获救"
        claim["evidence"].append({"source_id": "S3", "quote": "共有九人获救", "stance": "contradicts", "origin": "other"})
        self.assertEqual(verify([claim], self.sources)[0]["status"], "conflict")

    @patch("news_agent.app.model_json", return_value={"decisions": [{"index": 0, "supported": False}]})
    def test_unsupported_script_sentence_removed(self, _model):
        sentence = {"text": "新增的事实。", "fact_id": "F1"}
        self.assertEqual(check_script([sentence], [{"id": "F1", "fact": "原事实"}]), [])

    def test_editor_reorders_checked_sentences_without_rewriting_evidence_links(self):
        lines = [{"text": text, "fact_id": f"F{i}"} for i, text in enumerate(["甲获胜。", "首局打平。", "甲夺冠。"])]
        facts = [{"id": s["fact_id"], "fact": s["text"]} for s in lines]
        with patch("news_agent.app.model_json", side_effect=[
            {"decisions": [{"index": i, "supported": True} for i in range(3)]},
            {"order": ["S3", "S2", "S2"]},
        ]):
            self.assertEqual(check_script(lines, facts), [lines[2], lines[1]])


if __name__ == "__main__":
    unittest.main()

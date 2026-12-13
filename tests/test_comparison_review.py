import unittest

from news_agent.comparison import _review_sheet


class ComparisonReviewTests(unittest.TestCase):
    def test_blind_review_includes_shared_source_quotes(self):
        sentence = {"text": "甲队夺冠。", "fact_id": "F1", "fact_ids": ["F1"]}
        summary = {"chars": 6, "sentence_count": 1, "claim_ids": ["F1"],
                   "sentences": [sentence]}
        review = _review_sheet({
            "topic": "决赛", "revision_id": "R1", "target_chars": 100,
            "blind_assignment": {"A": "editorial", "B": "baseline"},
            "baseline": summary, "editorial": summary,
            "facts": [{"id": "F1", "fact": "甲队夺冠。", "evidence": [
                {"stance": "supports", "publisher": "甲媒体", "quote": "甲队获得冠军。",
                 "url": "https://a.example/news"},
                {"stance": "disputes", "publisher": "乙媒体", "quote": "乙队获得冠军。",
                 "url": "https://b.example/news"}]}],
        })
        self.assertIn("甲队获得冠军。 [原文](https://a.example/news)", review)
        self.assertNotIn("乙队获得冠军。", review)
        self.assertNotIn("editorial", review)
        self.assertNotIn("baseline", review)


if __name__ == "__main__":
    unittest.main()

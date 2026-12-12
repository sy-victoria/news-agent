import json
import tempfile
import unittest
from pathlib import Path

from news_agent.evaluation import evaluate_set


class EvaluationTests(unittest.TestCase):
    def test_blinded_scores_map_back_to_methods_and_time(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "cases.json"
            manifest.write_text(json.dumps([{"id": "case_one", "runs_dir": "unused",
                                             "revision_id": "revision", "category": "sports"}]))
            case_dir = root / "results" / "case_one"
            case_dir.mkdir(parents=True)
            (case_dir / "comparison.json").write_text(json.dumps({
                "revision_id": "revision", "evidence_sha256": "digest",
                "baseline": {"chars": 100}, "editorial": {"chars": 90},
                "blind_assignment": {"A": "editorial", "B": "baseline"}}))
            (case_dir / "scorecard.json").write_text(json.dumps({
                "preferred": "A", "edit_minutes": {"A": 7, "B": 10}}))
            result = evaluate_set(manifest, root / "results")
            self.assertEqual(result["editorial_preferred"], 1)
            self.assertEqual(result["baseline_preferred"], 0)
            self.assertAlmostEqual(result["edit_time_reduction"], .3)
            self.assertEqual(result["cases"][0]["category"], "sports")


if __name__ == "__main__":
    unittest.main()

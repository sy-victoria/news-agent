import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.evaluation import evaluate_set


class EvaluationTests(unittest.TestCase):
    @staticmethod
    def write_scorecard(case_dir: Path, preferred: str, minutes: dict) -> None:
        digest = hashlib.sha256((case_dir / "comparison.json").read_bytes()).hexdigest()
        review_path = case_dir / "review.md"
        if not review_path.exists():
            review_path.write_text("Blind review sheet", encoding="utf-8")
        (case_dir / "scorecard.json").write_text(json.dumps({
            "comparison_sha256": digest, "preferred": preferred,
            "review_sha256": hashlib.sha256(review_path.read_bytes()).hexdigest(),
            "edit_minutes": minutes}), encoding="utf-8")

    def test_holdout_gate_ignores_development_preference_and_requires_complete_timing(self):
        """Synthetic comparisons isolate score aggregation; corpus integrity has separate tests."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "cases.json"
            output = root / "results"
            cases = [{"id": f"case_{index:02d}", "runs_dir": "unused", "revision_id": f"r{index}",
                      "split": "development" if index < 18 else "holdout",
                      "category": "sports", "duration": 90}
                     for index in range(30)]
            manifest.write_text(json.dumps(cases), encoding="utf-8")
            for index, case in enumerate(cases):
                case_dir = output / case["id"]
                case_dir.mkdir(parents=True)
                (case_dir / "comparison.json").write_text(json.dumps({
                    "revision_id": case["revision_id"], "evidence_sha256": "digest",
                    "duration_seconds": 90, "target_chars": 342,
                    "baseline": {"chars": 340}, "editorial": {"chars": 330},
                    "blind_assignment": {"A": "editorial", "B": "baseline"}}), encoding="utf-8")
                self.write_scorecard(case_dir, "A" if index < 18 else "B", {"A": 7, "B": 10})
            with patch("news_agent.evaluation.validate_corpus"):
                result = evaluate_set(manifest, output)
                self.assertEqual(result["editorial_preferred"], 18)
                self.assertEqual(result["holdout"]["editorial_preferred"], 0)
                self.assertFalse(result["holdout"]["writing_target_met"])
                for index in range(18, 27):
                    case_dir = output / cases[index]["id"]
                    self.write_scorecard(case_dir, "A", {"A": 7, "B": 10})
                result = evaluate_set(manifest, output)
                self.assertEqual(result["holdout"]["editorial_preferred"], 9)
                self.assertTrue(result["holdout"]["writing_target_met"])
                review_path = output / cases[-1]["id"] / "review.md"
                review_path.write_text("Changed after scoring", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Scorecard review sheet changed"):
                    evaluate_set(manifest, output)
                review_path.write_text("Blind review sheet", encoding="utf-8")
                last = output / cases[-1]["id"] / "scorecard.json"
                self.write_scorecard(last.parent, "B", {"A": None, "B": 10})
                result = evaluate_set(manifest, output)
                self.assertEqual(result["holdout"]["paired_timing"], 11)
                self.assertFalse(result["holdout"]["writing_target_met"])
                last.unlink()
                result = evaluate_set(manifest, output)
                self.assertEqual(result["holdout"]["rated"], 11)
                self.assertFalse(result["holdout"]["writing_target_met"])
                self.write_scorecard(last.parent, "B", {"A": 7, "B": 10})
                comparison_path = output / cases[-1]["id"] / "comparison.json"
                comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
                comparison["editorial"]["chars"] = 100
                comparison_path.write_text(json.dumps(comparison), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Scorecard comparison changed"):
                    evaluate_set(manifest, output)
                self.write_scorecard(last.parent, "B", {"A": 7, "B": 10})
                result = evaluate_set(manifest, output)
                self.assertEqual(result["holdout"]["rated"], 11)
                self.assertFalse(result["holdout"]["writing_target_met"])
                comparison["editorial"]["chars"] = 330
                comparison["blind_assignment"] = {"A": "editorial", "B": "editorial"}
                comparison_path.write_text(json.dumps(comparison), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Invalid blind assignment"):
                    evaluate_set(manifest, output)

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
                "duration_seconds": 90, "target_chars": 342,
                "baseline": {"chars": 340}, "editorial": {"chars": 330},
                "blind_assignment": {"A": "editorial", "B": "baseline"}}))
            self.write_scorecard(case_dir, "A", {"A": 7, "B": 10})
            result = evaluate_set(manifest, root / "results")
            self.assertEqual(result["editorial_preferred"], 1)
            self.assertEqual(result["baseline_preferred"], 0)
            self.assertAlmostEqual(result["edit_time_reduction"], .3)
            self.assertEqual(result["cases"][0]["category"], "sports")
            self.assertTrue(result["cases"][0]["duration_comparable"])

    def test_duration_mismatch_does_not_count_toward_blind_target(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "cases.json"
            manifest.write_text(json.dumps([{"id": "case_one", "runs_dir": "unused",
                                             "revision_id": "revision", "duration": 90}]))
            case_dir = root / "results" / "case_one"
            case_dir.mkdir(parents=True)
            (case_dir / "comparison.json").write_text(json.dumps({
                "revision_id": "revision", "evidence_sha256": "digest",
                "duration_seconds": 90, "target_chars": 342,
                "baseline": {"chars": 343}, "editorial": {"chars": 230},
                "blind_assignment": {"A": "editorial", "B": "baseline"}}))
            self.write_scorecard(case_dir, "A", {"A": 7, "B": 10})
            result = evaluate_set(manifest, root / "results")
            self.assertFalse(result["cases"][0]["duration_comparable"])
            self.assertEqual(result["rated"], 0)
            self.assertEqual(result["editorial_preferred"], 0)
            self.assertIsNone(result["edit_time_reduction"])


if __name__ == "__main__":
    unittest.main()

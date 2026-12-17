import json
import tempfile
import unittest
from pathlib import Path

from news_agent.benchmark_jobs import job_report, source_candidates, submit_development
from news_agent.jobs import JobStore


class BenchmarkJobTests(unittest.TestCase):
    def test_submission_is_idempotent_and_rejects_holdout_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest = root / "development.json"
            case = {"id": "safety_one", "event_key": "event_one", "proposed_split": "development",
                    "topic": "A documented earthquake", "source_urls": ["https://a.example/news", "https://b.example/news"]}
            manifest.write_text(json.dumps([case]), encoding="utf-8")
            runs = root / "runs"
            first = submit_development(manifest, runs, "revision1")
            again = submit_development(manifest, runs, "revision1")
            self.assertEqual(first[0]["job_id"], again[0]["job_id"])
            report = job_report(runs, "revision1")
            self.assertEqual(report[0]["job_status"], "queued")
            self.assertIsNone(report[0]["research_result"])
            self.assertFalse(report[0]["freeze_ready"])
            queue = JobStore(runs)
            try:
                claimed = queue.claim()
                self.assertEqual(claimed["id"], first[0]["job_id"])
                attempt = runs / "attempts" / "jobs" / claimed["id"] / "1"
                attempt.mkdir(parents=True)
                artifact = attempt / "research.json"
                artifact.write_text(json.dumps({"revision_id": "wrong"}), encoding="utf-8")
                result = {"revision_id": "saved", "status": "awaiting_review"}
                queue.finish(claimed["id"], result)
                self.assertIsNone(job_report(runs, "revision1")[0]["research_result"])
                artifact.write_text(json.dumps(result), encoding="utf-8")
                self.assertEqual(job_report(runs, "revision1")[0]["research_result"], str(artifact))
            finally:
                queue.close()
            case["proposed_split"] = "holdout"
            manifest.write_text(json.dumps([case]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Only development"):
                source_candidates(manifest)
            with self.assertRaisesRegex(ValueError, "Only development"):
                submit_development(manifest, runs, "revision2")


if __name__ == "__main__":
    unittest.main()

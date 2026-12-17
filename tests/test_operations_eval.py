import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.operations_eval import evaluate_unattended, script_fingerprint


class OperationsEvaluationTests(unittest.TestCase):
    def test_requires_27_real_research_drafts_with_unchanged_script(self):
        claims = [{"id": f"C{i}", "status": "verified", "statement": f"2024年事实{i}"}
                  for i in range(3)]
        revision = {"revision": {"episode_id": "E1"}, "claims": claims,
                    "sentences": [{"text": f"2024年事实{i}。" * 10, "claims": [claims[i]]}
                                  for i in range(3)]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cases = []
            for index in range(30):
                case_id = f"case_{index:02d}"
                record = root / case_id / "research.json"
                cases.append({"id": case_id, "revision_id": "R1", "runs_dir": "unused",
                              "duration": 60, "research_result": f"{case_id}/research.json"})
                if index < 29:
                    record.parent.mkdir()
                    record.write_text(json.dumps({"run_mode": "autonomous_research" if index < 28 else "replay",
                                                  "revision_id": "R1", "topic": "2024年统计报告",
                                                  "status": "awaiting_review", "target_chars": 228,
                                                  "script_sha256": script_fingerprint(revision)}), encoding="utf-8")
            manifest = root / "cases.json"
            manifest.write_text(json.dumps(cases), encoding="utf-8")
            report = root / "operations.json"
            with patch("news_agent.operations_eval.validate_corpus"), patch(
                    "news_agent.operations_eval.EpisodeStore") as store_type:
                store = store_type.return_value
                store.manifest.return_value = revision
                store.connection.execute.return_value.fetchone.return_value = {"topic": "2024年统计报告"}
                result = evaluate_unattended(manifest, report)
                self.assertEqual(result["successful"], 28)
                self.assertTrue(result["target_met"])
                self.assertEqual(result["cases"][28]["reason"], "not_autonomous_research")
                self.assertEqual(result["cases"][29]["reason"], "missing_research_result")
                first = root / "case_00" / "research.json"
                record = json.loads(first.read_text(encoding="utf-8"))
                record["script_sha256"] = "0" * 64
                first.write_text(json.dumps(record), encoding="utf-8")
                result = evaluate_unattended(manifest, report)
                self.assertEqual(result["successful"], 27)
                self.assertEqual(result["cases"][0]["reason"], "script_changed")
                record["status"] = "short_script_needs_research"
                (root / "case_01" / "research.json").write_text(json.dumps(record), encoding="utf-8")
                result = evaluate_unattended(manifest, report)
                self.assertEqual(result["successful"], 26)
                self.assertFalse(result["target_met"])


if __name__ == "__main__":
    unittest.main()

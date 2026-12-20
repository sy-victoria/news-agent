import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.replay import stage_captures
from news_agent.replay_matrix import lock_manifest, run_matrix


class ReplayMatrixTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.dirs = []
        for number in range(2):
            folder = self.root / f"source{number}"
            folder.mkdir()
            stem = f"capture{number}"
            (folder / f"{stem}.json").write_text(json.dumps({
                "url": f"https://source{number}.example/article"}), encoding="utf-8")
            (folder / f"{stem}.html").write_text("<article>Saved text</article>", encoding="utf-8")
            (folder / f"{stem}.png").write_bytes(b"saved screenshot")
            self.dirs.append(folder)
        self.manifest = self.root / "manifest.json"
        self.manifest.write_text(json.dumps({"cases": [{
            "id": "case_one", "topic": "测试新闻", "capture_dirs": ["source0", "source1"],
            "duration": 60}]}), encoding="utf-8")
        self.lock = self.root / "lock.json"

    def test_lock_rejects_changed_screenshot_before_model_call(self):
        lock_manifest(self.manifest, self.lock)
        (self.dirs[0] / "capture0.png").write_bytes(b"changed screenshot")
        output = self.root / "output"
        with patch("news_agent.replay_matrix.replay_captures") as replay:
            with self.assertRaisesRegex(ValueError, "artifacts changed"):
                run_matrix(self.lock, output)
            replay.assert_not_called()
        self.assertFalse(output.exists())

    def test_success_and_model_failure_are_kept_per_case(self):
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        data["cases"].append({"id": "case_two", "topic": "另一新闻",
                              "capture_dirs": ["source0", "source1"], "duration": 60})
        self.manifest.write_text(json.dumps(data), encoding="utf-8")
        lock_manifest(self.manifest, self.lock)

        def fake_replay(topic, directories, runs_dir, style, duration):
            if topic == "另一新闻":
                raise RuntimeError("model timeout")
            attempt = runs_dir / "attempts" / "replay" / "test"
            stage_captures(directories, attempt / "evidence")
            return {"topic": topic, "status": "short_script_needs_research",
                    "attempt_dir": str(attempt), "episode_id": "episode", "revision_id": "revision",
                    "verified_claims": 3, "script_chars": 90, "target_chars": 228,
                    "research_gaps": {"distinct_verified_count": 3,
                                      "distinct_cited_count": 3, "conflict_count": 0}}

        output = self.root / "output"
        with patch("news_agent.replay_matrix.replay_captures", side_effect=fake_replay):
            result = run_matrix(self.lock, output)
        self.assertEqual(result["counts"], {"error": 1, "short_script_needs_research": 1})
        self.assertEqual(result["cases"][1]["error_type"], "RuntimeError")
        self.assertEqual(result["classification"], "controlled_replay_not_unattended_acceptance")
        self.assertTrue((output / "summary.json").is_file())
        with self.assertRaises(FileExistsError):
            run_matrix(self.lock, output)

    def test_duplicate_case_id_is_rejected(self):
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        data["cases"].append(data["cases"][0])
        self.manifest.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate case ID"):
            lock_manifest(self.manifest, self.lock)
        self.assertFalse(self.lock.exists())


if __name__ == "__main__":
    unittest.main()

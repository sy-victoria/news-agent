import json
import tempfile
import unittest
from pathlib import Path

from news_agent.replay import stage_captures


class ReplayTests(unittest.TestCase):
    def test_preserves_saved_sources_and_rejects_duplicate_urls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            captures = []
            for number in range(2):
                directory = root / f"source{number}"
                directory.mkdir()
                (directory / "capture.json").write_text(json.dumps({
                    "url": f"https://source{number}.example/story"}), encoding="utf-8")
                (directory / "capture.html").write_text("<article>Saved text</article>", encoding="utf-8")
                (directory / "capture.png").write_bytes(b"screenshot")
                captures.append(directory)
            with self.assertRaisesRegex(ValueError, "Duplicate source URL"):
                stage_captures([captures[0], captures[0]], root / "duplicate" / "evidence")
            self.assertFalse((root / "duplicate").exists())
            # Distinct captures with the same local basename must be rejected,
            # otherwise one source silently overwrites the other.
            with self.assertRaisesRegex(ValueError, "Duplicate capture filename"):
                stage_captures(captures, root / "collision" / "evidence")
            for suffix in (".json", ".html", ".png"):
                (captures[1] / f"capture{suffix}").rename(captures[1] / f"capture2{suffix}")
            staged = root / "good" / "evidence"
            inputs = stage_captures(captures, staged)
            self.assertEqual(len(inputs), 2)
            self.assertTrue((staged / "capture2.png").is_file())
            self.assertEqual(len(json.loads((staged.parent / "replay_inputs.json").read_text())), 2)


if __name__ == "__main__":
    unittest.main()

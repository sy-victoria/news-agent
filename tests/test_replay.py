import json
import hashlib
import tempfile
import unittest
from pathlib import Path

from news_agent.replay import stage_captures


class ReplayTests(unittest.TestCase):
    def test_structured_response_is_preserved_and_tampering_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = b'{"event":"quake"}'
            first = root / "first"
            second = root / "second"
            for directory, stem, method in ((first, "quake", "usgs_geojson"),
                                            (second, "report", "http")):
                directory.mkdir()
                snapshot = {"url": f"https://{stem}.example/article", "method": method}
                if method == "usgs_geojson":
                    snapshot["raw_response_sha256"] = hashlib.sha256(raw).hexdigest()
                    (directory / f"{stem}.json.raw").write_bytes(raw)
                (directory / f"{stem}.json").write_text(json.dumps(snapshot), encoding="utf-8")
                (directory / f"{stem}.html").write_text("<article>Evidence</article>", encoding="utf-8")
                (directory / f"{stem}.png").write_bytes(b"screenshot")
            target = root / "staged" / "evidence"
            inputs = stage_captures([first, second], target)
            self.assertEqual((target / "quake.json.raw").read_bytes(), raw)
            self.assertEqual(inputs[0]["extra_sha256"]["quake.json.raw"], hashlib.sha256(raw).hexdigest())
            (first / "quake.json.raw").write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "Original structured response"):
                stage_captures([first, second], root / "tampered" / "evidence")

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

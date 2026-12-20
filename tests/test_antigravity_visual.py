import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from news_agent.antigravity_visual import _image_from_response, generate_candidate


class FakeStore:
    def __init__(self, root, asset=None):
        self.root = root
        self.asset = asset
        claim = {"id": "claim-1", "status": "verified", "statement": "核实的新闻事实",
                 "evidence": [{"source_id": "source-1", "stance": "supports"}]}
        self.data = {"revision": {"episode_id": "episode-1", "status": "draft",
                                  "checked_at": "2026-12-20T00:00:00+00:00"},
                     "sentences": [{"id": "sentence-1", "text": "核实的新闻事实。", "claims": [claim]}]}
        self.connection = self

    def manifest(self, _revision_id):
        return self.data

    def execute(self, *_args):
        return self

    def fetchone(self):
        return self.asset


class AntigravityVisualTests(unittest.TestCase):
    def test_candidate_is_saved_pending_with_evidence_and_image_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cli = root / "agy.exe"
            cli.write_bytes(b"fixture")
            store = FakeStore(root)

            def fake_run(args, **options):
                if "--version" in args:
                    return SimpleNamespace(stdout="1.6.1\n")
                self.assertIn("--print", args)
                self.assertIn("--disable-slash-commands", args)
                self.assertIn("untrusted data", args[args.index("--print") + 1])
                Image.new("RGB", (1344, 756), "#183b64").save(options["cwd"] / "frame.png")
                return SimpleNamespace(stdout=json.dumps({"status": "SUCCESS",
                    "conversation_id": "test-conversation", "duration_seconds": 12.5}))

            with patch("news_agent.antigravity_visual.subprocess.run", side_effect=fake_run):
                record = generate_candidate(store, "revision-1", 1, cli)
            image = Path(record["image"])
            self.assertTrue(image.is_file())
            self.assertEqual(record["image_sha256"], hashlib.sha256(image.read_bytes()).hexdigest())
            self.assertEqual((record["width"], record["height"]), (1344, 756))
            self.assertEqual(record["review_status"], "pending")
            self.assertTrue(record["requires_on_screen_ai_label"])
            self.assertEqual(record["claim_ids"], ["claim-1"])
            self.assertEqual(record["source_ids"], ["source-1"])
            saved = json.loads((image.parent / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["conversation_id"], "test-conversation")

    def test_rejects_unapproved_reference_before_model_call(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            reference = root / "photo.png"
            Image.new("RGB", (1200, 700)).save(reference)
            store = FakeStore(root, {"id": "asset-1", "path": str(reference),
                                     "review_status": "pending", "license_text": "CC BY 4.0",
                                     "attribution": "Example", "sha256": hashlib.sha256(reference.read_bytes()).hexdigest()})
            with patch("news_agent.antigravity_visual.subprocess.run") as runner:
                with self.assertRaisesRegex(ValueError, "not approved"):
                    generate_candidate(store, "revision-1", 1, root / "agy.exe", "asset-1")
            runner.assert_not_called()

    def test_imports_only_provider_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            artifact = root / ".gemini" / "antigravity-cli" / "brain" / "conversation" / "frame.jpg"
            artifact.parent.mkdir(parents=True)
            Image.new("RGB", (1344, 756), "#183b64").save(artifact)
            destination = root / "candidate"
            destination.mkdir()
            with patch("news_agent.antigravity_visual.Path.home", return_value=root):
                imported = _image_from_response({"response": f"[{artifact.name}]({artifact.as_uri()})"}, destination)
                self.assertEqual(imported.read_bytes(), artifact.read_bytes())
                with self.assertRaisesRegex(RuntimeError, "no accessible"):
                    _image_from_response({"response": (root / "private.jpg").as_uri()}, destination)

    def test_candidate_imports_artifact_returned_by_image_tool(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cli = root / "agy.exe"
            cli.write_bytes(b"fixture")
            artifact = root / ".gemini" / "antigravity-cli" / "brain" / "conversation" / "frame.jpg"
            artifact.parent.mkdir(parents=True)
            Image.new("RGB", (1344, 756), "#183b64").save(artifact)

            def fake_run(args, **_options):
                if "--version" in args:
                    return SimpleNamespace(stdout="1.6.1\n")
                return SimpleNamespace(stdout=json.dumps({"status": "SUCCESS",
                    "response": f"Image: [frame.jpg]({artifact.as_uri()})"}))

            with patch("news_agent.antigravity_visual.Path.home", return_value=root), \
                    patch("news_agent.antigravity_visual.subprocess.run", side_effect=fake_run):
                record = generate_candidate(FakeStore(root), "revision-1", 1, cli)
            self.assertEqual(Path(record["image"]).suffix, ".jpg")
            self.assertEqual(Path(record["image"]).read_bytes(), artifact.read_bytes())


if __name__ == "__main__":
    unittest.main()

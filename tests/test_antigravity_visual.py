import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from news_agent.antigravity_visual import _image_from_response, generate_candidate, review_candidate, load_candidate
from news_agent.episode import EpisodeStore
from news_agent.delivery import export_revision
from news_agent.production import render_revision
from tests.test_episode import screenshot_png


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

    def test_reference_rights_revocation_blocks_approved_candidate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cli = root / "agy.exe"
            cli.write_bytes(b"fixture")
            reference = root / "licensed.jpg"
            Image.new("RGB", (1200, 700), "#183b64").save(reference)
            asset = {"id": "asset-1", "path": str(reference), "review_status": "approved",
                     "origin_url": "https://example.org/photo", "license_text": "CC BY 4.0",
                     "attribution": "Example", "sha256": hashlib.sha256(reference.read_bytes()).hexdigest()}
            store = FakeStore(root, asset)

            def fake_run(args, **options):
                if "--version" in args:
                    return SimpleNamespace(stdout="1.6.1\n")
                Image.new("RGB", (1344, 756), "#183b64").save(options["cwd"] / "frame.png")
                return SimpleNamespace(stdout=json.dumps({"status": "SUCCESS"}))

            with patch("news_agent.antigravity_visual.subprocess.run", side_effect=fake_run):
                candidate = generate_candidate(store, "revision-1", 1, cli, "asset-1")
            review_candidate(store, "revision-1", candidate["candidate_id"], "approve", "editor")
            asset["review_status"] = "rejected"
            with self.assertRaisesRegex(ValueError, "reference license"):
                load_candidate(store, "revision-1", store.data["sentences"][0], candidate["candidate_id"])

    def test_only_reviewed_unchanged_candidate_enters_evidence_linked_shot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = EpisodeStore(root / "runs")
            try:
                episode, revision = store.new_episode("安置点进展")
                evidence = []
                for index in range(2):
                    source = store.add_source(episode, {
                        "url": f"https://report{index}.example/story", "publisher": f"report{index}",
                        "paragraphs": [{"id": "P1", "text": "安置点已经开放。"}]},
                        root / f"report{index}.html", "digest")
                    evidence.append({"source_id": source, "passage_id": "P1",
                                     "quote": "安置点已经开放", "stance": "supports",
                                     "origin": f"report{index}"})
                claim = store.add_claim(revision, "安置点已经开放", evidence, "两个独立来源")
                sentence_id = store.add_sentence(revision, 1, "安置点已经开放。", [claim])
                store.mark_checked(revision)
                cli = root / "agy.exe"
                cli.write_bytes(b"fixture")

                def fake_cli(args, **options):
                    if "--version" in args:
                        return SimpleNamespace(stdout="1.6.1\n")
                    Image.new("RGB", (1344, 756), "#183b64").save(options["cwd"] / "frame.png")
                    return SimpleNamespace(stdout=json.dumps({"status": "SUCCESS"}))

                with patch("news_agent.antigravity_visual.subprocess.run", side_effect=fake_cli):
                    candidate = generate_candidate(store, revision, 1, cli)
                candidate_id = candidate["candidate_id"]
                with patch("news_agent.production.render") as renderer:
                    with self.assertRaisesRegex(ValueError, "not been reviewed"):
                        render_revision(store, revision, "安置点进展", visual_map={1: candidate_id})
                    renderer.assert_not_called()
                review_candidate(store, revision, candidate_id, "approve", "editor")

                def fake_render(destination, _topic, _checked, sentences, _sources, _seconds, _voice):
                    self.assertEqual(sentences[0]["visual_candidate_id"], candidate_id)
                    self.assertEqual(sentences[0]["asset_attribution"], "AI 生成画面 · 示意")
                    work = destination / "render_work"
                    work.mkdir(exist_ok=True)
                    (work / "card_001.png").write_bytes(b"labelled-composite")
                    (destination / "storyboard.json").write_text(json.dumps([{
                        **sentences[0], "image": "card_001.png", "visual": "ai_illustration",
                        "start": 0, "end": 4}], ensure_ascii=False), encoding="utf-8")

                with patch("news_agent.production.render", side_effect=fake_render):
                    render_revision(store, revision, "安置点进展", visual_map={1: candidate_id})
                shot = store.manifest(revision)["sentences"][0]["shots"][0]
                self.assertEqual(shot["sentence_id"], sentence_id)
                self.assertEqual(shot["generated_visual"]["kind"], "ai_illustration")
                self.assertEqual(shot["generated_visual"]["chart"]["candidate_id"], candidate_id)
                self.assertEqual(shot["generated_visual"]["chart"]["source_ids"], candidate["source_ids"])
                review_candidate(store, revision, candidate_id, "reject", "editor")
                with self.assertRaisesRegex(ValueError, "approval is missing or stale"):
                    load_candidate(store, revision, store.manifest(revision)["sentences"][0], candidate_id)
                review_candidate(store, revision, candidate_id, "approve", "editor")
                original_image = Path(candidate["image"]).read_bytes()
                Path(candidate["image"]).write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "changed after generation"):
                    load_candidate(store, revision, store.manifest(revision)["sentences"][0], candidate_id)
                with patch("news_agent.production.render") as renderer:
                    with self.assertRaisesRegex(ValueError, "changed after generation"):
                        render_revision(store, revision, "安置点进展", visual_map={1: candidate_id})
                    renderer.assert_not_called()
                Path(candidate["image"]).write_bytes(original_image)
                store.mark_checked(revision)
                with self.assertRaisesRegex(ValueError, "no longer matches"):
                    load_candidate(store, revision, store.manifest(revision)["sentences"][0], candidate_id)
            finally:
                store.close()

    @patch("news_agent.video.validate_video_audio", return_value={"codec": "aac"})
    def test_approved_ai_shot_exports_original_prompt_and_review(self, _audio_probe):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = EpisodeStore(root / "runs")
            try:
                episode, revision = store.new_episode("安置点进展")
                evidence, source_ids = [], []
                for index in range(2):
                    html = root / f"report{index}.html"
                    html.write_bytes(f"source-{index}".encode())
                    html.with_suffix(".png").write_bytes(screenshot_png())
                    source = store.add_source(episode, {
                        "url": f"https://report{index}.example/story", "publisher": f"report{index}",
                        "paragraphs": [{"id": "P1", "text": "安置点已经开放。"}]},
                        html, hashlib.sha256(html.read_bytes()).hexdigest())
                    source_ids.append(source)
                    evidence.append({"source_id": source, "passage_id": "P1",
                                     "quote": "安置点已经开放", "stance": "supports",
                                     "origin": f"report{index}"})
                claim = store.add_claim(revision, "安置点已经开放", evidence, "两个独立来源")
                sentence_id = store.add_sentence(revision, 1, "安置点已经开放。", [claim])
                store.mark_checked(revision)
                cli = root / "agy.exe"
                cli.write_bytes(b"fixture")

                def fake_cli(args, **options):
                    if "--version" in args:
                        return SimpleNamespace(stdout="1.6.1\n")
                    Image.new("RGB", (1344, 756), "#183b64").save(options["cwd"] / "frame.png")
                    return SimpleNamespace(stdout=json.dumps({"status": "SUCCESS"}))

                with patch("news_agent.antigravity_visual.subprocess.run", side_effect=fake_cli):
                    candidate = generate_candidate(store, revision, 1, cli)
                cid = candidate["candidate_id"]
                review_candidate(store, revision, cid, "approve", "editor")

                def fake_render(destination, _topic, _checked, sentences, _sources, _seconds, _voice):
                    work = destination / "render_work"
                    work.mkdir(exist_ok=True)
                    (work / "card_001.png").write_bytes(b"labelled-composite")
                    (work / "voice_001.mp3").write_bytes(b"model-audio")
                    (destination / "news.mp4").write_bytes(b"video")
                    (destination / "subtitles.srt").write_text(
                        "1\n00:00:00,000 --> 00:00:04,000\n安置点已经开放。\n", encoding="utf-8")
                    (destination / "narration.json").write_text(json.dumps({
                        "provider": "edge-neural", "voice": "zh-CN-XiaoxiaoNeural", "rate": "-10%",
                        "segments": [{"index": 1,
                            "text_sha256": hashlib.sha256(sentences[0]["text"].encode()).hexdigest(),
                            "generated_audio": "render_work/voice_001.mp3",
                            "generated_sha256": hashlib.sha256(b"model-audio").hexdigest(),
                            "rendered_audio": "render_work/voice_001.mp3",
                            "rendered_sha256": hashlib.sha256(b"model-audio").hexdigest(),
                            "start": 0, "end": 4}]}), encoding="utf-8")
                    (destination / "storyboard.json").write_text(json.dumps([{
                        **sentences[0], "image": "card_001.png", "visual": "ai_illustration",
                        "start": 0, "end": 4}], ensure_ascii=False), encoding="utf-8")

                with patch("news_agent.production.render", side_effect=fake_render):
                    render_revision(store, revision, "安置点进展", visual_map={1: cid})
                store.review_sentence(sentence_id, True, "editor")
                shot = store.manifest(revision)["sentences"][0]["shots"][0]
                store.review_shot(shot["id"], True, "editor")
                for source in source_ids:
                    store.review_capture(source, True, "checked screenshot")
                    store.review_evidence_origin(claim, source, "P1", True)
                store.approve_revision(revision, "editor")
                delivered = export_revision(store, revision, root / "delivered")
                for name in ("request.json", "result.json", "review.json", "frame.png"):
                    self.assertTrue((delivered / "visual_candidates" / cid / name).is_file())
                self.assertEqual(json.loads((delivered / "manifest.json").read_text(encoding="utf-8"))
                                 ["sentences"][0]["shots"][0]["generated_visual"]["kind"], "ai_illustration")
                review_candidate(store, revision, cid, "reject", "editor")
                self.assertEqual(store.manifest(revision)["revision"]["status"], "needs_review")
                with self.assertRaisesRegex(ValueError, "Only an approved"):
                    export_revision(store, revision, root / "after-rejection")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

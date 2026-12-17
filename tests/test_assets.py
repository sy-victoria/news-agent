import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from news_agent.episode import EpisodeStore, file_sha256
from news_agent.imagery import download_image
from news_agent.production import render_auto_imagery, render_revision


class AssetTests(unittest.TestCase):
    def test_image_download_blocks_private_redirect_and_oversized_response(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            redirect = MagicMock(is_redirect=True, headers={"Location": "http://127.0.0.1/private.jpg"})
            redirect.__enter__.return_value = redirect
            with patch("news_agent.imagery.require_public_url",
                       side_effect=[None, ValueError("private address")]) as guard:
                with patch("news_agent.imagery.requests.get", return_value=redirect) as get:
                    self.assertIsNone(download_image("https://images.example/photo.jpg", out))
                    self.assertEqual(guard.call_count, 2)
                    self.assertEqual(get.call_count, 1)
            response = MagicMock(is_redirect=False, headers={"Content-Type": "image/jpeg"})
            response.__enter__.return_value = response
            response.iter_content.return_value = [b"x" * (25 * 1024 * 1024 + 1)]
            with patch("news_agent.imagery.require_public_url"):
                with patch("news_agent.imagery.requests.get", return_value=response):
                    self.assertIsNone(download_image("https://images.example/huge.jpg", out))
            self.assertFalse(list(out.glob("*.jpg")))

    def test_auto_imagery_renders_only_approved_licensed_assets(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            photo = root / "champion.jpg"
            photo.write_bytes(b"review candidate")
            store = EpisodeStore(root / "runs")
            try:
                episode, revision = store.new_episode("champion")
                manifest = {"revision": {"id": revision, "episode_id": episode,
                                         "status": "draft", "checked_at": "2026-12-17"},
                            "sentences": [{"text": "冠军夺冠。", "claims": [{"evidence": [
                                {"stance": "supports", "source_id": "S1"}]}]}]}
                candidate = {"path": photo, "url": "https://news.example/champion.jpg",
                             "source_id": "S1", "publisher": "News"}
                unrelated = {"path": photo, "url": "https://other.example/champion.jpg",
                             "source_id": "S2", "publisher": "Other"}
                with patch.object(store, "manifest", return_value=manifest):
                    with patch("news_agent.imagery.gather_images", return_value=[candidate, unrelated]):
                        with patch("news_agent.production.render_revision") as render:
                            _, count = render_auto_imagery(store, revision, "champion")
                            self.assertEqual(count, 0)
                            self.assertEqual(render.call_args.args[-1], {})
                            pending = store.connection.execute(
                                "SELECT id, license_text FROM asset WHERE episode_id=?", (episode,)).fetchone()
                            self.assertIsNone(pending["license_text"])
                            with self.assertRaisesRegex(ValueError, "license"):
                                store.review_asset(pending["id"], True)
                            legacy = store.add_asset(
                                episode, photo, "https://news.example/other.jpg",
                                "信源网页正文配图，版权归原发布方所有，采用前须人工核实授权", "News")
                            with self.assertRaisesRegex(ValueError, "license"):
                                store.review_asset(legacy, True)
                            with store.connection:
                                store.connection.execute(
                                    "UPDATE asset SET review_status='approved', sha256=? WHERE id=?",
                                    (file_sha256(photo), legacy))
                            _, count = render_auto_imagery(store, revision, "champion")
                            self.assertEqual(count, 0)
                            wrong_source = store.add_asset(
                                episode, photo, unrelated["url"], "CC BY 4.0", "Other")
                            store.review_asset(wrong_source, True)
                            _, count = render_auto_imagery(store, revision, "champion")
                            self.assertEqual(count, 0)
                            licensed = store.add_asset(episode, photo, candidate["url"],
                                                       "CC BY 4.0", "Photographer")
                            store.review_asset(licensed, True)
                            _, count = render_auto_imagery(store, revision, "champion")
                            self.assertEqual(count, 1)
                            self.assertEqual(render.call_args.args[-1], {1: licensed})
            finally:
                store.close()

    def test_photo_requires_license_and_hash_remains_stable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = EpisodeStore(root)
            try:
                episode, revision = store.new_episode("Test report")
                evidence = []
                for index in range(2):
                    source = store.add_source(episode, {
                        "url": f"https://report{index}.example/story", "publisher": f"report{index}",
                        "paragraphs": [{"id": "P1", "text": "The shelter opened."}]},
                        root / f"report{index}.html", "digest")
                    evidence.append({"source_id": source, "passage_id": "P1",
                                     "quote": "The shelter opened.", "stance": "supports",
                                     "origin": f"report{index}"})
                claim = store.add_claim(revision, "The shelter opened.", evidence, "two reports")
                sentence = store.add_sentence(revision, 1, "The shelter opened.", [claim])
                store.mark_checked(revision)
                photo = root / "licensed.jpg"
                photo.write_bytes(b"first approved image")
                unlicensed = store.add_asset(episode, photo, "https://example.org/photo")
                with self.assertRaisesRegex(ValueError, "license"):
                    store.review_asset(unlicensed, True)
                asset = store.add_asset(episode, photo, "https://example.org/photo", "CC BY 4.0", "Example")
                with self.assertRaisesRegex(ValueError, "not approved"):
                    render_revision(store, revision, "Test report", asset_map={1: asset})
                store.review_asset(asset, True)
                digest = store.connection.execute("SELECT sha256 FROM asset WHERE id=?", (asset,)).fetchone()[0]
                self.assertEqual(len(digest), 64)
                def fake_render(destination, _topic, _checked, sentences, _sources, _seconds, _voice):
                    self.assertEqual(sentences[0]["photo"], str(photo))
                    self.assertEqual(sentences[0]["asset_attribution"], "Example")
                    work = destination / "render_work"
                    work.mkdir(parents=True, exist_ok=True)
                    (work / "card_001.png").write_bytes(b"composite")
                    (destination / "storyboard.json").write_text(json.dumps([{
                        "image": "card_001.png", "start": 0, "end": 1,
                        "source_ids": sentences[0]["source_ids"], "visual": "licensed_photo"}]))
                with patch("news_agent.production.render", side_effect=fake_render):
                    render_revision(store, revision, "Test report", asset_map={1: asset})
                shot = store.manifest(revision)["sentences"][0]["shots"][0]
                self.assertEqual(shot["asset_id"], asset)
                self.assertEqual(shot["generated_visual"]["kind"], "licensed_photo")
                photo.write_bytes(b"changed after approval")
                with self.assertRaisesRegex(ValueError, "changed"):
                    render_revision(store, revision, "Test report", asset_map={1: asset})
                with self.assertRaisesRegex(ValueError, "approved"):
                    store.add_shot(revision, sentence, 1000, 2000, "source", asset_id=asset)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

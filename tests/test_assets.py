import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import patch

from news_agent.episode import EpisodeStore
from news_agent.production import render_revision


class AssetTests(unittest.TestCase):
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

import base64
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from news_agent.episode import EpisodeStore
from news_agent.review import app


class ReviewTests(unittest.TestCase):
    def test_authentication_and_source_screenshot_gate(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = EpisodeStore(root)
            episode_id, revision_id = store.new_episode("Test event")
            body = b"<html><article>Reported fact.</article></html>"
            html_path = root / "article.html"
            html_path.write_bytes(body)
            source_id = store.add_source(episode_id, {
                "url": "https://example.org/article",
                "paragraphs": [{"id": "P1", "text": "Reported fact."}],
            }, html_path, hashlib.sha256(body).hexdigest())
            store.close()

            with patch.dict(os.environ, {"NEWS_AGENT_RUNS_DIR": folder,
                                      "NEWS_AGENT_REVIEW_USER": "editor",
                                      "NEWS_AGENT_REVIEW_PASSWORD": "secret"}):
                client = TestClient(app)
                auth = "Basic " + base64.b64encode(b"editor:secret").decode()
                self.assertEqual(client.get(f"/revisions/{revision_id}").status_code, 401)
                self.assertEqual(client.get(f"/revisions/{revision_id}",
                                            headers={"Authorization": auth}).status_code, 200)
                self.assertEqual(client.get(f"/sources/{source_id}/screenshot",
                                            headers={"Authorization": auth}).status_code, 404)
                self.assertEqual(client.get(f"/revisions/{revision_id}/video",
                                            headers={"Authorization": auth}).status_code, 404)
                (root / "article.png").write_bytes(b"png-bytes")
                screenshot = client.get(f"/sources/{source_id}/screenshot",
                                        headers={"Authorization": auth})
                self.assertEqual(screenshot.status_code, 200)
                self.assertEqual(screenshot.content, b"png-bytes")
                self.assertEqual(screenshot.headers["content-type"], "image/png")


if __name__ == "__main__":
    unittest.main()

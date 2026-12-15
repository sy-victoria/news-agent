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
    def test_web_dashboard_creates_and_displays_research_job(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            _episode_id, revision_id = store.new_episode("已有新闻稿")
            store.close()
            with patch.dict(os.environ, {"NEWS_AGENT_RUNS_DIR": folder,
                                      "NEWS_AGENT_REVIEW_USER": "editor",
                                      "NEWS_AGENT_REVIEW_PASSWORD": "secret"}):
                client = TestClient(app)
                auth = "Basic " + base64.b64encode(b"editor:secret").decode()
                self.assertEqual(client.get("/").status_code, 401)
                dashboard = client.get("/", headers={"Authorization": auth})
                self.assertEqual(dashboard.status_code, 200)
                self.assertIn("创建新闻任务", dashboard.text)
                self.assertIn(f"/revisions/{revision_id}", dashboard.text)
                submitted = client.post("/start", headers={"Authorization": auth}, data={
                    "topic": "测试新闻事件", "urls": "https://example.org/a\nhttps://example.org/b",
                    "duration": "60", "style": "flash"}, follow_redirects=False)
                self.assertEqual(submitted.status_code, 303)
                self.assertIn("/view", submitted.headers["location"])
                detail = client.get(submitted.headers["location"], headers={"Authorization": auth})
                self.assertEqual(detail.status_code, 200)
                self.assertIn("测试新闻事件", detail.text)
                job_id = submitted.headers["location"].split("/")[2]
                job = client.get(f"/jobs/{job_id}", headers={"Authorization": auth}).json()
                self.assertEqual(job["payload"]["urls"], ["https://example.org/a", "https://example.org/b"])
                self.assertEqual(client.post("/start", headers={"Authorization": auth},
                                             data={"urls": "https://example.org/source"},
                                             follow_redirects=False).status_code, 303)
                self.assertEqual(client.post("/start", headers={"Authorization": auth},
                                             data={"topic": "", "urls": ""}).status_code, 422)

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
            other_source_id = store.add_source(episode_id, {
                "url": "https://other.example/article",
                "paragraphs": [{"id": "P1", "text": "Reported fact."}],
            }, html_path, hashlib.sha256(body).hexdigest())
            claim_id = store.add_claim(revision_id, "Reported fact", [
                {"source_id": source_id, "passage_id": "P1", "quote": "Reported fact.",
                 "stance": "supports", "origin": "example.org"},
                {"source_id": other_source_id, "passage_id": "P1", "quote": "Reported fact.",
                 "stance": "supports", "origin": "other.example"},
            ], "two independent reports")
            sentence_id = store.add_sentence(revision_id, 1, "Reported fact.", [claim_id])
            shot_id = store.add_shot(revision_id, sentence_id, 0, 1000, "example.org")
            visual = root / episode_id / "revisions" / revision_id / "render_work" / "card_001.png"
            visual.parent.mkdir(parents=True)
            visual.write_bytes(b"reviewed-graphic")
            with store.connection:
                store.connection.execute("INSERT INTO generated_visual VALUES (?, ?, ?, ?, ?)",
                    (shot_id, "render_work/card_001.png", hashlib.sha256(visual.read_bytes()).hexdigest(),
                     "文字画面", "null"))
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
                self.assertEqual(client.get(f"/revisions/{revision_id}/subtitles",
                                            headers={"Authorization": auth}).status_code, 404)
                (root / "article.png").write_bytes(b"png-bytes")
                screenshot = client.get(f"/sources/{source_id}/screenshot",
                                        headers={"Authorization": auth})
                self.assertEqual(screenshot.status_code, 200)
                self.assertEqual(screenshot.content, b"png-bytes")
                self.assertEqual(screenshot.headers["content-type"], "image/png")
                self.assertEqual(client.get(f"/revisions/{revision_id}/shots/{shot_id}/image",
                                            headers={"Authorization": auth}).content, b"reviewed-graphic")
                approved_shot = client.post("/review/shot", headers={"Authorization": auth}, data={
                    "revision_id": revision_id, "shot_id": shot_id, "decision": "approve",
                }, follow_redirects=False)
                self.assertEqual(approved_shot.status_code, 303)
                reviewed = client.post("/review/sentence", headers={"Authorization": auth}, data={
                    "revision_id": revision_id, "sentence_id": sentence_id, "decision": "approve",
                }, follow_redirects=False)
                self.assertEqual(reviewed.status_code, 303)
                store = EpisodeStore(root)
                self.assertEqual(store.manifest(revision_id)["sentences"][0]["review_status"], "approved")
                self.assertEqual(store.manifest(revision_id)["sentences"][0]["shots"][0]["review_status"], "approved")
                store.close()

                edited = client.post(f"/revisions/{revision_id}/sentences/{sentence_id}/edit",
                                     headers={"Authorization": auth},
                                     data={"text": "Reported fact!"}, follow_redirects=False)
                self.assertEqual(edited.status_code, 303)
                new_revision = edited.headers["location"].rsplit("/", 1)[-1]
                self.assertNotEqual(new_revision, revision_id)
                store = EpisodeStore(root)
                self.assertEqual(store.manifest(revision_id)["sentences"][0]["text"], "Reported fact.")
                new_manifest = store.manifest(new_revision)
                self.assertEqual(new_manifest["sentences"][0]["text"], "Reported fact!")
                self.assertEqual(new_manifest["sentences"][0]["review_status"], "pending")
                self.assertEqual(new_manifest["sentences"][0]["shots"], [])
                self.assertIsNone(new_manifest["revision"]["checked_at"])
                store.close()

                submitted = client.post("/jobs", headers={"Authorization": auth}, json={
                    "kind": "render", "payload": {"revision_id": new_revision, "duration": 90},
                    "idempotency_key": "review-render"})
                self.assertEqual(submitted.status_code, 200)
                job_id = submitted.json()["id"]
                self.assertEqual(client.get(f"/jobs/{job_id}", headers={"Authorization": auth}).json()["status"],
                                 "queued")
                self.assertEqual(client.post(f"/jobs/{job_id}/cancel", headers={"Authorization": auth})
                                 .json()["status"], "cancelled")
                self.assertEqual(client.post(f"/jobs/{job_id}/retry", headers={"Authorization": auth})
                                 .json()["status"], "queued")


if __name__ == "__main__":
    unittest.main()

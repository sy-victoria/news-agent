import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.app import NARRATION_CHARS_PER_SECOND
from news_agent.episode import EpisodeStore
from news_agent.jobs import JobStore, execute_job, resumable_research_attempt, reusable_research_result, run_once
from news_agent.operations_eval import script_fingerprint
from news_agent.run_spec import research_run_spec


class JobTests(unittest.TestCase):
    def test_research_retry_resumes_previous_checkpoint_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = JobStore(root)
            try:
                job_id = queue.submit("research", {"topic": "Flood update"})
                job = queue.claim()
                job["attempts"] = 2
                previous = root / "attempts" / "jobs" / job_id / "1"
                previous.mkdir(parents=True)
                (previous / "graph_input.json").write_text('{"schema_version":2}', encoding="utf-8")
                (previous / "graph_checkpoints.sqlite3").write_bytes(b"checkpoint")
                (previous / "source_leads.json").write_text("[]", encoding="utf-8")
                spec = research_run_spec("Flood update", style="flash", duration=90,
                                         search_api="none", source_urls=[], source_file=None)
                (previous / "run_config.json").write_text(json.dumps(spec), encoding="utf-8")
                self.assertTrue(resumable_research_attempt(previous, job["payload"]))
                self.assertFalse(resumable_research_attempt(previous, {**job["payload"], "style": "analysis"}))

                async def interrupted(_topic, output, **options):
                    self.assertEqual(output, previous)
                    self.assertTrue(options["resume"])
                    raise RuntimeError("resume reached")

                with patch("news_agent.jobs.run_research", side_effect=interrupted):
                    with self.assertRaisesRegex(RuntimeError, "resume reached"):
                        execute_job(root, job)
            finally:
                queue.close()

    def test_research_retry_reuses_only_complete_matching_artifact(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = JobStore(root)
            try:
                job_id = queue.submit("research", {"topic": "Earthquake update", "duration": 60})
                job = queue.claim()
                job["attempts"] = 2
                first = root / "attempts" / "jobs" / job_id / "1"

                def save_artifact(folder_path):
                    folder_path.mkdir(parents=True, exist_ok=True)
                    store = EpisodeStore(root)
                    try:
                        episode_id, revision_id = store.new_episode("Earthquake update")
                        manifest = store.manifest(revision_id)
                    finally:
                        store.close()
                    record = {"topic": "Earthquake update", "run_mode": "autonomous_research",
                              "run_id": "test-run", "episode_id": episode_id, "revision_id": revision_id,
                              "target_chars": round(60 * NARRATION_CHARS_PER_SECOND),
                              "status": "insufficient_evidence", "script_sha256": script_fingerprint(manifest),
                              "script_sentences": 0, "script_chars": 0}
                    (folder_path / "trace.jsonl").write_text(
                        json.dumps({"run_id": "test-run", "phase": "run", "event": "start"}) + "\n"
                        + json.dumps({"run_id": "test-run", "phase": "run", "event": "finish"}) + "\n",
                        encoding="utf-8")
                    for name in ("candidate_script.md", "candidate_verification.md", "research_policy.json"):
                        (folder_path / name).write_text("saved", encoding="utf-8")
                    (folder_path / "research.json").write_text(json.dumps(record), encoding="utf-8")
                    return record

                valid = save_artifact(first)
                with patch("news_agent.jobs.run_research", side_effect=AssertionError("should reuse")):
                    self.assertEqual(execute_job(root, job), valid)
                (first / "trace.jsonl").write_text(
                    json.dumps({"run_id": "test-run", "phase": "run", "event": "start"}) + "\n",
                    encoding="utf-8")
                self.assertIsNone(reusable_research_result(root, job, first / "research.json"))
                save_artifact(first)
                unsupported_success = {**valid, "status": "awaiting_review"}
                (first / "research.json").write_text(json.dumps(unsupported_success), encoding="utf-8")
                self.assertIsNone(reusable_research_result(root, job, first / "research.json"))
                tampered = {**valid, "topic": "Other story"}
                (first / "research.json").write_text(json.dumps(tampered), encoding="utf-8")

                async def rerun(_topic, output, **_kwargs):
                    save_artifact(output)

                with patch("news_agent.jobs.run_research", side_effect=rerun) as called:
                    self.assertEqual(execute_job(root, job)["topic"], "Earthquake update")
                    self.assertEqual(called.call_count, 1)
            finally:
                queue.close()

    def test_worker_rejects_incomplete_research_result(self):
        async def incomplete(_topic, output, **_kwargs):
            output.mkdir(parents=True)
            (output / "research.json").write_text('{"status":"awaiting_review"}', encoding="utf-8")

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = JobStore(root)
            try:
                queue.submit("research", {"topic": "Earthquake update"})
                with patch("news_agent.jobs.run_research", side_effect=incomplete):
                    job = run_once(root)
                self.assertEqual(job["status"], "queued")
                self.assertIn("Research artifact is incomplete", job["last_error"])
            finally:
                queue.close()

    def test_idempotent_claim_retry_and_completion(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first, second = JobStore(root), JobStore(root)
            try:
                payload = {"revision_id": "revision", "duration": 90}
                job_id = first.submit("render", payload, idempotency_key="render-revision")
                self.assertEqual(second.submit("render", payload, idempotency_key="render-revision"), job_id)
                with self.assertRaisesRegex(ValueError, "different job"):
                    second.submit("render", {"revision_id": "another"},
                                  idempotency_key="render-revision")
                claimed = first.claim()
                self.assertEqual(claimed["id"], job_id)
                self.assertIsNone(second.claim())
                first.fail(job_id, RuntimeError("temporary"))
                self.assertEqual(first.get(job_id)["status"], "queued")
                self.assertIsNone(second.claim())
                with first.connection:
                    first.connection.execute("UPDATE job SET not_before='2000-01-01T00:00:00+00:00' WHERE id=?",
                                             (job_id,))
                self.assertEqual(second.claim()["attempts"], 2)
                second.finish(job_id, {"revision_id": "revision"})
                self.assertEqual(first.get(job_id)["result"]["revision_id"], "revision")
            finally:
                first.close()
                second.close()

    def test_worker_recovers_stale_job_without_claiming_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = JobStore(root)
            try:
                job_id = queue.submit("research", {"topic": "case"})
                self.assertEqual(queue.claim()["attempts"], 1)
                with queue.connection:
                    queue.connection.execute("UPDATE job SET heartbeat_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                                             (job_id,))
                with patch("news_agent.jobs.execute_job", return_value={"status": "awaiting_review"}):
                    completed = run_once(root)
                self.assertEqual(completed["status"], "completed")
                self.assertEqual(completed["attempts"], 2)
                self.assertIsNone(queue.claim())
            finally:
                queue.close()

    def test_queued_cancellation_prevents_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            queue = JobStore(Path(folder))
            try:
                job_id = queue.submit("research", {"topic": "case"})
                self.assertEqual(queue.cancel(job_id)["status"], "cancelled")
                self.assertIsNone(queue.claim())
                self.assertEqual(queue.retry(job_id)["status"], "queued")
                self.assertEqual(queue.claim()["attempts"], 1)
            finally:
                queue.close()

    def test_timed_out_research_is_recorded_and_retriable(self):
        async def stalled_research(*args, **kwargs):
            await asyncio.sleep(1)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = JobStore(root)
            try:
                job_id = queue.submit("research", {"topic": "case"})
                with patch("news_agent.jobs.run_research", side_effect=stalled_research), \
                        patch.dict("os.environ", {"NEWS_AGENT_RESEARCH_TIMEOUT_SECONDS": "0.01"}):
                    result = run_once(root)
                self.assertEqual(result["status"], "queued")
                self.assertEqual(result["attempts"], 1)
                self.assertIn("TimeoutError", result["last_error"])
                self.assertEqual(queue.get(job_id)["status"], "queued")
            finally:
                queue.close()


if __name__ == "__main__":
    unittest.main()

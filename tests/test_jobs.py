import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.jobs import JobStore, run_once


class JobTests(unittest.TestCase):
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

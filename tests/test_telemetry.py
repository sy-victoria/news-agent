import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from news_agent.app import model_json
from news_agent.telemetry import phase, trace_run


class TelemetryTests(unittest.TestCase):
    def test_trace_records_model_latency_and_usage_without_prompt_or_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "trace.jsonl"
            response = Mock(status_code=200)
            response.json.return_value = {"choices": [{"message": {"content": '{"ok": true}'}}],
                                          "usage": {"total_tokens": 42}}
            with patch.dict("os.environ", {"OPENAI_API_KEY": "private-token",
                                        "OPENAI_MODEL": "test-model"}):
                with patch("news_agent.app.requests.post", return_value=response):
                    with trace_run(path, run_id="test-run"):
                        self.assertEqual(model_json("private system prompt", {"secret": "private input"}),
                                         {"ok": True})
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("private-token", raw)
            self.assertNotIn("private system prompt", raw)
            self.assertNotIn("private input", raw)
            rows = [json.loads(line) for line in raw.splitlines()]
            self.assertTrue(any(row["phase"] == "model_api_request" and row["event"] == "finish"
                                and "duration_ms" in row for row in rows))
            self.assertTrue(any(row["event"] == "usage" and row["count"] == 42 for row in rows))

    def test_error_trace_keeps_only_exception_type(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "trace.jsonl"
            with self.assertRaisesRegex(RuntimeError, "private detail"):
                with trace_run(path):
                    with phase("capture"):
                        raise RuntimeError("private detail")
            raw = path.read_text(encoding="utf-8")
            self.assertNotIn("private detail", raw)
            self.assertIn('"error_type":"RuntimeError"', raw)

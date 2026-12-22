import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from news_agent.writer_config import install_writer_config, main, writer_settings


class WriterConfigTests(unittest.TestCase):
    def test_private_runtime_file_is_loaded_without_putting_key_in_run_spec(self):
        from news_agent.run_spec import research_run_spec

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "secrets" / "writer.json"
            with patch.dict(os.environ, {"NEWS_AGENT_WRITER_CONFIG_FILE": str(path)}, clear=True):
                self.assertEqual(install_writer_config("gpt-test", "https://api.example/v1",
                                                       api_key="private-writer-key"), path)
                self.assertEqual(writer_settings(), {"api_key": "private-writer-key",
                                                     "model": "gpt-test",
                                                     "base_url": "https://api.example/v1"})
                spec = research_run_spec("Test", style="flash", duration=60,
                                         search_api="none", source_urls=[], source_file=None)
            self.assertEqual(spec["writer_model"], "gpt-test")
            self.assertNotIn("private-writer-key", json.dumps(spec))
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_environment_override_and_insecure_file_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "writer.json"
            path.write_text('{"api_key":"from-file","model":"gpt-file"}', encoding="utf-8")
            if os.name == "posix":
                os.chmod(path, 0o600)
            with patch.dict(os.environ, {"NEWS_AGENT_WRITER_CONFIG_FILE": str(path),
                                     "NEWS_AGENT_WRITER_MODEL": "gpt-env"}, clear=True):
                self.assertEqual(writer_settings()["model"], "gpt-env")
                self.assertEqual(writer_settings()["api_key"], "from-file")
                if os.name == "posix":
                    os.chmod(path, 0o644)
                    with self.assertRaises(PermissionError):
                        writer_settings()

    def test_installer_rejects_embedded_url_credentials_and_non_gpt_model(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "writer.json"
            with patch.dict(os.environ, {"NEWS_AGENT_WRITER_CONFIG_FILE": str(path)}, clear=True):
                with self.assertRaisesRegex(ValueError, "without embedded credentials"):
                    install_writer_config("gpt-test", "https://key:secret@api.example/v1", "test")
                with self.assertRaisesRegex(ValueError, "GPT model"):
                    install_writer_config("news-qwen14", "https://api.example/v1", "test")

    def test_cli_prompts_for_key_without_printing_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "writer.json"
            output = StringIO()
            with patch.dict(os.environ, {"NEWS_AGENT_WRITER_CONFIG_FILE": str(path)}, clear=True):
                with patch("news_agent.writer_config.getpass.getpass", return_value="private-key"):
                    with redirect_stdout(output):
                        self.assertEqual(main(["install", "--model", "gpt-test",
                                               "--base-url", "https://api.example/v1"]), 0)
                        self.assertEqual(main(["status"]), 0)
            self.assertNotIn("private-key", output.getvalue())
            self.assertIn('"configured": true', output.getvalue())

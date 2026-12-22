import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.run_spec import research_run_spec, verify_run_spec


class ResearchRunSpecTests(unittest.TestCase):
    def test_config_is_stable_and_keeps_credentials_and_article_out(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "private.txt"
            source.write_text("Private supplied article", encoding="utf-8")
            with patch.dict("os.environ", {"OPENAI_API_KEY": "private-token",
                                        "OPENAI_BASE_URL": "https://key:private@model.example/v1",
                                        "OPENAI_MODEL": "news-model",
                                         "NEWS_AGENT_WRITER_API_KEY": "writer-private-token",
                                         "NEWS_AGENT_WRITER_MODEL": "gpt-writer",
                                        "TAVILY_API_KEY": "search-token"}):
                spec = research_run_spec("Flood report", style="flash", duration=90,
                                         search_api="tavily",
                                         source_urls=["https://publisher.example/report"],
                                         source_file=source)
                same = research_run_spec("Flood report", style="flash", duration=90,
                                         search_api="tavily",
                                         source_urls=["https://publisher.example/report"],
                                         source_file=source)
            raw = json.dumps(spec)
            for forbidden in ("private-token", "writer-private-token", "search-token", "private@", "Private supplied article",
                              "https://publisher.example/report", "Flood report"):
                self.assertNotIn(forbidden, raw)
            self.assertEqual(spec, same)
            self.assertEqual(spec["schema_version"], 2)
            self.assertEqual(spec["editorial_model"], "news-model")
            self.assertEqual(spec["writer_model"], "gpt-writer")
            self.assertEqual(len(spec["policy_sha256"]), 4)
            self.assertTrue(verify_run_spec(spec))
            self.assertFalse(verify_run_spec({**spec, "style": "analysis"}))

    def test_material_setting_changes_config_fingerprint(self):
        base = research_run_spec("Flood", style="flash", duration=60,
                                 search_api="none", source_urls=[], source_file=None)
        changed = research_run_spec("Flood", style="analysis", duration=60,
                                    search_api="none", source_urls=[], source_file=None)
        self.assertNotEqual(base["config_sha256"], changed["config_sha256"])

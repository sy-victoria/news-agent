import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from news_agent.research_tools import extract_article, read_passages, require_public_url
from open_deep_research.utils import get_all_tools


class ResearchToolTests(unittest.TestCase):
    def test_private_address_is_rejected(self):
        with self.assertRaises(ValueError):
            require_public_url("http://127.0.0.1/admin")

    def test_article_snapshot_can_be_read_by_passage_id(self):
        html = "<html><head><title>事件通报</title></head><body><article><h1>事件通报</h1>" + "".join(
            f"<p>这是第{i}段官方通报，包含地点、时间及相应处置情况，供核查人员逐段核对原始信息。</p>"
            for i in range(4)) + "</article></body></html>"
        response = Mock(status_code=200, text=html, url="https://example.org/article",
                        is_redirect=False)
        response.raise_for_status.return_value = None
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                with patch("news_agent.research_tools.require_public_url"):
                    with patch("news_agent.research_tools.requests.get", return_value=response):
                        snapshot = extract_article("https://example.org/article")
                stored = Path(folder) / f"{snapshot['id']}.json"
                self.assertTrue(stored.exists())
                excerpt = json.loads(read_passages.invoke({"source_id": snapshot["id"], "passage_id": "P1"}))
                self.assertEqual(excerpt["source_id"], snapshot["id"])
                self.assertTrue(any("官方通报" in item["text"] for item in excerpt["passages"]))

    def test_tools_are_registered_in_upstream_researcher(self):
        tools = asyncio.run(get_all_tools({"configurable": {"search_api": "none"}}))
        self.assertTrue({"capture_source", "read_passages"}.issubset({tool.name for tool in tools}))


if __name__ == "__main__":
    unittest.main()

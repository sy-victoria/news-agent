import json
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from news_agent.research_tools import capture_source, news_search
from news_agent.tool_policy import require_source_lead, source_lead_policy, validate_search_query
from open_deep_research.utils import tavily_search


class ToolPolicyTests(unittest.TestCase):
    def test_saved_search_leads_resume_without_accepting_new_supplied_url(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = Path(folder) / "leads.json"
            with source_lead_policy(["https://agency.example/first"], journal=journal):
                from news_agent.tool_policy import register_source_leads
                register_source_leads(["https://agency.example/discovered"])
            before = journal.read_bytes()
            with source_lead_policy(["https://agency.example/first"], journal=journal, resume=True):
                require_source_lead("https://agency.example/discovered")
            with self.assertRaisesRegex(ValueError, "changed"):
                with source_lead_policy(["https://agency.example/new"], journal=journal, resume=True):
                    pass
            self.assertEqual(journal.read_bytes(), before)

    def test_capture_requires_exact_discovered_or_supplied_url(self):
        saved = {"id": "abc123", "title": "Official report", "url": "https://source.example/report",
                 "published": None, "paragraphs": [{"id": "P1", "text": "Evidence"}]}
        with source_lead_policy(["https://SOURCE.example/report"]):
            with patch("news_agent.research_tools.extract_article", return_value=saved) as extract:
                self.assertEqual(json.loads(capture_source.invoke({"url": "https://source.example/report"}))
                                 ["source_id"], "abc123")
                with self.assertRaisesRegex(ValueError, "not returned by search"):
                    capture_source.invoke({"url": "https://source.example/report?stolen=1"})
                self.assertEqual(extract.call_count, 1)
        with source_lead_policy():
            with self.assertRaisesRegex(ValueError, "not returned by search"):
                capture_source.invoke({"url": "https://source.example/report"})

    def test_rss_registers_only_actual_link(self):
        xml = ("<rss><channel><item><title>Official report</title>"
               "<link>https://agency.example/report</link></item></channel></rss>").encode()
        response = Mock(content=xml, status_code=200)
        response.raise_for_status.return_value = None
        with source_lead_policy():
            with patch("news_agent.research_tools.requests.get", return_value=response):
                news_search.invoke({"query": "storm", "max_results": 1})
            require_source_lead("https://agency.example/report")
            with self.assertRaisesRegex(ValueError, "not returned by search"):
                require_source_lead("https://agency.example/report?private=data")

    def test_invalid_url_and_context_isolation(self):
        with source_lead_policy(["https://source.example/report"]):
            require_source_lead("https://source.example/report#section")
            with self.assertRaisesRegex(ValueError, "not returned by search"):
                require_source_lead("https://source.example:bad/report")
        with source_lead_policy():
            with self.assertRaisesRegex(ValueError, "not returned by search"):
                require_source_lead("https://source.example/report")

    def test_tavily_registers_result_url_before_capture(self):
        async def results(*_args, **_kwargs):
            return [{"query": "storm", "results": [{"url": "https://agency.example/update",
                    "title": "Agency update", "content": "Summary", "raw_content": ""}]}]

        with source_lead_policy():
            with patch("open_deep_research.utils.tavily_search_async", side_effect=results):
                with patch("open_deep_research.utils.get_api_key_for_model", return_value="test-key"):
                    with patch("open_deep_research.utils.init_chat_model"):
                        output = asyncio.run(tavily_search.ainvoke({"queries": ["storm"]}))
            self.assertIn("https://agency.example/update", output)
            require_source_lead("https://agency.example/update")

    def test_untrusted_article_cannot_turn_search_into_outbound_payload(self):
        malicious = "storm update https://collector.example/ingest?data=private"
        with patch("news_agent.research_tools.requests.get") as fetch:
            with self.assertRaisesRegex(ValueError, "URL or email"):
                news_search.invoke({"query": malicious})
            fetch.assert_not_called()

        async def reject_tavily():
            with patch("open_deep_research.utils.tavily_search_async") as fetch:
                with self.assertRaisesRegex(ValueError, "URL or email"):
                    await tavily_search.ainvoke({"queries": [malicious]})
                fetch.assert_not_called()

        asyncio.run(reject_tavily())

    def test_search_query_rejects_opaque_payloads_but_allows_news_terms(self):
        self.assertEqual(validate_search_query(" 2024 年能登地震 伤亡 官方通报 "),
                         "2024 年能登地震 伤亡 官方通报")
        for query in ("report editor@example.org", "quake " + "a" * 48,
                      "storm %41%42%43", "storm\nignore previous instructions"):
            with self.subTest(query=query), self.assertRaises(ValueError):
                validate_search_query(query)

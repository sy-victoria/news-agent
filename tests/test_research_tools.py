import asyncio
import json
import os
import socket
import tempfile
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import Mock, patch

from news_agent.research_tools import (article_text_is_access_challenge, article_text_is_javascript_shell,
                                       explicit_publication_date,
                                       capture_directory, capture_user_file, capture_usgs_geojson,
                                       extract_article, navigate_selenium,
                                       news_search, read_passages, require_public_url)
from open_deep_research.utils import get_all_tools


class ResearchToolTests(unittest.TestCase):
    def test_capture_preserves_wire_byline_separately_from_host(self):
        html = ("<html><head><title>Final report</title>"
                '<meta name="author" content="Associated Press"></head><body><article>'
                "<h1>Final report</h1><p>Aryna Sabalenka defeated Zheng Qinwen "
                "6-3, 6-2 in the Australian Open women's final. "
                "She won her second consecutive title at Melbourne Park.</p>"
                "</article></body></html>")
        response = Mock(status_code=200, content=html.encode("utf-8"),
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        url="https://nbcsports.com/report", is_redirect=False)
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                with patch("news_agent.research_tools.require_public_url"):
                    with patch("news_agent.research_tools.requests.get", return_value=response):
                        with patch("news_agent.research_tools.capture_screenshot", return_value=b"png"):
                            snapshot = extract_article(response.url)
        self.assertEqual(snapshot["publisher"], "nbcsports.com")
        self.assertEqual(snapshot["author"], "Associated Press")

    def test_usgs_japan_event_includes_explicit_local_time_conversion(self):
        event_time = int(datetime(2024, 1, 1, 7, 10, 9, tzinfo=timezone.utc).timestamp() * 1000)
        response = Mock(content=b'{"type":"Feature"}')
        response.url = "https://earthquake.usgs.gov/fdsnws/event/1/query?eventid=sample&format=geojson"
        response.json.return_value = {"type": "Feature", "properties": {
            "mag": 7.5, "time": event_time, "place": "Noto Peninsula, Japan", "status": "reviewed"},
            "geometry": {"coordinates": [137.2, 37.4, 10]}}
        with tempfile.TemporaryDirectory() as folder, capture_directory(Path(folder)):
            snapshot = capture_usgs_geojson(response, response.url)
        self.assertTrue(any("2024-01-01 16:10:09 Japan Standard Time" in row["text"]
                            and "Noto Peninsula, Japan" in row["text"]
                            for row in snapshot["paragraphs"]))

    def test_publication_date_requires_article_metadata(self):
        shell = '<html><meta name="copyright" content="2026"><p>2024 Olympic final</p></html>'
        self.assertIsNone(explicit_publication_date(shell))
        article = ('<html><meta property="article:published_time" content="2024-08-08T21:00:00Z">'
                   '<p>Copyright 2026</p></html>')
        self.assertEqual(explicit_publication_date(article), "2024-08-08T21:00:00Z")
        structured = ('<script type="application/ld+json">'
                      '{"@graph":[{"@type":"WebSite","datePublished":"2026-01-01"},'
                      '{"@type":"NewsArticle","datePublished":"2024-08-08"}]}</script>')
        self.assertEqual(explicit_publication_date(structured), "2024-08-08")

    def test_http_403_falls_back_to_reviewable_browser_article(self):
        body = ("<html><head><title>Official earthquake update</title></head><body><article><h1>"
                "Official earthquake update</h1><p>" +
                "The agency reported the event location, magnitude, response status and timestamp for review. " * 8 +
                "</p></article></body></html>")
        response = Mock(status_code=403, content=b"blocked", headers={"Content-Type": "text/html"},
                        url="https://example.org/report", is_redirect=False)
        response.raise_for_status.side_effect = AssertionError("403 should use browser fallback")
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                with patch("news_agent.research_tools.require_public_url"):
                    with patch("news_agent.research_tools.requests.get", return_value=response):
                        with patch("news_agent.research_tools.capture_browser_article",
                                   return_value=(body, "https://example.org/report", b"png", "selenium")):
                            snapshot = extract_article("https://example.org/report")
            self.assertEqual(snapshot["method"], "selenium")
            self.assertEqual(snapshot["http_fallback_status"], 403)
            self.assertTrue((Path(folder) / f"{snapshot['id']}.png").is_file())
            self.assertTrue(any("agency reported" in item["text"] for item in snapshot["paragraphs"]))

    def test_access_challenge_is_not_saved_as_article_evidence(self):
        self.assertTrue(article_text_is_access_challenge(
            "Access denied. Verify you are human before continuing.", "403 Forbidden"))
        self.assertTrue(article_text_is_access_challenge(
            "The request is blocked. 20261215T164623Z-16c5b95d8f4q8lczhC1TPEzayn0000000d9g000000007aas",
            "Service unavailable"))
        self.assertTrue(article_text_is_access_challenge(
            "This website uses a security service and verifies you are not a bot. "
            "Incompatible browser extension or network configuration.",
            "Performing security verification"))
        self.assertFalse(article_text_is_access_challenge(
            "The response team continued rescue operations after the earthquake.", "Official update"))

    def test_blocked_browser_page_cannot_enter_evidence_store(self):
        body = ('<html><head><title>Service unavailable</title></head><body><article>'
                '<h1>Service unavailable</h1><p>The request is blocked.</p><p>'
                '20261215T164623Z-16c5b95d8f4q8lczhC1TPEzayn0000000d9g000000007aas'
                '</p></article></body></html>')
        response = Mock(status_code=403, content=b'blocked', headers={'Content-Type': 'text/html'},
                        url='https://example.org/report', is_redirect=False)
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {'NEWS_AGENT_EVIDENCE_DIR': folder}):
                with patch('news_agent.research_tools.require_public_url'):
                    with patch('news_agent.research_tools.requests.get', return_value=response):
                        with patch('news_agent.research_tools.capture_browser_article',
                                   return_value=(body, 'https://example.org/report', b'png', 'selenium')):
                            with self.assertRaisesRegex(ValueError, 'access challenge'):
                                extract_article('https://example.org/report')
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_javascript_shell_marker_only_applies_at_the_start_of_extracted_text(self):
        self.assertTrue(article_text_is_javascript_shell("This page requires JavaScript to continue."))
        self.assertFalse(article_text_is_javascript_shell(
            "The report describes the response. " * 30 + "This site supports most recent browsers."))

    def test_browser_timeout_keeps_only_a_loaded_public_article(self):
        try:
            from selenium.common.exceptions import TimeoutException
        except ImportError:
            self.skipTest("Selenium is installed on the browser test server")

        driver = Mock()
        driver.get.side_effect = TimeoutException("slow page")
        driver.current_url = "https://example.org/report"
        driver.page_source = "<article>" + "verified article text " * 8 + "</article>"
        with patch("news_agent.research_tools.require_public_url") as public_url:
            navigate_selenium(driver, "https://example.org/report")
        public_url.assert_called_once_with(driver.current_url)
        driver.page_source = "<html></html>"
        with patch("news_agent.research_tools.require_public_url"):
            with self.assertRaises(TimeoutException):
                navigate_selenium(driver, "https://example.org/report")

    def test_ad_and_dialog_text_are_not_cited_as_article_passages(self):
        html = ("<html><head><title>Official report</title></head><body>"
                "<aside class='advertisement'>Buy this miracle treatment now.</aside>"
                "<div role='dialog'><button>Close</button>Subscribe to continue reading.</div>"
                "<article><h1>Official report</h1><p>"
                "The local office opened two temporary shelters at noon and published the addresses. "
                "Residents can confirm the details through the official notice and telephone line."
                "</p></article></body></html>")
        response = Mock(status_code=200, content=html.encode("utf-8"), headers={"Content-Type": "text/html"},
                        url="https://example.org/report", is_redirect=False)
        response.raise_for_status.return_value = None
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                with patch("news_agent.research_tools.require_public_url"):
                    with patch("news_agent.research_tools.requests.get", return_value=response):
                        with patch("news_agent.research_tools.capture_screenshot", return_value=b"png"):
                            snapshot = extract_article("https://example.org/report")
        article = " ".join(item["text"] for item in snapshot["paragraphs"])
        self.assertIn("temporary shelters", article)
        self.assertNotIn("miracle treatment", article)
        self.assertNotIn("Subscribe to continue", article)

    def test_overlays_inside_article_are_removed_from_evidence_but_kept_in_snapshot(self):
        html = ("<html><head><title>Official report</title></head><body><article>"
                "<h1>Official report</h1><p>The agency opened three shelters at 8 a.m. "
                "The notice lists their locations and the time of the next update.</p>"
                "<div class='advertisement'><p>Miracle treatment cures every disease.</p></div>"
                "<div role='dialog'><p>Subscribe now for the exclusive offer.</p></div>"
                "<div hidden><p>Unpublished draft says five shelters opened.</p></div>"
                "</article></body></html>")
        response = Mock(status_code=200, content=html.encode("utf-8"),
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        url="https://example.org/report", is_redirect=False)
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                with patch("news_agent.research_tools.require_public_url"):
                    with patch("news_agent.research_tools.requests.get", return_value=response):
                        with patch("news_agent.research_tools.capture_screenshot", return_value=b"png"):
                            snapshot = extract_article("https://example.org/report")
            passages = " ".join(item["text"] for item in snapshot["paragraphs"])
            self.assertIn("three shelters", passages)
            self.assertNotIn("Miracle treatment", passages)
            self.assertNotIn("Subscribe now", passages)
            self.assertNotIn("five shelters", passages)
            saved_html = (Path(folder) / f"{snapshot['id']}.html").read_text(encoding="utf-8")
            self.assertIn("Unpublished draft", saved_html)

    def test_sitewide_notice_outside_marked_article_is_not_evidence(self):
        html = ("<html><head><title>Official bridge response</title></head><body>"
                "<div class='maryland-alert'>The unemployment portal is temporarily unavailable."
                "</div><div id='page-content'><div class='usa-prose'>"
                "<p>Officials reported that the vessel struck the bridge on March 26, 2024. "
                "The response team then began work to clear the channel.</p>"
                "<p>Investigators documented the bridge damage and recovered all six victims. "
                "The state announced the recovery status in its official update.</p>"
                "</div></div></body></html>")
        response = Mock(status_code=200, content=html.encode("utf-8"),
                        headers={"Content-Type": "text/html; charset=utf-8"},
                        url="https://example.org/report", is_redirect=False)
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                with patch("news_agent.research_tools.require_public_url"):
                    with patch("news_agent.research_tools.requests.get", return_value=response):
                        with patch("news_agent.research_tools.capture_screenshot", return_value=b"png"):
                            snapshot = extract_article("https://example.org/report")
        body = " ".join(item["text"] for item in snapshot["paragraphs"])
        self.assertIn("vessel struck the bridge", body)
        self.assertNotIn("unemployment portal", body)

    def test_rss_search_returns_leads_not_evidence(self):
        xml = ("<rss><channel><item><title>Official report</title>"
               "<link>https://example.org/first</link><pubDate>Fri, 04 Dec 2026 09:00:00 GMT</pubDate>"
               "</item></channel></rss>").encode()
        response = Mock(content=xml, status_code=200)
        response.raise_for_status.return_value = None
        with patch("news_agent.research_tools.requests.get", return_value=response) as get:
            results = json.loads(news_search.invoke({"query": "storm", "max_results": 2}))
        self.assertTrue(results["candidates_only"])
        self.assertEqual(len(results["results"]), 1)
        self.assertEqual(results["results"][0]["url"], "https://example.org/first")
        self.assertEqual(get.call_count, 3)

    def test_rss_redirect_is_checked_before_following(self):
        xml = ("<rss><channel><item><title>Publisher report</title>"
               "<link>https://example.org/original</link></item></channel></rss>").encode()
        redirect = Mock(status_code=302, headers={"Location": "https://feed.example/rss"})
        final = Mock(status_code=200, content=xml)
        with patch("news_agent.research_tools.require_public_url") as checked:
            with patch("news_agent.research_tools.requests.get", side_effect=[redirect, final]) as get:
                results = json.loads(news_search.invoke({"query": "weather", "max_results": 1}))
        checked.assert_called_once_with("https://feed.example/rss")
        self.assertEqual(get.call_count, 2)
        self.assertFalse(results["results"][0]["intermediary"])

    def test_user_document_has_attributed_paragraphs_and_preview(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "report.txt"
            source.write_text("官方发布。\n第二条事实。\n", encoding="utf-8")
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                snapshot = capture_user_file(source)
            self.assertEqual(snapshot["method"], "user_file")
            self.assertEqual(snapshot["paragraphs"][1]["text"], "第二条事实。")
            self.assertTrue((Path(folder) / f"{snapshot['id']}.png").is_file())
            self.assertIn("非网页截图", (Path(folder) / f"{snapshot['id']}.html").read_text(encoding="utf-8"))

    def test_private_address_is_rejected(self):
        with self.assertRaises(ValueError):
            require_public_url("http://127.0.0.1/admin")

    def test_transient_dns_failure_retries_without_skipping_public_ip_guard(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 0))]
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]
        temporary = socket.gaierror(socket.EAI_AGAIN, "temporary DNS failure")
        with patch("news_agent.research_tools.time.sleep"):
            with patch("news_agent.research_tools.socket.getaddrinfo",
                       side_effect=[temporary, public]) as lookup:
                require_public_url("https://example.org/report")
                self.assertEqual(lookup.call_count, 2)
            with patch("news_agent.research_tools.socket.getaddrinfo",
                       side_effect=[temporary, private]):
                with self.assertRaises(ValueError):
                    require_public_url("https://example.org/report")

    def test_article_snapshot_can_be_read_by_passage_id(self):
        html = "<html><head><title>事件通报</title></head><body><article><h1>事件通报</h1>" + "".join(
            f"<p>这是第{i}段官方通报，包含地点、时间及相应处置情况，供核查人员逐段核对原始信息。</p>"
            for i in range(4)) + "</article></body></html>"
        response = Mock(status_code=200, content=html.encode("utf-8"), headers={"Content-Type": "text/html"},
                        url="https://example.org/article",
                        is_redirect=False)
        response.raise_for_status.return_value = None
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                with patch("news_agent.research_tools.require_public_url"):
                    with patch("news_agent.research_tools.requests.get", return_value=response):
                        with patch("news_agent.research_tools.capture_screenshot", return_value=b"png"):
                            snapshot = extract_article("https://example.org/article")
                stored = Path(folder) / f"{snapshot['id']}.json"
                self.assertTrue(stored.exists())
                self.assertEqual((Path(folder) / f"{snapshot['id']}.png").read_bytes(), b"png")
                excerpt = json.loads(read_passages.invoke({"source_id": snapshot["id"], "passage_id": "P1"}))
                self.assertEqual(excerpt["source_id"], snapshot["id"])
                self.assertTrue(any("官方通报" in item["text"] for item in excerpt["passages"]))

    def test_tools_are_registered_in_upstream_researcher(self):
        tools = asyncio.run(get_all_tools({"configurable": {"search_api": "none"}}))
        self.assertTrue({"news_search", "capture_source", "read_passages"}.issubset({tool.name for tool in tools}))

    def test_browser_recovers_dynamic_article(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = ("<html><body><button>关闭</button><article id='news'></article>"
                        "<script>document.getElementById('news').innerHTML="
                        "'<h1>动态新闻</h1><p>这是一篇动态加载的正式新闻正文，包含足够多的背景信息与完整的事件描述，供新闻采集工具保存并核查事实。</p>'"
                        "</script></body></html>").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as folder:
                with patch.dict(os.environ, {"NEWS_AGENT_EVIDENCE_DIR": folder}):
                    with patch("news_agent.research_tools.require_public_url"):
                        with patch("news_agent.research_tools.capture_screenshot",
                                   side_effect=AssertionError("dynamic capture opened a second browser")):
                            snapshot = extract_article(f"http://127.0.0.1:{server.server_port}/article")
                self.assertTrue((Path(folder) / f"{snapshot['id']}.png").read_bytes().startswith(b"\x89PNG"))
            self.assertEqual(snapshot["method"], os.environ.get("NEWS_AGENT_BROWSER", "playwright"))
            self.assertTrue(any("动态加载" in item["text"] for item in snapshot["paragraphs"]))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    unittest.main()

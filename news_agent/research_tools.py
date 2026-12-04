"""Evidence-preserving research tools for Open Deep Research."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import socket
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests
import trafilatura
from langchain_core.tools import tool

DISMISS_LABELS = ["关闭", "拒绝", "稍后再说", "展开全文", "Close", "Reject"]


def evidence_dir() -> Path:
    root = Path(os.environ.get("NEWS_AGENT_EVIDENCE_DIR", "runs/research/evidence")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def require_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Only public HTTP(S) article URLs are accepted")
    addresses = socket.getaddrinfo(parsed.hostname, None)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("Article URL resolves to a non-public address")


def capture_screenshot(url: str) -> bytes:
    """Capture the article as seen by a browser for later editorial review."""
    require_public_url(url)
    if os.environ.get("NEWS_AGENT_BROWSER") == "selenium":
        from selenium import webdriver
        from selenium.webdriver.firefox.service import Service

        options = webdriver.FirefoxOptions()
        options.add_argument("-headless")
        if os.environ.get("NEWS_AGENT_FIREFOX_BINARY"):
            options.binary_location = os.environ["NEWS_AGENT_FIREFOX_BINARY"]
        driver = webdriver.Firefox(
            options=options,
            service=Service(executable_path=os.environ.get("NEWS_AGENT_GECKODRIVER", "geckodriver")),
        )
        try:
            driver.set_page_load_timeout(30)
            driver.get(url)
            require_public_url(driver.current_url)
            from selenium.webdriver.common.by import By
            for label in DISMISS_LABELS:
                buttons = driver.find_elements(By.XPATH, f"//button[normalize-space()='{label}']")
                if len(buttons) == 1 and buttons[0].is_displayed():
                    buttons[0].click()
            return driver.get_screenshot_as_png()
        finally:
            driver.quit()
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()

            def check_request(route):
                try:
                    require_public_url(route.request.url)
                    route.continue_()
                except (OSError, ValueError):
                    route.abort()

            page.route("**/*", check_request)
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(1500)
            for label in DISMISS_LABELS:
                locator = page.get_by_role("button", name=label, exact=True)
                if locator.count() == 1 and locator.is_visible():
                    locator.click(timeout=2000)
            return page.screenshot(full_page=True)
        finally:
            browser.close()


def extract_article(url: str) -> dict:
    require_public_url(url)
    response = requests.get(url, timeout=20, headers={"User-Agent": "news-agent/0.2"}, allow_redirects=False)
    redirects = 0
    while response.is_redirect and redirects < 5:
        from urllib.parse import urljoin

        url = urljoin(url, response.headers["Location"])
        require_public_url(url)
        response = requests.get(url, timeout=20, headers={"User-Agent": "news-agent/0.2"}, allow_redirects=False)
        redirects += 1
    response.raise_for_status()
    if response.is_redirect:
        raise ValueError("Too many redirects")
    html = response.text
    extraction_method = "http"
    article = trafilatura.extract(html, output_format="json", with_metadata=True, include_tables=True)
    if not article or len(json.loads(article).get("text", "")) < 80:
        if os.environ.get("NEWS_AGENT_BROWSER") == "selenium":
            from selenium import webdriver
            from selenium.webdriver.common.by import By
            from selenium.webdriver.firefox.service import Service

            options = webdriver.FirefoxOptions()
            options.add_argument("-headless")
            if os.environ.get("NEWS_AGENT_FIREFOX_BINARY"):
                options.binary_location = os.environ["NEWS_AGENT_FIREFOX_BINARY"]
            driver = webdriver.Firefox(
                options=options,
                service=Service(executable_path=os.environ.get("NEWS_AGENT_GECKODRIVER", "geckodriver")),
            )
            try:
                driver.set_page_load_timeout(30)
                driver.get(url)
                for label in DISMISS_LABELS:
                    buttons = driver.find_elements(By.XPATH, f"//button[normalize-space()='{label}']")
                    if len(buttons) == 1 and buttons[0].is_displayed():
                        buttons[0].click()
                html = driver.page_source
                response_url = driver.current_url
                require_public_url(response_url)
            finally:
                driver.quit()
            extraction_method = "selenium"
        else:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()

                def check_request(route):
                    try:
                        require_public_url(route.request.url)
                        route.continue_()
                    except (OSError, ValueError):
                        route.abort()

                page.route("**/*", check_request)
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                for label in DISMISS_LABELS:
                    locator = page.get_by_role("button", name=label, exact=True)
                    if locator.count() == 1 and locator.is_visible():
                        locator.click(timeout=2000)
                html = page.content()
                response_url = page.url
                browser.close()
            extraction_method = "playwright"
        article = trafilatura.extract(html, output_format="json", with_metadata=True, include_tables=True)
    else:
        response_url = response.url
    if not article:
        raise ValueError("Article body could not be extracted")

    extracted = json.loads(article)
    paragraphs = [part.strip() for part in extracted.get("text", "").split("\n") if part.strip()]
    if not paragraphs:
        raise ValueError("Article body is empty")
    source_id = hashlib.sha256((response_url + html).encode("utf-8")).hexdigest()[:16]
    root = evidence_dir()
    (root / f"{source_id}.html").write_text(html, encoding="utf-8")
    (root / f"{source_id}.png").write_bytes(capture_screenshot(response_url))
    snapshot = {"id": source_id, "requested_url": url, "url": response_url,
                "title": extracted.get("title"), "publisher": urlparse(response_url).hostname,
                "published": extracted.get("date"), "retrieved": datetime.now(timezone.utc).isoformat(),
                "method": extraction_method,
                "paragraphs": [{"id": f"P{index}", "text": text} for index, text in enumerate(paragraphs, 1)]}
    (root / f"{source_id}.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


@tool
def capture_source(url: str) -> str:
    """Fetch a news article and preserve its HTML and numbered evidence passages."""
    snapshot = extract_article(url)
    return json.dumps({"source_id": snapshot["id"], "title": snapshot["title"],
                       "url": snapshot["url"], "published": snapshot["published"],
                       "passages": snapshot["paragraphs"][:20]}, ensure_ascii=False)


@tool
def read_passages(source_id: str, passage_id: str) -> str:
    """Read a saved passage and its neighbors from an immutable article snapshot."""
    if len(source_id) != 16 or any(char not in "0123456789abcdef" for char in source_id):
        raise ValueError("Invalid source ID")
    snapshot = json.loads((evidence_dir() / f"{source_id}.json").read_text(encoding="utf-8"))
    paragraphs = snapshot["paragraphs"]
    index = next((i for i, paragraph in enumerate(paragraphs) if paragraph["id"] == passage_id), None)
    if index is None:
        raise ValueError("Unknown passage ID")
    return json.dumps({"source_id": source_id, "url": snapshot["url"],
                       "passages": paragraphs[max(0, index - 1):index + 2]}, ensure_ascii=False)

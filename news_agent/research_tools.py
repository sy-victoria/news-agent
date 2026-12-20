"""Evidence-preserving research tools for Open Deep Research."""

from __future__ import annotations

import hashlib
import html as html_module
import ipaddress
import json
import os
import re
import subprocess
import socket
import tempfile
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urljoin, urlparse
from xml.etree import ElementTree

import requests
import trafilatura
from bs4 import BeautifulSoup, UnicodeDammit
from langchain_core.tools import tool
from .article_filter import clean_article_paragraphs
from .tool_policy import register_source_leads, require_source_lead, validate_search_query

DISMISS_LABELS = ["关闭", "拒绝", "稍后再说", "展开全文", "Close", "Reject"]


def explicit_publication_date(html: str) -> str | None:
    """Use an article's own publication field, not a date guessed from page chrome."""
    soup = BeautifulSoup(html, "html.parser")
    for attributes in (
        {"property": "article:published_time"},
        {"property": "og:article:published_time"},
        {"name": "pubdate"},
        {"itemprop": "datePublished"},
    ):
        tag = soup.find("meta", attrs=attributes)
        if tag and tag.get("content", "").strip():
            return tag["content"].strip()
    tag = soup.find("time", attrs={"itemprop": "datePublished"})
    if tag and tag.get("datetime", "").strip():
        return tag["datetime"].strip()
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            data = json.loads(tag.string or tag.get_text())
        except (TypeError, ValueError):
            continue
        pending = [data]
        while pending:
            item = pending.pop()
            if isinstance(item, list):
                pending.extend(item)
            elif isinstance(item, dict):
                kind = item.get("@type", [])
                kinds = kind if isinstance(kind, list) else [kind]
                if any(isinstance(value, str) and value in {"NewsArticle", "Article", "ReportageNewsArticle"}
                       for value in kinds):
                    published = item.get("datePublished")
                    if isinstance(published, str) and published.strip():
                        return published.strip()
                pending.extend(value for value in item.values() if isinstance(value, (dict, list)))
    return None


@tool
def news_search(query: str, max_results: int = 10) -> str:
    """Find candidate news URLs in public RSS feeds; each result must be captured and checked before citation."""
    query = validate_search_query(query)
    limit = max(1, min(int(max_results), 20))
    encoded = quote(query)
    feeds = [f"https://api.gdeltproject.org/api/v2/doc/doc?query={encoded}&mode=artlist&format=rss&maxrecords={limit}&timespan=7d&sort=datedesc",
             f"https://www.bing.com/news/search?q={encoded}&format=rss",
             f"https://news.google.com/rss/search?q={encoded}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"]
    results: list[dict] = []
    seen: set[str] = set()
    errors = []
    for feed in feeds:
        try:
            current = feed
            for _ in range(4):
                response = requests.get(current, timeout=20, allow_redirects=False,
                                        headers={"User-Agent": "news-agent/0.2"})
                if not 300 <= response.status_code < 400:
                    break
                location = response.headers.get("Location")
                if not location:
                    raise ValueError("RSS redirect has no Location")
                current = urljoin(current, location)
                require_public_url(current)
            else:
                raise ValueError("Too many RSS redirects")
            response.raise_for_status()
            root = ElementTree.fromstring(response.content)
            for item in root.findall("./channel/item"):
                url = (item.findtext("link") or "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                results.append({"title": item.findtext("title") or "", "url": url,
                                "published": item.findtext("pubDate") or "",
                                "feed": urlparse(current).hostname,
                                "intermediary": urlparse(url).hostname == "news.google.com"})
                if len(results) >= limit:
                    break
        except (requests.RequestException, ElementTree.ParseError, ValueError) as exc:
            errors.append(f"{urlparse(feed).hostname}: {exc}")
        if len(results) >= limit:
            break
    if not results and errors:
        raise RuntimeError("RSS search failed: " + "; ".join(errors))
    register_source_leads(item["url"] for item in results[:limit])
    return json.dumps({"query": query, "candidates_only": True, "results": results[:limit],
                       "errors": errors}, ensure_ascii=False)


_capture_directory: ContextVar[Path | None] = ContextVar("capture_directory", default=None)


@contextmanager
def capture_directory(path: Path):
    token = _capture_directory.set(path)
    try:
        yield
    finally:
        _capture_directory.reset(token)


def evidence_dir() -> Path:
    root = (_capture_directory.get() or Path(os.environ.get("NEWS_AGENT_EVIDENCE_DIR", "runs/research/evidence"))).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def require_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Only public HTTP(S) article URLs are accepted")
    for attempt in range(3):
        try:
            addresses = socket.getaddrinfo(parsed.hostname, None)
            break
        except socket.gaierror as error:
            if error.errno != socket.EAI_AGAIN or attempt == 2:
                raise
            time.sleep(0.25 * 2 ** attempt)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise ValueError("Article URL resolves to a non-public address")


def capture_screenshot(url: str) -> bytes:
    """Capture the article as seen by a browser for later editorial review."""
    require_public_url(url)
    if os.environ.get("NEWS_AGENT_BROWSER") == "selenium":
        from selenium import webdriver
        from selenium.webdriver.firefox.service import Service

        options = webdriver.FirefoxOptions()
        options.page_load_strategy = "eager"
        options.add_argument("-headless")
        if os.environ.get("NEWS_AGENT_FIREFOX_BINARY"):
            options.binary_location = os.environ["NEWS_AGENT_FIREFOX_BINARY"]
        driver = webdriver.Firefox(
            options=options,
            service=Service(executable_path=os.environ.get("NEWS_AGENT_GECKODRIVER", "geckodriver")),
        )
        try:
            driver.set_page_load_timeout(30)
            navigate_selenium(driver, url)
            require_public_url(driver.current_url)
            from selenium.webdriver.common.by import By
            for label in DISMISS_LABELS:
                buttons = driver.find_elements(By.XPATH, f"//button[normalize-space()='{label}']")
                if len(buttons) == 1 and buttons[0].is_displayed():
                    buttons[0].click()
            return driver.get_full_page_screenshot_as_png()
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


def capture_user_file(path: Path) -> dict:
    """Preserve a supplied UTF-8 text document as attributed, reviewable evidence."""
    from PIL import Image, ImageDraw
    from .video import font, wrap

    path = Path(path)
    text = path.read_text(encoding="utf-8")
    paragraphs = [part.strip() for part in text.splitlines() if part.strip()]
    if not paragraphs:
        raise ValueError("Supplied document is empty")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    url = f"urn:news-agent:user-file:{digest}"
    body = "<html><meta charset='utf-8'><article><p>用户提供文本预览（非网页截图）</p><h1>" + html_module.escape(path.name) + "</h1>"
    body += "".join("<p>" + html_module.escape(part) + "</p>" for part in paragraphs) + "</article></html>"
    source_id = hashlib.sha256((url + body).encode("utf-8")).hexdigest()[:16]
    root = evidence_dir()
    (root / f"{source_id}.html").write_text(body, encoding="utf-8")
    image = Image.new("RGB", (1920, 1080), "white")
    draw = ImageDraw.Draw(image)
    draw.text((80, 70), "用户提供文本预览（非网页截图）", font=font(38), fill="black")
    draw.text((80, 130), path.name[:80], font=font(32), fill="black")
    lines = [line for part in paragraphs for line in wrap(draw, part[:900], font(28), 1750)][:25]
    for index, line in enumerate(lines):
        draw.text((80, 200 + 34 * index), line, font=font(28), fill="black")
    image.save(root / f"{source_id}.png")
    snapshot = {"id": source_id, "requested_url": url, "url": url,
                "title": path.name, "publisher": "用户提供资料", "published": None,
                "retrieved": datetime.now(timezone.utc).isoformat(), "method": "user_file",
                "paragraphs": [{"id": f"P{index}", "text": part} for index, part in enumerate(paragraphs, 1)]}
    (root / f"{source_id}.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


def capture_browser_article(url: str) -> tuple[str, str, bytes, str]:
    """Capture a rendered article while retaining URL safety and review imagery."""
    require_public_url(url)
    if os.environ.get("NEWS_AGENT_BROWSER") == "selenium":
        from selenium import webdriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.firefox.service import Service

        options = webdriver.FirefoxOptions()
        options.page_load_strategy = "eager"
        options.add_argument("-headless")
        if os.environ.get("NEWS_AGENT_FIREFOX_BINARY"):
            options.binary_location = os.environ["NEWS_AGENT_FIREFOX_BINARY"]
        driver = webdriver.Firefox(
            options=options,
            service=Service(executable_path=os.environ.get("NEWS_AGENT_GECKODRIVER", "geckodriver")),
        )
        try:
            driver.set_page_load_timeout(30)
            navigate_selenium(driver, url)
            response_url = driver.current_url
            require_public_url(response_url)
            for label in DISMISS_LABELS:
                buttons = driver.find_elements(By.XPATH, f"//button[normalize-space()='{label}']")
                if len(buttons) == 1 and buttons[0].is_displayed():
                    buttons[0].click()
            return driver.page_source, response_url, driver.get_full_page_screenshot_as_png(), "selenium"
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
            response_url = page.url
            require_public_url(response_url)
            return page.content(), response_url, page.screenshot(full_page=True), "playwright"
        finally:
            browser.close()


def article_text_is_access_challenge(text: str, title: str = "") -> bool:
    leading_text = (title + "\n" + text[:800]).casefold()
    return any(marker in leading_text for marker in (
        "access denied", "403 forbidden", "verify you are human", "checking your browser",
        "request blocked", "the request is blocked", "service unavailable",
        "automated requests", "unusual traffic", "captcha",
        "performing security verification", "verifies you are not a bot",
        "incompatible browser extension or network configuration"))


def article_content_markup(html: str) -> str:
    """Remove UI overlays, then prefer the publisher's marked article body."""
    soup = BeautifulSoup(html, "html.parser")
    ui_tokens = {"ad", "ads", "advert", "advertisement", "ad-container",
                 "cookie-banner", "cookie-consent", "consent-banner",
                 "newsletter-popup", "subscribe-modal", "paywall-overlay",
                 "popup-overlay"}
    for node in list(soup.select("[role='dialog'], [aria-modal='true'], [hidden], [aria-hidden='true']")):
        node.decompose()
    for node in list(soup.select("[class], [id]")):
        if node.parent is None:
            continue
        tokens = {str(value).casefold() for value in node.get("class", [])}
        tokens.add(str(node.get("id", "")).casefold())
        if tokens & ui_tokens:
            node.decompose()
    body = soup.select_one("#page-content .usa-prose")
    if body is None or len(body.get_text(" ", strip=True)) < 200:
        return str(soup)
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    return ("<html><head><title>" + html_module.escape(title) + "</title></head>"
            "<body><article>" + str(body) + "</article></body></html>")


def article_text_is_javascript_shell(text: str) -> bool:
    leading_text = text[:500].casefold()
    return "requires javascript" in leading_text or "supports most recent browsers" in leading_text


def capture_pdf_response(response: requests.Response, requested_url: str) -> dict:
    """Keep an official PDF, page text, and page renders as one auditable capture."""
    response.raise_for_status()
    pdf_bytes = response.content
    if not pdf_bytes.startswith(b"%PDF-") or len(pdf_bytes) > 25_000_000:
        raise ValueError("PDF is invalid or exceeds 25 MB")
    final_url = response.url or requested_url
    require_public_url(final_url)
    with tempfile.TemporaryDirectory() as temporary:
        pdf_path = Path(temporary) / "source.pdf"
        pdf_path.write_bytes(pdf_bytes)
        try:
            info = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True,
                                  text=True, check=True, timeout=30)
        except FileNotFoundError as error:
            raise RuntimeError("PDF capture requires poppler-utils (pdfinfo, pdftotext, pdftoppm)") from error
        match = re.search(r"^Pages:\s*(\d+)", info.stdout, re.M)
        pages = int(match.group(1)) if match else 0
        if not 1 <= pages <= 40:
            raise ValueError("PDF capture supports 1 to 40 reviewable pages")
        paragraphs, rendered = [], []
        for page_number in range(1, pages + 1):
            result = subprocess.run(["pdftotext", "-f", str(page_number), "-l",
                                     str(page_number), "-raw", str(pdf_path), "-"],
                                    capture_output=True, text=True, check=True, timeout=30)
            lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
            chunk = ""
            for line in lines:
                if chunk and len(chunk) + len(line) + 1 > 900:
                    paragraphs.append({"id": f"P{page_number}-{len(paragraphs)+1}",
                                       "text": chunk, "page": page_number})
                    chunk = ""
                chunk = f"{chunk} {line}".strip()
            if chunk:
                paragraphs.append({"id": f"P{page_number}-{len(paragraphs)+1}",
                                   "text": chunk, "page": page_number})
            prefix = Path(temporary) / f"page-{page_number:03d}"
            subprocess.run(["pdftoppm", "-f", str(page_number), "-l",
                            str(page_number), "-singlefile", "-scale-to", "1200",
                            "-png", str(pdf_path), str(prefix)],
                           capture_output=True, check=True, timeout=60)
            rendered.append(prefix.with_suffix(".png").read_bytes())
    if sum(len(item["text"]) for item in paragraphs) < 80:
        raise ValueError("PDF has no substantive extractable text; OCR review is required")
    pdf_hash = hashlib.sha256(pdf_bytes).hexdigest()
    page_hash = hashlib.sha256(b"".join(rendered)).hexdigest()
    html = ("<html><head><meta name=\"source-pdf-sha256\" content=\"" + pdf_hash +
            "\"><meta name=\"source-pdf-pages-sha256\" content=\"" + page_hash +
            "\"></head><body><article data-derived-from=\"pdf\">" +
            "".join(f'<p data-id="{item["id"]}" data-page="{item["page"]}">'
                    f'{html_module.escape(item["text"])}</p>'
                    for item in paragraphs) + "</article></body></html>")
    source_id = hashlib.sha256((final_url + html).encode("utf-8")).hexdigest()[:16]
    root = evidence_dir()
    page_images = []
    for page_number, png in enumerate(rendered, 1):
        name = f"{source_id}.png" if page_number == 1 else f"{source_id}-page-{page_number:03d}.png"
        (root / name).write_bytes(png)
        page_images.append(name)
    (root / f"{source_id}.pdf").write_bytes(pdf_bytes)
    (root / f"{source_id}.html").write_text(html, encoding="utf-8")
    snapshot = {"id": source_id, "requested_url": requested_url, "url": final_url,
                "title": Path(urlparse(final_url).path).name or "PDF report",
                "publisher": urlparse(final_url).hostname, "published": None,
                "retrieved": datetime.now(timezone.utc).isoformat(), "method": "pdf",
                "pdf_sha256": pdf_hash, "pdf_pages_sha256": page_hash,
                "pdf_pages": pages, "page_images": page_images,
                "paragraphs": paragraphs}
    (root / f"{source_id}.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


def validate_pdf_capture(snapshot: dict, html_path: Path) -> list[Path]:
    """Verify the original PDF and every page image against its derived HTML."""
    html_text = html_path.read_text(encoding="utf-8")
    if snapshot.get("method") != "pdf":
        if 'name="source-pdf-sha256"' in html_text:
            raise ValueError("PDF derivative is missing PDF metadata")
        return []
    source_id = snapshot.get("id")
    digest = snapshot.get("pdf_sha256")
    page_digest = snapshot.get("pdf_pages_sha256")
    pages = snapshot.get("pdf_pages")
    if (not isinstance(source_id, str) or not re.fullmatch(r"[0-9a-f]{16}", source_id)
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not isinstance(page_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", page_digest)
            or not isinstance(pages, int) or not 1 <= pages <= 40):
        raise ValueError("PDF capture metadata is invalid")
    pdf_path = html_path.with_suffix(".pdf")
    if (not pdf_path.is_file() or hashlib.sha256(pdf_path.read_bytes()).hexdigest() != digest
            or f'name="source-pdf-sha256" content="{digest}"' not in html_text
            or f'name="source-pdf-pages-sha256" content="{page_digest}"' not in html_text):
        raise ValueError("Original PDF is missing or changed")
    names = [f"{source_id}.png"] + [f"{source_id}-page-{number:03d}.png"
                                          for number in range(2, pages + 1)]
    if snapshot.get("page_images") != names:
        raise ValueError("PDF page image list is invalid")
    images = [html_path.parent / name for name in names]
    if any(not image.is_file() or not image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
           for image in images):
        raise ValueError("PDF page screenshot is missing or invalid")
    if hashlib.sha256(b"".join(image.read_bytes() for image in images)).hexdigest() != page_digest:
        raise ValueError("PDF page screenshot changed after capture")
    article = BeautifulSoup(html_text, "html.parser").select_one('article[data-derived-from="pdf"]')
    html_paragraphs = (article.select("p[data-page]") if article else [])
    expected = [(item.get("id"), item.get("text"), str(item.get("page")))
                for item in snapshot.get("paragraphs", [])]
    actual = [(item.get("data-id"), item.get_text(), item.get("data-page"))
              for item in html_paragraphs]
    if expected != actual:
        raise ValueError("PDF extracted paragraphs differ from saved derivative")
    return [pdf_path, *images[1:]]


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
    if response.is_redirect:
        raise ValueError("Too many redirects")
    content_type = response.headers.get("Content-Type", "").lower()
    if (urlparse(response.url or url).hostname == "earthquake.usgs.gov"
            and ("json" in content_type or urlparse(url).path.endswith(".geojson"))):
        return capture_usgs_geojson(response, url)
    if "application/pdf" in content_type or response.content.startswith(b"%PDF-"):
        return capture_pdf_response(response, url)

    status_fallback = response.status_code in {401, 403, 429, 503}
    extraction_method = "http"
    screenshot = None
    response_url = response.url
    if status_fallback:
        html, response_url, screenshot, extraction_method = capture_browser_article(url)
    else:
        response.raise_for_status()
        # requests defaults text/html without a charset to Latin-1. Decode the
        # original bytes so the page's BOM and HTML charset remain available.
        encoding = requests.utils.get_encoding_from_headers(response.headers)
        preferred = [encoding] if encoding and "charset=" in response.headers.get("Content-Type", "").lower() else []
        decoded = UnicodeDammit(response.content, known_definite_encodings=preferred, is_html=True)
        html = decoded.unicode_markup
        if html is None:
            raise ValueError("Article encoding could not be decoded")

    article = trafilatura.extract(article_content_markup(html), output_format="json",
                                 with_metadata=True, include_tables=True)
    extracted = json.loads(article) if article else {}
    extracted_text = extracted.get("text", "")
    js_shell = article_text_is_javascript_shell(extracted_text)
    if (not article or len(extracted_text) < 80 or js_shell) and not status_fallback:
        html, response_url, screenshot, extraction_method = capture_browser_article(url)
        article = trafilatura.extract(article_content_markup(html), output_format="json",
                                     with_metadata=True, include_tables=True)
        extracted = json.loads(article) if article else {}
        extracted_text = extracted.get("text", "")
    if article_text_is_access_challenge(extracted_text, extracted.get("title") or ""):
        raise ValueError("Browser fallback returned an access challenge, not an article")
    js_shell = article_text_is_javascript_shell(extracted_text)
    if not article or (status_fallback and len(extracted_text) < 80) or js_shell:
        raise ValueError("Browser fallback did not produce a substantive article body")
    if urlparse(response_url).hostname == 'news.google.com':
        raise ValueError('Capture the original publisher URL before citing a Google News lead')
    if not article:
        raise ValueError("Article body could not be extracted")

    extracted = json.loads(article)
    paragraphs = [part.strip() for part in extracted.get("text", "").split("\n") if part.strip()]
    cleaned, _removed_ui = clean_article_paragraphs([
        {"id": f"P{index}", "text": part} for index, part in enumerate(paragraphs, 1)])
    paragraphs = [item["text"] for item in cleaned]
    if not paragraphs:
        raise ValueError("Article body is empty")
    source_id = hashlib.sha256((response_url + html).encode("utf-8")).hexdigest()[:16]
    root = evidence_dir()
    (root / f"{source_id}.html").write_text(html, encoding="utf-8")
    (root / f"{source_id}.png").write_bytes(screenshot if screenshot is not None else capture_screenshot(response_url))
    snapshot = {"id": source_id, "requested_url": url, "url": response_url,
                "title": extracted.get("title"), "publisher": urlparse(response_url).hostname,
                  "author": extracted.get("author"),
                "published": explicit_publication_date(html), "retrieved": datetime.now(timezone.utc).isoformat(),
                "method": extraction_method,
                "http_fallback_status": response.status_code if status_fallback else None,
                "paragraphs": [{"id": f"P{index}", "text": text} for index, text in enumerate(paragraphs, 1)]}
    (root / f"{source_id}.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


def capture_usgs_geojson(response: requests.Response, url: str) -> dict:
    """Turn an official USGS earthquake GeoJSON event into reviewable evidence."""
    from PIL import Image, ImageDraw
    from .video import font, wrap

    response.raise_for_status()
    data = response.json()
    if data.get("type") != "Feature" or not isinstance(data.get("properties"), dict):
        raise ValueError("USGS endpoint did not return a GeoJSON earthquake feature")
    props = data["properties"]
    geometry = data.get("geometry") or {}
    coordinates = geometry.get("coordinates") or []
    magnitude = props.get("mag")
    event_time = props.get("time")
    place = props.get("place")
    if not isinstance(magnitude, (int, float)) or not isinstance(event_time, (int, float)) or not place:
        raise ValueError("USGS GeoJSON is missing required magnitude, time or place")
    event_datetime = datetime.fromtimestamp(event_time / 1000, timezone.utc)
    timestamp = event_datetime.isoformat()
    reviewed = props.get("status") == "reviewed"
    event_line = f"USGS reports magnitude {magnitude:g} at {timestamp} UTC, at {place}."
    if "japan" in place.casefold():
        japanese_time = event_datetime.astimezone(timezone(timedelta(hours=9)))
        event_line += (" The same event occurred at "
                       + japanese_time.strftime("%Y-%m-%d %H:%M:%S")
                       + " Japan Standard Time (JST, UTC+09:00).")
    paragraphs = [f"USGS event title: {props.get('title') or place}.", event_line,
                  f"USGS event status: {props.get('status', 'not provided')}."]
    if len(coordinates) >= 3:
        paragraphs.append(f"USGS event coordinates: longitude {coordinates[0]}, latitude {coordinates[1]}, depth {coordinates[2]} km.")
    paragraphs.append("This is a structured USGS GeoJSON record; values are attributed to USGS and are not eyewitness imagery.")
    raw = response.content
    digest = hashlib.sha256(raw).hexdigest()
    root = evidence_dir()
    root.mkdir(parents=True, exist_ok=True)
    html = ("<html><meta charset='utf-8'><article><h1>USGS GeoJSON record (structured data, not webpage screenshot)</h1>" +
            "".join("<p>" + html_module.escape(p) + "</p>" for p in paragraphs) + "</article></html>")
    html_digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
    source_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:16]
    (root / f"{source_id}.html").write_text(html, encoding="utf-8")
    (root / f"{source_id}.json.raw").write_bytes(raw)
    image = Image.new("RGB", (1920, 1080), "white")
    draw = ImageDraw.Draw(image)
    draw.text((80, 55), "USGS 官方 GeoJSON 结构化数据摘要（非网页截图）", font=font(38), fill="black")
    draw.text((80, 120), f"事件：{place}；震级：{magnitude:g}；状态：{props.get('status', '未知')}", font=font(30), fill="black")
    draw.text((80, 180), f"事件时间：{timestamp} UTC", font=font(28), fill="black")
    draw.text((80, 235), f"来源接口：{url[:120]}", font=font(24), fill="black")
    y = 300
    for paragraph in paragraphs:
        for line in wrap(draw, paragraph, font(26), 1740):
            draw.text((80, y), line, font=font(26), fill="black")
            y += 38
    image.save(root / f"{source_id}.png")
    snapshot = {"id": source_id, "requested_url": url, "url": url, "title": props.get("title") or place,
                "publisher": "U.S. Geological Survey", "published": timestamp,
                "retrieved": datetime.now(timezone.utc).isoformat(), "method": "usgs_geojson",
                "snapshot_hash": html_digest, "raw_response_sha256": digest, "reviewed": reviewed,
                "paragraphs": [{"id": f"P{i}", "text": text} for i, text in enumerate(paragraphs, 1)]}
    (root / f"{source_id}.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    return snapshot


def navigate_selenium(driver, url: str) -> None:
    """Accept a partly loaded article after timeout only when its public URL and DOM exist."""
    from selenium.common.exceptions import TimeoutException

    try:
        driver.get(url)
    except TimeoutException:
        require_public_url(driver.current_url)
        if len(driver.page_source) < 100:
            raise


@tool
def capture_source(url: str) -> str:
    """Fetch a news article and preserve its HTML and numbered evidence passages."""
    require_source_lead(url)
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

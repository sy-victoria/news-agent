"""News retrieval, claim verification, scripting, and video rendering."""

from __future__ import annotations

import argparse
from decimal import Decimal, ROUND_CEILING
from difflib import SequenceMatcher
from itertools import combinations
import json
import os
import re
import sys
import unicodedata
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse
from xml.etree import ElementTree

import requests
from bs4 import BeautifulSoup
from .agent_policy import choose_skill, core_result_verified, distinct_fact_key
from .episode import explicit_quote_scope_supported, independently_supported
from .telemetry import phase, record
from .writer_config import writer_settings

USER_AGENT = "news-agent/1.0 (research and attribution)"
TIMEOUT = 20
NARRATION_CHARS_PER_SECOND = 3.8
_writer_request: ContextVar[bool] = ContextVar("news_agent_writer_request", default=False)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def fetch(url: str) -> requests.Response:
    response = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    return response


def discover(topic: str, limit: int = 12) -> list[str]:
    feeds = [f"https://www.bing.com/news/search?q={quote(topic)}&format=rss",
             f"https://news.google.com/rss/search?q={quote(topic)}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"]
    errors = []
    for url in feeds:
        try:
            root = ElementTree.fromstring(fetch(url).content)
            links = [item.findtext("link") for item in root.findall("./channel/item")[:limit] if item.findtext("link")]
            if links:
                return links
        except (requests.RequestException, ElementTree.ParseError) as exc:
            errors.append(str(exc))
    raise RuntimeError("新闻 RSS 检索失败：" + "; ".join(errors))


def read_source(url: str, number: int) -> dict:
    response = fetch(url)
    soup = BeautifulSoup(response.content, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    title = (soup.title.get_text(" ", strip=True) if soup.title else url)[:200]
    paragraphs = [p.get_text(" ", strip=True) for p in soup.select("article p, main p")]
    if len(" ".join(paragraphs)) < 300:
        paragraphs = [p.get_text(" ", strip=True) for p in soup.select("p")]
    body = "\n".join(p for p in paragraphs if len(p) >= 25)[:12000]
    if len(body) < 80:
        raise ValueError("正文过短")
    published = soup.find("meta", attrs={"property": "article:published_time"})
    if not published:
        published = soup.find("meta", attrs={"name": "date"})
    canonical = soup.find("link", rel="canonical")
    final_url = canonical.get("href") if canonical and canonical.get("href", "").startswith("http") else response.url
    return {"id": f"S{number}", "title": title, "publisher": urlparse(final_url).netloc,
            "url": final_url, "published": published.get("content", "") if published else "",
            "retrieved": now(), "text": body}


def model_json(system: str, payload: dict) -> dict:
    writer = _writer_request.get()
    if writer:
        settings = writer_settings()
        key = settings.get("api_key")
        model = settings.get("model")
        if not key or not model:
            raise RuntimeError("新闻稿需设置 NEWS_AGENT_WRITER_API_KEY 和 NEWS_AGENT_WRITER_MODEL；不会回退到本地模型")
        if model == os.environ.get("OPENAI_MODEL"):
            raise RuntimeError("新闻稿模型不能与本地核查模型相同")
        timeout = float(os.environ.get("NEWS_AGENT_WRITER_TIMEOUT_SECONDS", "300"))
        base_url = settings.get("base_url", "https://api.openai.com/v1")
    else:
        key = os.environ.get("OPENAI_API_KEY")
        model = os.environ.get("OPENAI_MODEL")
        if not key or not model:
            raise RuntimeError("请设置 OPENAI_API_KEY 和 OPENAI_MODEL")
        timeout = float(os.environ.get("NEWS_AGENT_MODEL_TIMEOUT_SECONDS", "120"))
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    if not 0 < timeout <= 900:
        raise ValueError("Model timeout must be between 0 and 900 seconds")
    url = base_url.rstrip("/") + "/chat/completions"
    request_body = {
        "model": model, "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]}
    if not writer:
        request_body["temperature"] = 0
    if not writer and os.environ.get("NEWS_AGENT_DISABLE_MODEL_THINKING") == "1":
        request_body["chat_template_kwargs"] = {"enable_thinking": False}
    output_limit = (os.environ.get("NEWS_AGENT_WRITER_MAX_OUTPUT_TOKENS") if writer
                    else os.environ.get("NEWS_AGENT_MODEL_MAX_TOKENS"))
    if output_limit is not None:
        output_limit = int(output_limit)
        if not 1 <= output_limit <= 8192:
            raise ValueError("Model output token limit must be between 1 and 8192")
        request_body["max_completion_tokens" if writer else "max_tokens"] = output_limit
    last_failure = "unknown"
    for _attempt in range(2):
        with phase("model_api_request"):
            response = requests.post(url, headers={"Authorization": f"Bearer {key}"},
                                     json=request_body, timeout=timeout)
        if response.status_code >= 400:
            try:
                detail = response.json().get("error", {}).get("message", "")
            except (ValueError, AttributeError):
                detail = ""
            raise requests.HTTPError(
                f"Model API HTTP {response.status_code}: {str(detail)[:300]}", response=response)
        try:
            response_body = response.json()
            choice = response_body["choices"][0]
            content = choice["message"]["content"]
            finish_reason = str(choice.get("finish_reason") or "unknown")[:32]
            if finish_reason in {"length", "content_filter"} or choice["message"].get("refusal"):
                last_failure = f"incomplete_or_refused:{finish_reason}"
                record("model_api_request", "invalid_response", error_type=last_failure)
                continue
            if not isinstance(content, str) or not content.strip():
                last_failure = f"empty_content:{finish_reason}"
                record("model_api_request", "invalid_response", error_type=last_failure)
                continue
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                usage = response_body.get("usage") or {}
                if type(usage.get("total_tokens")) is int:
                    record("model_api_request", "usage", count=usage["total_tokens"])
                return parsed
            last_failure = f"non_object_json:{finish_reason}"
        except (KeyError, IndexError, TypeError, ValueError):
            last_failure = "invalid_json_or_response"
        record("model_api_request", "invalid_response", error_type=last_failure)
    raise ValueError(f"Model API returned empty or invalid JSON twice ({last_failure})")


def writer_model_json(system: str, payload: dict) -> dict:
    """Use the separate GPT writer profile without mutating process environment."""
    token = _writer_request.set(True)
    try:
        return model_json(system, payload)
    finally:
        _writer_request.reset(token)


def paired_passages(sources: list[dict], limit: int = 16) -> list[tuple[str, str]]:
    """Retrieve comparable passages for proposing claims, before verification."""
    documents = []
    for source in sources:
        paragraphs = []
        for paragraph in source["text"].splitlines():
            if not 16 <= len(paragraph) <= 2000:
                continue
            normalized = re.sub(r"(?<=\d)\s*[∶:：比]\s*(?=\d)", "比", paragraph.casefold())
            tokens = set(re.findall(r"[a-z0-9]+", normalized))
            tokens.update(re.findall(r"(?=([\u3400-\u9fff]{2}))", normalized))
            if tokens:
                paragraphs.append((paragraph, tokens))
        documents.append(paragraphs)
    matches = []
    for first, second in combinations(documents, 2):
        for left, a in first:
            for right, b in second:
                overlap = len(a & b)
                similarity = overlap / len(a | b)
                if overlap >= 5 and 0.08 <= similarity < 0.8:
                    matches.append((similarity, left, right))
    ranked = sorted(matches, key=lambda match: match[0], reverse=True)
    result, covered = [], set()
    # Cover distinct passages before spending the budget on several near-identical
    # pairs about the headline result. This exposes corroborated process details.
    while ranked and len(result) < limit:
        best = max(range(len(ranked)), key=lambda i: (
            int(ranked[i][1] not in covered) + int(ranked[i][2] not in covered), ranked[i][0]))
        score, left, right = ranked[best]
        if left in covered and right in covered:
            break
        result.append((left, right))
        covered.update((left, right))
        ranked.pop(best)
    if len(result) >= limit:
        return result
    for _score, left, right in ranked:
        if (left, right) not in result:
            result.append((left, right))
            if len(result) == limit:
                break
    return result


def final_table_row_supported(statement: str, quote: str, source: dict | None) -> bool:
    """A result-table row must belong to the final before supporting a final claim."""
    if "决赛" not in statement or not quote.lstrip().startswith("|") or not source:
        return True
    passages = source.get("passages")
    if not passages:
        return True
    rows = [item["text"].strip() for item in passages]
    matches = [index for index, row in enumerate(rows) if quote in row]
    for index in matches:
        previous = rows[:index]
        headings = [(position, bool(re.match(r"^(?:FINAL\b|Final Round\b|决赛)", row, re.I)))
                    for position, row in enumerate(previous) if re.match(
                        r"^(?:FINAL\b|Final Round\b|决赛|SEMI[ -]?FINAL\b|Semi-Finals\b|"
                        r"HEATS\b|Heat\s*[#\d]|Repechage\b|Round One\b|Round 1\b|"
                        r"半决赛|预赛|复活赛)", row, re.I)]
        if headings and headings[-1][1]:
            return True
        # Olympedia exports the final as the last dated table, while its HTML
        # "Final Round" heading is absent from the extracted plain text.
        dates = [position for position, row in enumerate(rows)
                 if re.match(r"^\|\s*Date\s*\|", row, re.I)]
        if dates and index > dates[-1] and len(rows) - dates[-1] <= 20:
            return True
    return False


def stage_supported(statement: str, quote: str, source: dict | None = None) -> bool:
    required = {
        "半决赛": ("半决赛", "semifinal", "semi-final"),
        "1/4决赛": ("1/4决赛", "四分之一决赛", "quarterfinal", "quarter-final"),
        "四分之一决赛": ("1/4决赛", "四分之一决赛", "quarterfinal", "quarter-final"),
        "16强赛": ("16强", "十六强", "round of 16"),
        "32强赛": ("32强", "三十二强", "round of 32"),
    }
    return (all(any(term in quote.casefold() for term in alternatives)
                for stage, alternatives in required.items() if stage in statement)
            and final_table_row_supported(statement, quote, source))


def record_scope_supported(statement: str, quote: str) -> bool:
    """A continental record cannot substantiate a world-record claim."""
    if re.search(r"世界(?:纪|记)录|world record", statement, re.I):
        return bool(re.search(r"世界(?:纪|记)录|\bworld record\b|\bWR\b", quote, re.I))
    if re.search(r"非洲(?:纪|记)录|African record", statement, re.I):
        return bool(re.search(r"非洲(?:纪|记)录|\bAfrican record\b|\bAR\b", quote, re.I))
    return True


def tennis_set_scope_supported(statement: str, quote: str) -> bool:
    """Do not turn an unbroken service game into an undefeated set claim."""
    if not re.search(r"未失一盘|未丢一盘|未输一盘|不失一盘|直落两盘", statement):
        return True
    direct = re.search(r"(?:without|never|didn.t|did not|not)\s+(?:drop|dropping|lose|losing)\s+"
                       r"(?:a\s+|any\s+)?sets?\b|\bstraight\s+sets?\b|"
                       r"\b\d+\s+sets?\s+played\s*,?\s*\d+\s+sets?\s+won\b|"
                       r"未失一盘|未丢一盘|未输一盘|直落两盘|连赢两盘", quote, re.I)
    if re.search(r"整届|本次澳网|整个澳网|夺冠过程|赛程中", statement):
        return bool(direct and not re.search(r"\bstraight\s+sets?\b", direct[0], re.I))
    return bool(direct)


def focused_source_excerpt(text: str, terms: set[str] | None, limit: int = 6000) -> str:
    """Keep matching passages even when an event appears late in a long report."""
    if len(text) <= limit:
        return text
    passages = text.splitlines()
    selected, used = set(), 0
    for index in range(min(2, len(passages))):
        if used + len(passages[index]) + 1 <= min(limit // 4, 1500):
            selected.add(index)
            used += len(passages[index]) + 1
    ranked = sorted(range(len(passages)), key=lambda index: (
        -sum(1 for term in (terms or set())
             if re.search(rf"\b{re.escape(term)}\b", passages[index].casefold())), index))
    for index in ranked:
        if index not in selected and used + len(passages[index]) + 1 <= limit:
            selected.add(index)
            used += len(passages[index]) + 1
    return "\n".join(passages[index] for index in sorted(selected))


def common_ground_proposals(sources: list[dict], topic: str,
                            already_covered: list[str] | None = None,
                            focus_terms: set[str] | None = None) -> list[dict]:
    """Keep exact paired quotations with the proposed shared claim."""
    proposed = []
    for left, right in list(combinations(sources, 2))[:6]:
        if left.get("url") == right.get("url"):
            continue
        excerpt_a = focused_source_excerpt(left["text"], focus_terms)
        excerpt_b = focused_source_excerpt(right["text"], focus_terms)
        result = model_json(
            "You are a bilingual news fact editor. Identify up to four distinct, atomic "
            "facts directly stated by BOTH articles. Write the fact in Chinese and copy "
            "one exact continuous excerpt from EACH article that supports the SAME "
            "whole fact. Compare dates, subjects, units, baselines, and time periods. "
            "Different agencies' estimates with different values are not a common "
            "fact; state only the common denominator. Example: if A says 'about 1:29 a.m. "
            "on March 26' and B says 'early morning of March 26', say 'early morning of "
            "March 26', not 1:29. If A says 'six road workers died' and B says 'six people "
            "died', say 'six people died', not road workers. Copy a complete sentence or "
            "continuous passage from EACH article that independently entails the entire "
            "Chinese fact, including its event subject; a short fragment naming the bridge "
            "is not evidence that a collision occurred there. Do not infer or combine partial "
            "support. Omit facts already covered. Name each quote's original reporting "
            "organization in origin_a and origin_b. Keep each fact to ONE independently "
            "checkable action or result. If both sources describe an early break and a "
            "later break, propose them separately. Do not combine a match result with a "
            "title milestone. Omit years, counts, stages and causes absent from either "
            "supporting quote. "
            "Return only JSON "
            '{"claims":[{"fact":"中文事实","quote_a":"exact text","quote_b":"exact text",'
            '"origin_a":"organization","origin_b":"organization"}]}.',
            {"topic": topic, "already_covered": [*(already_covered or []),
                                                   *(item["fact"] for item in proposed)],
             "article_a": {"url": left.get("url"), "text": excerpt_a},
             "article_b": {"url": right.get("url"), "text": excerpt_b}})
        items = result.get("claims", [])
        if not isinstance(items, list):
            continue
        for item in items[:4]:
            if not isinstance(item, dict):
                continue
            fact, quote_a, quote_b = (item.get(key) for key in ("fact", "quote_a", "quote_b"))
            if (isinstance(fact, str) and 8 <= len(fact.strip()) <= 200
                    and isinstance(quote_a, str) and len(quote_a.strip()) >= 8
                    and isinstance(quote_b, str) and len(quote_b.strip()) >= 8
                    and quote_a in excerpt_a and quote_b in excerpt_b):
                evidence = []
                for source, quote, suffix in ((left, quote_a, "a"), (right, quote_b, "b")):
                    origin = item.get(f"origin_{suffix}")
                    if source.get("id") and isinstance(origin, str) and origin.strip():
                        passage = next((line for line in source["text"].splitlines()
                                        if quote in line and len(line) <= 2000), quote)
                        evidence.append({"source_id": source["id"], "quote": passage,
                                         "stance": "supports", "origin": origin.strip()})
                proposed.append({"fact": fact.strip(), "evidence": evidence})
    unique, by_fact, seen_keys = [], {}, set()
    for item in proposed:
        if item["fact"] not in by_fact:
            key = distinct_fact_key(item["fact"], choose_skill(topic))
            if key not in seen_keys:
                unique.append(item)
                seen_keys.add(key)
                by_fact[item["fact"]] = item
        else:
            by_fact[item["fact"]]["evidence"].extend(item["evidence"])
    return unique


def unique_claim_texts(proposals: list[str], skill: str, limit: int = 28) -> list[str]:
    """Reserve the bounded verification budget for different candidate facts."""
    selected, seen = [], set()
    for proposal in proposals:
        if not isinstance(proposal, str) or not proposal.strip():
            continue
        text = proposal.strip()
        key = distinct_fact_key(text, skill)
        if key in seen:
            continue
        seen.add(key)
        selected.append(text)
        if len(selected) == limit:
            break
    return selected


def common_ground_claims(sources: list[dict], topic: str,
                         already_covered: list[str] | None = None,
                         focus_terms: set[str] | None = None) -> list[str]:
    """Return shared fact wording for callers that do not need paired quotes."""
    return [item["fact"] for item in common_ground_proposals(
        sources, topic, already_covered, focus_terms)]


def atomic_champion_result(statement: str) -> str:
    """Separate the winning result from a model-appended record or milestone."""
    match = re.match(r"^(.{4,150}?(?:夺冠|摘金|获得金牌|获得冠军))(?=[，,；;]|并)", statement)
    return match[1] if match else statement


def focused_claim_passages(source: dict, fact: str) -> list[str]:
    """Find a small original-text window for a missed numeric lead result."""
    numbers = set(re.findall(r"(?<!\d)\d+\.\d+(?!\d)", fact))
    passages = source.get("passages", [])
    matched = [item["text"] for item in passages
               if any(number in item["text"] for number in numbers)]
    matched.sort(key=lambda text: (text.lstrip().startswith("|"), len(text)))
    return matched[:6]


def contradiction_scope_compatible(statement: str, quote: str) -> bool:
    """A different measure or baseline cannot directly refute a numeric claim."""
    if rounded_track_time_is_same_result(statement, quote):
        return False
    claim, passage = statement.casefold(), quote.casefold()
    if ((re.search(r"日本气象厅|\bjma\b", claim) and "usgs reports" in passage
         and not re.search(r"日本气象厅|\bjma\b", passage))
            or (re.search(r"\busgs\b|美国地质调查局", claim)
                and re.search(r"日本气象厅|\bjma\b", passage)
                and not re.search(r"\busgs\b|美国地质调查局", passage))):
        # Two agencies may publish different measurements of the same quake.
        # One agency's value does not refute an attributed report by the other.
        return False
    # Different event timestamps are separate observations, not contradictions.
    clock = re.compile(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)")
    claim_times = {(int(hour), int(minute)) for hour, minute in clock.findall(claim)}
    passage_times = {(int(hour), int(minute)) for hour, minute in clock.findall(passage)}
    chinese_clock = re.compile(r"(?<!\d)(\d{1,2})时(\d{1,2})分")
    claim_times.update((int(hour), int(minute)) for hour, minute in chinese_clock.findall(claim))
    passage_times.update((int(hour), int(minute)) for hour, minute in chinese_clock.findall(passage))
    date_pattern = re.compile(r"(?<!\d)(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})(?:日)?")
    claim_dates = {tuple(map(int, match)) for match in date_pattern.findall(claim)}
    passage_dates = {tuple(map(int, match)) for match in date_pattern.findall(passage)}
    if claim_dates and passage_dates and claim_dates.isdisjoint(passage_dates):
        return False
    claim_magnitudes = set(re.findall(r"(?<!\d)(\d(?:\.\d+)?)\s*(?:级|magnitude)", claim))
    passage_magnitudes = set(re.findall(r"(?:magnitude\s+|(?<!\d))(\d(?:\.\d+)?)\s*(?:级|\b)", passage))
    local_myanmar_time = (any(term in claim for term in ("缅甸", "myanmar")) and
                          any(term in claim for term in ("当地", "local time", "上午", "中午", "下午", "凌晨")) and
                          "utc" in passage)
    local_japan_time = (any(term in claim for term in ("日本", "能登", "石川", "japan", "noto"))
                        and "utc" in passage and "utc" not in claim)
    claim_utc_time = "utc" in claim or bool(re.search(r"\d{2}:\d{2}:\d{2}(?:\.\d+)?z\b", claim))
    passage_utc_time = "utc" in passage or bool(
        re.search(r"\d{2}:\d{2}:\d{2}(?:\.\d+)?z\b", passage))
    if local_myanmar_time:
        local_minutes = set()
        for hour, minute in claim_times:
            if "下午" in claim and 1 <= hour < 12:
                hour += 12
            elif "凌晨" in claim and hour == 12:
                hour = 0
            elif "中午" in claim and 1 <= hour <= 3:
                hour += 12
            local_minutes.add((hour * 60 + minute - 390) % 1440)
        claim_times = {(minute // 60, minute % 60) for minute in local_minutes}
    elif local_japan_time:
        claim_times = {((hour * 60 + minute - 540) % 1440 // 60,
                        (hour * 60 + minute - 540) % 60) for hour, minute in claim_times}
    comparable_times = (claim_times and passage_times and
                        (local_myanmar_time or local_japan_time or
                         claim_utc_time and passage_utc_time))
    if comparable_times:
        if claim_times.isdisjoint(passage_times):
            return False
        if not (claim_magnitudes and passage_magnitudes and
                claim_magnitudes.isdisjoint(passage_magnitudes)):
            # A matching local/UTC event time is not itself a contradiction.
            return False
    explicitly_later_event = any(term in claim for term in (
        "第二次", "第二个", "余震", "second earthquake", "aftershock"))
    if (claim_magnitudes and passage_magnitudes and claim_magnitudes.isdisjoint(passage_magnitudes)
            and not explicitly_later_event and
            (not claim_times or not passage_times or claim_times.isdisjoint(passage_times))):
        # A dated claim without an event time cannot be refuted by a different
        # magnitude record later that day; it may describe another quake.
        return False
    if any(term in claim for term in ("陆地", "land")) and not any(
            term in passage for term in ("陆地", "land")):
        return False
    if any(term in claim for term in ("海洋", "海面", "ocean")) and not any(
            term in passage for term in ("海洋", "海面", "ocean")):
        return False
    if ("20世纪" in claim or "20th-century" in claim) and not (
            "20世纪" in passage or "20th-century" in passage):
        return False
    if ("1850" in claim and "1900" in claim) and not (
            "1850" in passage and "1900" in passage or "pre-industrial" in passage):
        return False
    # Record start years describe the coverage of each temperature series.
    # A record beginning in 1880 does not dispute a record beginning in 1850.
    record_start = re.compile(r"(?:自|从|since|back to|dates back to)\s*(18\d{2})")
    claim_starts = set(record_start.findall(claim))
    passage_starts = set(record_start.findall(passage))
    if claim_starts and passage_starts and claim_starts.isdisjoint(passage_starts):
        return False
    if any(term in claim for term in ("纪录低温", "记录低温", "record cold")) and not any(
            term in passage for term in ("纪录低温", "记录低温", "record cold")):
        return False
    return True


def rounded_track_time_is_same_result(statement: str, quote: str) -> bool:
    """A thousandth rounded up to a hundredth is not a conflicting finish time."""
    if not re.search(r"栏|跑|田径|决赛", statement) or "秒" not in statement:
        return False
    names = re.findall(r"[A-Za-zÀ-ÿ]+(?:[- ][A-Za-zÀ-ÿ]+)+", statement)
    if not names or not any(name.casefold() in quote.casefold() for name in names):
        return False
    ordinal = re.search(r"第([一二三四五六七八九十\d]+)名", statement)
    row = re.match(r"\s*\|?\s*(\d+)\s*\|", quote)
    if not ordinal or not row:
        return False
    ranks = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    rank = int(ordinal[1]) if ordinal[1].isdigit() else ranks.get(ordinal[1])
    if rank != int(row[1]):
        return False
    stated = re.search(r"以\s*(\d+\.\d{2})\s*秒", statement)
    if not stated:
        return False
    official = Decimal(stated[1])
    for value in re.findall(r"(?<!\d)(\d+\.\d{3})(?!\d)", quote):
        rounded = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
        if rounded == official:
            return True
    return False


def causal_attribution_supported(statement: str, quote: str) -> bool:
    """Do not assign precursor effects to a later named event from one quote."""
    starts_effect = ("开始" in statement and
                     any(term in statement for term in ("导致", "造成", "带来", "引发")))
    precursor = re.search(
        r"predecessor|precursor|slow-moving front|stalled front|先行|先前|前期|前置天气",
        quote.casefold())
    return not (starts_effect and precursor)


def explicit_detail_supported(statement: str, quote: str) -> bool:
    """A quote must carry stated years and specific occupational qualifiers."""
    normalized_quote = unicodedata.normalize("NFKC", quote)
    for year in set(re.findall(r"(?:19|20)\d{2}(?=年)", statement)):
        reiwa_year = int(year) - 2018
        if year not in normalized_quote and not (
                reiwa_year >= 1 and re.search(rf"令和\s*0?{reiwa_year}年", normalized_quote)):
            return False
    if re.search(r"道路维护|公路维护|道路维修|公路维修", statement) and not re.search(
            r"road maintenance|highway workers?|road workers?|roadwork|"
            r"道路维护|公路维护|道路维修|公路维修", quote, re.I):
        return False
    return True


def warmest_global_year(text: str) -> str | None:
    """Identify an unqualified annual global record without conflating submetrics."""
    year = re.search(r"(20\d{2})年", text)
    if (not year or not re.search(r"最热|最暖", text)
            or not re.search(r"有记录以来|自\d{4}年以来", text)
            or re.search(r"\d{1,2}月|陆地|海洋|海面|地区|国家", text)):
        return None
    return year.group(1)


def collapse_global_year_restatements(sentences: list[dict]) -> list[dict]:
    """Keep the most specific wording for a repeated annual global record."""
    output, positions = [], {}
    for sentence in sentences:
        year = warmest_global_year(sentence["text"])
        if year is None:
            output.append(sentence)
            continue
        if year not in positions:
            positions[year] = len(output)
            output.append(sentence)
            continue
        previous = output[positions[year]]
        if ("自" in sentence["text"] and "年以来" in sentence["text"]
                and not ("自" in previous["text"] and "年以来" in previous["text"])):
            output[positions[year]] = sentence
    return output


def canonical_source_quote(source_text: str, quote: str) -> str | None:
    """Restore source casing when a model changes only the excerpt's case."""
    if quote in source_text:
        return quote
    folded_source, folded_quote = source_text.casefold(), quote.casefold()
    if len(folded_source) != len(source_text) or len(folded_quote) != len(quote):
        return None
    start = folded_source.find(folded_quote)
    if start < 0:
        return None
    canonical = source_text[start:start + len(quote)]
    return canonical if canonical.casefold() == folded_quote else None


def saved_source_quote(source: dict, quote: str) -> str | None:
    """Find an exact excerpt in the bounded view or original saved passages."""
    canonical = canonical_source_quote(source["text"], quote)
    if canonical is not None:
        return canonical
    for passage in source.get("passages", []):
        canonical = canonical_source_quote(passage["text"], quote)
        if canonical is not None:
            return canonical
    return None


def validated_finding(claim: dict, source: dict, finding: dict) -> dict | None:
    if not isinstance(finding, dict):
        return None
    quote_text, origin, stance = (finding.get(key) for key in ("quote", "origin", "stance"))
    canonical_quote = (saved_source_quote(source, quote_text)
                       if isinstance(quote_text, str) else None)
    if (stance not in ("supports", "contradicts")
            or not isinstance(origin, str) or not origin.strip()
            or not isinstance(quote_text, str) or len(quote_text.strip()) < 4
            or canonical_quote is None
            or not causal_attribution_supported(claim["fact"], quote_text)
            or not explicit_quote_scope_supported(claim["fact"], quote_text)
            or not explicit_detail_supported(claim["fact"], quote_text)
            or (stance == "contradicts" and not contradiction_scope_compatible(claim["fact"], quote_text))
            or not stage_supported(claim["fact"], quote_text, source)
              or not record_scope_supported(claim["fact"], quote_text)
              or not tennis_set_scope_supported(claim["fact"], quote_text)):
        return None
    reporter = str(source.get("author") or "").strip()
    publisher_host = str(source.get("publisher") or "").casefold().removeprefix("www.")
    publisher_label = publisher_host.split(".", 1)[0]
    origin_key = re.sub(r"[^a-z0-9]", "", origin.casefold())
    publisher_key = re.sub(r"[^a-z0-9]", "", publisher_label)
    # A syndicating site's masthead is not the original wire byline. Keep an
    # explicitly named observing agency (for example JMA) when it differs.
    if reporter.casefold() in {"associated press", "the associated press", "reuters",
                               "agence france-presse", "afp"} and origin_key == publisher_key:
        origin = reporter
    return {"source_id": source["id"], "quote": canonical_quote,
            "stance": stance, "origin": origin.strip()}


def batch_source_evidence(source: dict, claims: list[dict], batch_size: int = 4) -> None:
    """Ask for several claim-to-passage matches in one bounded model call."""
    source_context = {k: v for k, v in source.items() if k not in {"id", "passages"}}
    for offset in range(0, len(claims), batch_size):
        batch = claims[offset:offset + batch_size]
        findings = model_json(
            "For each numbered Chinese claim, inspect ONLY this article. Return at most one "
            "exact continuous quotation in the article's original language if it directly "
            "supports or explicitly contradicts the WHOLE claim. Omit unrelated or partial "
            "matches. Keep dates, measures, units, baselines and event stages distinct. "
            "For origin, name the original observing organization or reporter; a reprint "
            "must name the original cited source. Return only JSON "
            '{"evidence":[{"id":"C1","quote":"exact excerpt","stance":"supports|contradicts","origin":"name"}]}.',
            {"source": source_context, "claims": [
                {"id": f"C{index}", "fact": claim["fact"]}
                for index, claim in enumerate(batch, 1)]})
        items = findings.get("evidence", [])
        if not isinstance(items, list):
            continue
        accepted = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            identifier = item.get("id")
            if not isinstance(identifier, str) or not re.fullmatch(r"C[1-9]\d*", identifier):
                continue
            index = int(identifier[1:]) - 1
            if index < 0 or index >= len(batch) or index in accepted:
                continue
            evidence = validated_finding(batch[index], source, item)
            if evidence is not None:
                batch[index]["evidence"].append(evidence)
                accepted.add(index)


def retry_missing_second_source(claims: list[dict], sources: list[dict], limit: int = 8) -> None:
    """Recheck likely missed corroboration with a few original passages.

    Broad article batches can overlook a late match detail. The model can only
    select a quote from the saved source text; normal evidence validation still
    decides whether the quotation actually supports the whole claim.
    """
    stopwords = {"about", "after", "again", "against", "before", "first", "from",
                 "have", "into", "more", "over", "that", "their", "there", "these",
                 "this", "those", "through", "with", "would"}
    calls = 0
    targeted_calls = 0
    # Under a fixed model-call budget, check claims without precise measurements
    # first. Independently reported measurements often differ by baseline or
    # method, whereas a shared outcome can still have a second exact quote.
    prioritized = sorted(claims, key=lambda claim: bool(re.search(
        r"\d+(?:[.,]\d+)?\s*(?:°\s*[CF]|[％%])|\d+[.,]\d+", claim["fact"])))
    for claim in prioritized:
        supporting = [item for item in claim["evidence"] if item["stance"] == "supports"]
        if len({item["source_id"] for item in supporting}) != 1:
            continue
        anchor = max(supporting, key=lambda item: len(item["quote"]))["quote"]
        tokens = {token for token in re.findall(r"[a-z0-9]+", anchor.casefold())
                  if len(token) >= 4 and token not in stopwords}
        dimensions = {term for term in ("land", "ocean")
                      if re.search(rf"\b{term}\b", anchor, re.I)
                      and ((term == "land" and "陆地" in claim["fact"])
                           or (term == "ocean" and "海洋" in claim["fact"]))}
        if len(tokens) < 2:
            continue
        for source in sources:
            if source["id"] == supporting[0]["source_id"]:
                continue
            if calls >= limit:
                return
            passages = [item["text"] for item in source.get("passages", [])]
            ranked = sorted(passages, key=lambda passage: (
                -sum(bool(re.search(rf"\b{term}\b", passage, re.I)) for term in dimensions),
                -len(tokens & set(re.findall(r"[a-z0-9]+", passage.casefold()))),
                len(passage)))
            candidates = [passage for passage in ranked[:6] if
                          len(tokens & set(re.findall(r"[a-z0-9]+", passage.casefold()))) >= 2]
            if not candidates:
                record("evidence_retry", "no_candidate", count=1)
                continue
            calls += 1
            try:
                finding = model_json(
                    "Check whether any supplied original passage directly supports the WHOLE "
                    "Chinese claim. Select one exact continuous quote from a passage, in its "
                    "original language. Do not combine passages, infer missing details or cite "
                    "a partial match. Name the original reporter or observing organization. "
                    'Return JSON {"evidence": [{"quote": "exact text", "stance": "supports", '
                    '"origin": "organization"}]} or {"evidence": []} if unsupported.',
                    {"claim": claim["fact"], "anchor_quote": anchor,
                     "source": {"url": source["url"], "publisher": source.get("publisher"),
                                "passages": candidates}},
                )
            except ValueError:
                # This pass is optional: retain the initial ledger if a local
                # model produces malformed JSON for an individual retry.
                record("evidence_retry", "invalid_model_json", count=1)
                continue
            accepted = False
            for item in finding.get("evidence", []) if isinstance(finding, dict) else []:
                # The model may return only the conclusion sentence although
                # the year or subject is stated earlier in the same paragraph.
                # Restore the immutable paragraph before scope validation.
                quote = item.get("quote") if isinstance(item, dict) else None
                passage = next((text for text in candidates
                                if isinstance(quote, str) and len(quote) >= 20
                                and quote in text and len(text) <= 2000), None)
                candidate = {**item, "quote": passage} if passage else item
                evidence = validated_finding(claim, source, candidate)
                if evidence is not None and evidence["stance"] == "supports":
                    claim["evidence"].append(evidence)
                    accepted = True
                    break
            if not accepted and targeted_calls < 2:
                # Retry one exact candidate paragraph in isolation. A broad
                # matcher may miss a relevant late passage; the second model
                # must also identify the original observer so independent
                # publisher checks do not mistake a reprint for a new source.
                year = re.search(r"\b(?:19|20)\d{2}年", claim["fact"])
                metric_record = ("陆地" in claim["fact"] or "海洋" in claim["fact"])
                metric_record &= bool(re.search(r"最热|最高|纪录|记录", claim["fact"]))
                metric_record &= not bool(re.search(r"\d+[.,]\d+", claim["fact"]))
                focused = next((passage for passage in candidates
                                if year and metric_record and year[0][:-1] in passage
                                and len(passage) <= 2000
                                and explicit_quote_scope_supported(claim["fact"], passage)), None)
                if focused:
                    targeted_calls += 1
                    try:
                        decision = model_json(
                            "Does this one saved paragraph directly entail the WHOLE Chinese claim? "
                            "Do not infer a record start year, measurement, or metric from elsewhere. "
                            "If supported, name the ORIGINAL observing or reporting organization, "
                            "not the reprinting website. Return only JSON "
                            '{"supported":true|false,"origin":"organization if true"}.',
                            {"claim": claim["fact"], "source_url": source["url"],
                             "publisher": source.get("publisher"), "paragraph": focused})
                    except ValueError:
                        decision = {}
                        record("evidence_retry", "invalid_targeted_json", count=1)
                    if decision.get("supported") is True and isinstance(decision.get("origin"), str):
                        evidence = validated_finding(claim, source, {
                            "quote": focused, "stance": "supports", "origin": decision["origin"]})
                        if evidence is not None:
                            claim["evidence"].append(evidence)
                            accepted = True
                            record("evidence_retry", "targeted_candidate", count=1)
            if not accepted and str(urlparse(source["url"]).hostname).endswith(".gov"):
                # On an agency's own site, a bilingual matcher can miss an
                # obvious metric record in a long paragraph. This only adds a
                # candidate quote: the independent entailment pass below can
                # still discard it. Never infer a measurement or an origin for
                # a syndicated/non-agency article this way.
                year = re.search(r"\b(?:19|20)\d{2}年", claim["fact"])
                metric_record = ("陆地" in claim["fact"] or "海洋" in claim["fact"])
                metric_record &= bool(re.search(r"最热|最高|纪录|记录", claim["fact"]))
                metric_record &= not bool(re.search(r"\d+[.,]\d+", claim["fact"]))
                if year and metric_record:
                    for passage in candidates:
                        if (year[0][:-1] in passage
                                and explicit_quote_scope_supported(claim["fact"], passage)
                                and re.search(r"warmest|hottest|highest|record", passage, re.I)):
                            evidence = validated_finding(claim, source, {
                                "quote": passage, "stance": "supports",
                                "origin": source.get("publisher") or urlparse(source["url"]).hostname})
                            if evidence is not None:
                                claim["evidence"].append(evidence)
                                accepted = True
                                record("evidence_retry", "agency_quote_candidate", count=1)
                                break
            record("evidence_retry", "accepted" if accepted else "no_valid_quote", count=1)


def extract_claims(sources: list[dict], topic: str = "", already_covered: list[str] | None = None,
                   focus_terms: set[str] | None = None) -> list[dict]:
    already_covered = already_covered or []
    model_sources = [{key: value for key, value in source.items() if key != "passages"}
                     for source in sources]
    sports_priority = ("若选题是体育决赛，先把冠军及其决赛成绩写成一条可单独核查的事实；"
                       "奖牌、纪录和国家首次夺金分别成句，不要把它们与冠军成绩合成一个断言。"
                       "起跑反应时间等次要指标只能排在核心赛果之后。"
                       if choose_skill(topic) == "sports" else "")
    result = model_json("你是中文新闻编辑。通读资料，列出最多28个值得单独核查的中文事实句，"
        "优先各篇独立报道共同提及的时间、地点和观测。各篇资料权重相同。"
        "覆盖事件结果、事发前背景和过程中的不同阶段及关键转折。"
        "特别检查准确日期、参与者或对手、首次达成的成就以及事件后续；已有稿件可能漏掉这些事实。"
        "同一比赛结果或同一局比分只提出一次，不得用改写凑数。"
        "日期、路径和机制分别成句，避免把多个断言拼在一起。"
        "每句写明主体和动作；记者署名、电头、标题和图注标签本身不可成稿。" + sports_priority +
        '返回 {"facts":["事实句","另一事实句"]}。',
        {"topic": topic, "sources": model_sources, "already_covered": already_covered})
    core = []
    if choose_skill(topic) == "sports" and re.search(r"夺冠|摘金|赢得金牌|获得冠军", topic):
        proposal = model_json(
            "只提议选题中的冠军结果。如果至少两篇资料明确支持，写一句包含冠军姓名和决赛成绩的中文原子事实。"
            "不要合并非洲纪录、世界纪录、历史首次、其他名次或反应时间；没有共同证据返回空数组。"
            '仅返回 {"facts":["一句事实"]}。',
            {"topic": topic, "sources": [{"url": source["url"],
                                      "text": source["text"][:3500] + "\n" + source["text"][-3500:]}
                                     for source in model_sources[:3]]})
        if isinstance(proposal.get("facts"), list):
            core = [fact for fact in proposal["facts"][:1] if isinstance(fact, str)]
    common_proposals = (common_ground_proposals(sources, topic, already_covered, focus_terms)
                        if topic and len(sources) >= 2 else [])
    common = [item["fact"] for item in common_proposals]
    shared = []
    for left, right in paired_passages(sources, limit=8):
        proposal = model_json("为给定新闻主题提取最多三个具体而简短的中文事实句。只取两段报道共同明确支持的信息。"
            "同一阶段的开局比分、追平过程和最终比分是可分别核查的事实。"
            "每句只写一个动作或一个结果，写明主体；首盘破发和第二盘破发须分别提议，"
            "赛果与里程碑也须分别提议。两段都没有明确的年份、次数、轮次和原因不要补写。"
            "不要用“并”“随后”“这是”把两个结果拼成一条。不一致或无交集时返回空数组。"
            "优先选择已有选题未涵盖的日期、人物、背景、过程和后续；同义改写不能作为新事实。"
            '只返回 {"facts":["一句话"]}。', {"topic": topic, "already_covered": [*already_covered, *common, *shared],
                                        "passage_a": left, "passage_b": right})
        proposed = proposal.get("facts", [proposal.get("fact")])
        if isinstance(proposed, list):
            shared.extend(fact.strip() for fact in proposed[:3] if isinstance(fact, str) and fact.strip())
    priority_context = [fact for fact in already_covered if re.search(
        r"20\d{2}年\s*\d{1,2}月\s*\d{1,2}日|首个|首次|首位", fact)][:4]
    proposed = [*priority_context, *core, *common, *result.get("facts", []), *shared] if already_covered else [
        *core, *common, *shared, *result.get("facts", [])]
    if choose_skill(topic) == "sports" and re.search(r"夺冠|摘金|赢得金牌|获得冠军", topic):
        proposed = [atomic_champion_result(fact) for fact in proposed if isinstance(fact, str)
                    and atomic_champion_result(fact) != fact] + proposed
    if (choose_skill(topic) == "sports" and "决赛" in topic
            and re.search(r"澳网|法网|温网|美网", topic)):
        # A published article can state the winner and score without repeating
        # the year in that sentence. Verify that narrower result separately.
        yearless_results = [re.sub(r"(?:19|20)\d{2}年", "", fact)
                            for fact in proposed if isinstance(fact, str)
                            and re.search(r"(?:19|20)\d{2}年", fact)
                            and len(re.findall(r"[0-7](?:-|比|:|：)[0-7]", fact)) >= 2]
        proposed = yearless_results + proposed
    statements = unique_claim_texts(proposed, choose_skill(topic))
    claims = [{"fact": text, "key": True, "evidence": []} for text in statements]
    if not claims:
        return []
    common_by_fact = {item["fact"]: item["evidence"] for item in common_proposals}
    by_source_id = {source["id"]: source for source in sources}
    for claim in claims:
        for item in common_by_fact.get(claim["fact"], []):
            source = by_source_id.get(item["source_id"])
            finding = validated_finding(claim, source, item) if source else None
            if finding:
                claim["evidence"].append(finding)
    batch_size = int(os.environ.get("NEWS_AGENT_EVIDENCE_BATCH_SIZE", "4")) if topic else 1
    if not 1 <= batch_size <= 8:
        raise ValueError("Evidence batch size must be between 1 and 8")
    for source in sources:
        if batch_size > 1:
            batch_source_evidence(source, claims, batch_size)
            continue
        source_context = {k: v for k, v in source.items() if k not in {"id", "passages"}}
        for claim in claims:
            findings = model_json("核对给定的唯一一个事实与这一篇原文。判断完整陈述是否由原文直接支持或明确反驳。"
                "对有证据的事实给出一条原文同语言连续逐字引文，不翻译引文。跳过无关、部分支持和出处不明的项。"
                "origin 写出作出原始观测的机构名称或采访者姓名，转载填被引用的原始渠道。"
                '返回 {"evidence":[{"quote":"原文摘录","stance":"supports","origin":"原始机构"}]}，'
                '反驳写 contradicts。没有直接证据返回 {"evidence":[]}。',
                {"source": source_context, "claim": claim["fact"]})
            for finding in findings.get("evidence", []):
                evidence = validated_finding(claim, source, finding)
                if evidence is not None:
                    claim["evidence"].append(evidence)
                    break
    if topic and batch_size > 1:
        retry_missing_second_source(claims, sources)
    if choose_skill(topic) == "sports" and re.search(r"夺冠|摘金|赢得金牌|获得冠军", topic):
        core_claim = next((claim for claim in claims
                           if core_result_verified(topic, [claim["fact"]], "sports")
                           and not re.search(r"纪录|记录|首次|首位", claim["fact"])), None)
        if core_claim is not None:
            supported = {item["source_id"] for item in core_claim["evidence"]
                         if item["stance"] == "supports"}
            if len(supported) < 2:
                for source in sources:
                    if source["id"] in supported:
                        continue
                    passages = focused_claim_passages(source, core_claim["fact"])
                    if not passages:
                        continue
                    findings = model_json(
                        "只核对这一条冠军结果与所列原始段落。若完整事实有直接证据，复制一段连续逐字原文；"
                        "不要凭赛事常识补全。origin 写出原始报道机构。无直接证据返回空数组。"
                        '仅返回 {"evidence":[{"quote":"原文","stance":"supports","origin":"机构"}]}。',
                        {"claim": core_claim["fact"], "source_url": source["url"],
                         "passages": passages})
                    for finding in findings.get("evidence", []) if isinstance(findings.get("evidence"), list) else []:
                        evidence = validated_finding(core_claim, source, finding)
                        if evidence is not None:
                            core_claim["evidence"].append(evidence)
                            supported.add(source["id"])
                            break
    # Re-evaluate the proposed quotations in isolation. A copied quote about
    # the same event can be accurate yet completely irrelevant to the claim.
    pairs, seen_pairs = [], set()
    for claim in claims:
        for item in claim["evidence"]:
            key = (claim["fact"], item["source_id"], item["quote"], item["stance"])
            if key not in seen_pairs:
                pairs.append((claim, item))
                seen_pairs.add(key)
    for claim in claims:
        claim["evidence"] = []
    for offset in range(0, len(pairs), 6):
        batch = pairs[offset:offset + 6]
        verdicts = model_json("Judge textual entailment using ONLY the quoted words, independently for each pair. "
            "entails means every part of the claim follows from the quote; contradicts means the quote explicitly "
            "disagrees. Related topics, partial matches and missing details are insufficient. "
            'Return {"verdicts":[{"id":"E1","relation":"entails|contradicts|insufficient"}]}.',
            {"pairs": [{"id": f"E{i}", "claim": claim["fact"], "quote": item["quote"]}
                       for i, (claim, item) in enumerate(batch, 1)]})
        decisions = {}
        for entry in verdicts.get("verdicts", []):
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                decisions.setdefault(entry["id"], []).append(entry.get("relation"))
        for i, (claim, item) in enumerate(batch, 1):
            relation = decisions.get(f"E{i}", [])
            expected = "entails" if item["stance"] == "supports" else "contradicts"
            if relation == [expected]:
                claim["evidence"].append(item)
    return claims


def verify(claims: list[dict], sources: list[dict]) -> list[dict]:
    by_id = {s["id"]: s for s in sources}
    verified = []
    for claim in claims:
        evidence = []
        for item in claim.get("evidence", []):
            source = by_id.get(item.get("source_id"))
            quote_text = item.get("quote", "").strip()
            if (not source or len(quote_text) < 4 or saved_source_quote(source, quote_text) is None
                    or not causal_attribution_supported(claim["fact"], quote_text)
                    or not explicit_quote_scope_supported(claim["fact"], quote_text)
                    or not explicit_detail_supported(claim["fact"], quote_text)
                     or not stage_supported(claim["fact"], quote_text, source)
                      or not record_scope_supported(claim["fact"], quote_text)
                      or not tennis_set_scope_supported(claim["fact"], quote_text)
                    or (item.get("stance") == "contradicts" and not
                        contradiction_scope_compatible(claim["fact"], quote_text))):
                continue
            origin = (item.get("origin") or "").strip().casefold()
            evidence.append({"source_id": source["id"], "quote": quote_text,
                             "stance": item.get("stance"), "origin": origin})
        support_urls = {sid: source.get("url") or sid for sid, source in by_id.items()}
        conflicts = [e for e in evidence if e["stance"] == "contradicts"]
        approved = independently_supported(evidence, support_urls, claim.get("fact", "")) and not conflicts
        verified.append({"id": f"F{len(verified)+1}", "fact": claim.get("fact", ""),
                         "key": bool(claim.get("key", True)), "evidence": evidence,
                         "confidence": "high" if approved else "low",
                         "status": "verified" if approved else "conflict" if conflicts else "unverified"})
    return verified


def write_report(path: Path, topic: str, checked: str, claims: list[dict], sources: list[dict], errors: list[str]) -> None:
    by_id = {s["id"]: s for s in sources}
    lines = [f"# 核查报告：{topic}", "", f"核查截止时间：{checked}", "", "## 事实与证据", ""]
    for claim in claims:
        lines += [f"### {claim['id']} {claim['fact']}", "", f"状态：{claim['status']}；可信度：{claim['confidence']}", ""]
        for evidence in claim["evidence"]:
            source = by_id[evidence["source_id"]]
            lines.append(f"- {evidence['stance']} [{source['id']}] {source['title']} ({source['url']})；原始渠道：{evidence['origin']}；摘录：“{evidence['quote']}”")
        lines.append("")
    lines += ["## 冲突与未核实信息", ""]
    lines += [f"- {c['id']} {c['fact']}（{c['status']}）" for c in claims if c["status"] != "verified"] or ["无。"]
    lines += ["", "## 来源", ""]
    for source in sources:
        lines.append(f"- [{source['id']}] {source['title']}；{source['publisher']}；发布：{source['published'] or '未知'}；抓取：{source['retrieved']}；{source['url']}")
    if errors:
        lines += ["", "## 抓取失败", ""] + [f"- {error}" for error in errors]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def draft(topic: str, style: str, duration: int, approved: list[dict]) -> list[dict]:
    result = writer_model_json("你是客观中立的中文新闻主持人。按重要性排序，写连贯、自然、适合口播的新闻稿句子。"
        "每句话可连接一至两条相关且已核实的事实，写出结果与经过的联系；不得改变事实含义。"
        "可以加入不包含新事实的承接语，句长通常为三十五至五十五个汉字。"
        "避免每句重复事件全称，用播报顺序形成清晰叙事。"
        "仅使用给出的事实，不得添加解释、推断或新数字。"
        "同一结果有多种表述时只选信息最完整的一条；证据不足时允许短于目标时长。"
        "仅返回JSON对象 {\"sentences\":[{\"text\":\"完整一句话。\",\"fact_ids\":[\"F1\"]}]}。"
        "每分钟约180至220字；新闻稿原文将直接用于模型配音和字幕。", {"topic": topic, "style": style, "duration": duration,
                         "facts": [{"id": claim["id"], "fact": claim["fact"]} for claim in approved]})
    by_id = {claim["id"]: claim for claim in approved}
    sentences = []
    for item in result.get("sentences", []):
        ids = item.get("fact_ids", [])
        if not isinstance(ids, list) or not 1 <= len(ids) <= 2 or len(set(ids)) != len(ids) or any(i not in by_id for i in ids):
            continue
        text = item.get("text", "").strip()
        if text and len(text) <= 100:
            if len(ids) == 2 and (same_game_result(by_id[ids[0]]["fact"], by_id[ids[1]]["fact"])
                                  or same_match_result(by_id[ids[0]]["fact"], by_id[ids[1]]["fact"])):
                ids = [max(ids, key=lambda i: (
                    bool(re.search(r"大满贯|金牌|冠军", by_id[i]["fact"])), len(by_id[i]["fact"])))]
                text = by_id[ids[0]]["fact"]
            combined = "；".join(by_id[i]["fact"] for i in ids)
            if not rewrite_supported_by_fact(text, combined):
                text = combined
            source_ids = list(dict.fromkeys(e["source_id"] for i in ids for e in by_id[i]["evidence"] if e["stance"] == "supports"))
            sentence = {"text": text, "fact_id": ids[0], "source_ids": source_ids}
            if len(ids) > 1:
                sentence.update(fact_ids=ids, fallback_fact=True)
            sentences.append(sentence)
    target_chars = duration * NARRATION_CHARS_PER_SECOND
    if sum(len(sentence["text"]) for sentence in sentences) < target_chars:
        used = {i for sentence in sentences for i in sentence.get("fact_ids", [sentence["fact_id"]])}
        for claim in approved:
            if claim["id"] in used or len(claim["fact"]) > 100:
                continue
            source_ids = list(dict.fromkeys(e["source_id"] for e in claim["evidence"] if e["stance"] == "supports"))
            sentences.append({"text": claim["fact"], "fact_id": claim["id"], "source_ids": source_ids})
            if sum(len(sentence["text"]) for sentence in sentences) >= target_chars:
                break
    if sentences and sum(len(sentence["text"]) for sentence in sentences) / len(sentences) < 36:
        polished = writer_model_json("将每条已经核实的新闻事实改写成自然连贯的中文主持人口播句。"
            "每句约三十五至五十五字，保留原有数字、日期、主体和限定词。"
            "允许没有新事实的承接语，不能增加背景、原因、评价或资料中没有的细节。"
            "避免每句话重复事件全称。按输入顺序逐条返回，不要合并事实。"
            '返回 {"sentences":[{"fact_id":"F1","text":"口播句。"}]}。',
            {"topic": topic, "sentences": [{"fact_id": sentence["fact_id"], "fact": by_id[sentence["fact_id"]]["fact"],
                "current": sentence["text"]} for sentence in sentences]})
        rewrites = {item.get("fact_id"): item.get("text") for item in polished.get("sentences", [])
                    if isinstance(item, dict) and isinstance(item.get("fact_id"), str)}
        for sentence in sentences:
            if len(sentence.get("fact_ids", [sentence["fact_id"]])) > 1:
                continue
            rewrite = rewrites.get(sentence["fact_id"])
            if (isinstance(rewrite, str) and len(sentence["text"]) < len(rewrite.strip()) <= 100
                    and rewrite_supported_by_fact(rewrite, by_id[sentence["fact_id"]]["fact"])):
                sentence["text"] = rewrite.strip()
                sentence["fallback_fact"] = True
    return sentences


def same_game_result(left: str, right: str) -> bool:
    """Treat reverse descriptions of one game score as the same fact."""
    return bool(game_results(left) & game_results(right))


def game_results(text: str) -> set[tuple[str, tuple[int, int]]]:
    """Extract every stage/score pair, including two games in one narration line."""
    stages = list(re.finditer(r"首局|第([一二三四五六七])局", text))
    results = set()
    for index, stage in enumerate(stages):
        segment = text[stage.end():stages[index + 1].start() if index + 1 < len(stages) else len(text)]
        score = re.search(r"(\d{1,2})\s*[比:∶]\s*(\d{1,2})", segment)
        if not score:
            # Some reports put the result before the game: "以11比9赢下第二局".
            # Restrict the prefix to the current clause so an earlier game's
            # score cannot be accidentally assigned to this game.
            clause = re.split(r"[；。！？;.!?]", text[:stage.start()])[-1]
            score = re.search(
                r"(\d{1,2})\s*[比:∶]\s*(\d{1,2})\s*(?:赢下|拿下|输掉|丢掉|赢得|获得)(?:了|该|这)?$",
                clause,
            )
        if score:
            results.add((stage[1] or "一", tuple(sorted((int(score[1]), int(score[2]))))))
    return results


def rewrite_supported_by_fact(text: str, fact: str) -> bool:
    """Allow only short neutral bridges around the verified factual wording."""
    if not set(re.findall(r"\d+", text)).issubset(re.findall(r"\d+", fact)):
        return False
    guarded_terms = ("扳平", "追平", "领先", "赛点", "逆转", "晋级", "淘汰", "金牌",
                     "夺冠", "首次", "纪录", "大满贯", "调整状态", "连得", "半决赛", "1/4决赛", "四分之一决赛",
                     "掌控", "节奏", "锁定胜局", "闯入决赛", "关键", "压力", "反击", "突破",
                     "使得", "促使")
    if not all(term not in text or term in fact for term in guarded_terms):
        return False
    # A second model can overlook plausible sounding invented detail. Keep only
    # short, explicitly neutral connective wording outside the supplied facts.
    neutral = {"在", "的", "并", "也", "以", "和", "由", "并且", "其中", "这场", "并因此", "是"}
    clean = lambda value: re.sub(r"[\s，。；：、！？“”'\"·:∶.,;!?]", "", value)
    original, candidate = clean(fact), clean(text)
    for tag, _start, _end, left, right in SequenceMatcher(None, original, candidate, autojunk=False).get_opcodes():
        if tag in {"insert", "replace"}:
            added = candidate[left:right]
            if added and added not in neutral:
                return False
    return True


def without_restatements(sentences: list[dict]) -> list[dict]:
    """Keep one narration sentence per event outcome."""
    pairs = [(index, other) for index in range(len(sentences)) for other in range(index + 1, len(sentences))]
    repeated = set()
    for offset in range(0, len(pairs), 6):
        batch = pairs[offset:offset + 6]
        verdicts = model_json("Compare the central news outcome in each pair of Chinese narration sentences. "
            "Answer same if both report the same result, even when one adds its date, venue, opponent, medal, "
            "or a restatement of the total score. For example '甲4比1战胜乙' and "
            "'甲在8月4日4比1战胜乙并夺金' report the same result. "
            "Answer different for separate game scores, separate stages, distinct events or new developments. "
            "A career milestone such as a Grand Slam is a separate fact from winning its deciding match. "
            'Return {"pairs":[{"id":"P1","relation":"same|different","keep":"first|second"}]}. '
            "When same, keep the more complete sentence that is already independently verified.",
            {"pairs": [{"id": f"P{number}", "first": sentences[index]["text"], "second": sentences[other]["text"]}
                       for number, (index, other) in enumerate(batch, 1)]})
        relations = {}
        entries = verdicts.get("pairs")
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                relations.setdefault(entry["id"], entry.get("relation"))
        # An unreadable verdict keeps both sentences; dropping a fact is the costlier mistake.
        for number, (index, other) in enumerate(batch, 1):
            verdict = next((entry for entry in entries if isinstance(entry, dict) and entry.get("id") == f"P{number}"), {})
            milestone_terms = ("大满贯", "世界纪录", "历史纪录", "1/4决赛", "半决赛",
                               "首局", "第一局", "第二局", "第三局", "第四局", "第五局")
            different_milestones = any((term in sentences[index]["text"]) != (term in sentences[other]["text"])
                                       for term in milestone_terms)
            if (index not in repeated and other not in repeated and not different_milestones
                    and verdict.get("relation") == "same"):
                repeated.add(index if verdict.get("keep") == "second" else other)
    return [sentence for index, sentence in enumerate(sentences) if index not in repeated]


def check_script(sentences: list[dict], approved: list[dict], target_chars: int = 0) -> list[dict]:
    if not sentences:
        return []
    facts = {item["id"]: item["fact"] for item in approved}
    def basis(sentence):
        return "；".join(facts[i] for i in sentence.get("fact_ids", [sentence["fact_id"]]))
    result = model_json("你是新闻事实核查员。逐句判断是否严格由指定事实支持，包括数字、日期和限定词。"
        "不包含新增事实的播报承接语可以接受，任何额外的可核查断言都必须判为false。"
        "只返回JSON对象 {\"decisions\":[{\"index\":0,\"supported\":true}]}。"
        "只要有额外断言就判为false。", {"sentences": [{"index": i, "text": s["text"],
        "fact": basis(s)} for i, s in enumerate(sentences)]})
    accepted = {item.get("index") for item in result.get("decisions", []) if item.get("supported") is True}
    accepted = {index for index in accepted if isinstance(index, int) and 0 <= index < len(sentences)
                and rewrite_supported_by_fact(sentences[index]["text"], basis(sentences[index]))}
    accepted.update(index for index, sentence in enumerate(sentences)
                    if sentence["text"].strip("。！？ ") == basis(sentence).strip("。！？ "))
    checked = []
    for index, sentence in enumerate(sentences):
        if index in accepted:
            checked.append(sentence)
        elif sentence.get("fallback_fact"):
            checked.append({**sentence, "text": basis(sentence)})
    if len(checked) < 2:
        return checked
    edited = model_json("从通过核查的稿句中选择播报顺序。相同事件的结果即使措辞不同也只播一次，保留其中"
        "信息最完整的一句。保留其他有新事实的句子。先播最重要结果，再播背景、按时间顺序的经过，"
        "最后播意义或后续影响。比赛的前几轮要放在决赛逐局过程之前。"
        '仅返回 {"order":["S1","S3"]}，不得改写稿句。', {
        "sentences": {f"S{i}": sentence["text"] for i, sentence in enumerate(checked, 1)}})
    by_id = {f"S{i}": sentence for i, sentence in enumerate(checked, 1)}
    order = edited.get("order")
    if not isinstance(order, list) or not order or any(not isinstance(i, str) or i not in by_id for i in order):
        return finish_script(without_restatements(checked), approved, target_chars)
    selected = list(dict.fromkeys(order))
    selected.extend(key for key in by_id if key not in selected)
    return finish_script(without_restatements([by_id[key] for key in selected]), approved, target_chars)


def finish_script(sentences: list[dict], approved: list[dict], target_chars: int) -> list[dict]:
    sentences = trim_redundant_claims(sentences, approved)
    sentences = retain_key_outcome(sentences, approved)
    sentences = collapse_repeated_awards(sentences)
    sentences = add_uncovered_facts(sentences, approved, target_chars)
    sentences = collapse_repeated_podium_claims(sentences, approved)
    sentences = collapse_repeated_awards(sentences)
    sentences = retain_key_context(sentences, approved)
    sentences = retain_earlier_round(sentences, approved)
    return lead_with_result(collapse_contained_sentences(collapse_duplicate_world_records(
        collapse_global_year_restatements(collapse_repeated_games(sentences)))))


def collapse_contained_sentences(sentences: list[dict]) -> list[dict]:
    """Keep the fuller of two sentences when one only adds an attributed qualifier."""
    content = [sentence["text"].strip().rstrip("。！？") for sentence in sentences]
    return [sentence for index, sentence in enumerate(sentences)
            if not any(index != other and len(text) > len(content[index])
                       and content[index] in text for other, text in enumerate(content))]


def collapse_repeated_podium_claims(sentences: list[dict], approved: list[dict]) -> list[dict]:
    """Drop a standalone medal line already covered by a checked composite line."""
    by_id = {claim["id"]: claim for claim in approved}
    keys = []
    for sentence in sentences:
        ids = sentence.get("fact_ids", [sentence["fact_id"]])
        keys.append({distinct_fact_key(by_id[i]["fact"], "sports") for i in ids if i in by_id})
    selected, covered = set(), set()
    for index in sorted(range(len(sentences)), key=lambda i: (-len(keys[i]), i)):
        podium_only = keys[index] and all(key.startswith("podium:") for key in keys[index])
        if podium_only and keys[index] <= covered:
            continue
        selected.add(index)
        covered.update(key for key in keys[index] if key.startswith("podium:"))
    return [sentence for index, sentence in enumerate(sentences) if index in selected]


def collapse_duplicate_world_records(sentences: list[dict]) -> list[dict]:
    """Avoid reading the same measured record repeatedly in one report."""
    groups: dict[str, list[int]] = {}
    for index, sentence in enumerate(sentences):
        text = sentence["text"]
        if "世界纪录" not in text or re.search(r"第[一二三四五六七八九十\d]+次|此前|原纪录", text):
            continue
        for value in set(re.findall(r"(?<!\d)\d+\.\d+(?!\d)", text)):
            groups.setdefault(value, []).append(index)
    remove: set[int] = set()
    for indexes in groups.values():
        if len(indexes) < 2:
            continue
        best = max(indexes, key=lambda i: (bool(re.search(r"金牌|夺金", sentences[i]["text"])),
                                           len(sentences[i]["text"])))
        remove.update(index for index in indexes if index != best)
    return [sentence for index, sentence in enumerate(sentences) if index not in remove]


def retain_key_context(sentences: list[dict], approved: list[dict]) -> list[dict]:
    """Preserve a corroborated event date and first-time milestone in the narration."""
    patterns = (r"20\d{2}年\s*\d{1,2}月\s*\d{1,2}日", r"首个|首次|首位")
    position = min(1, len(sentences))
    for pattern in patterns:
        if any(re.search(pattern, sentence["text"]) for sentence in sentences):
            continue
        candidates = [claim for claim in approved if claim.get("evidence")
                      and re.search(pattern, claim["fact"])]
        if not candidates:
            continue
        claim = max(candidates, key=lambda item: len(item["fact"]))
        sources = list(dict.fromkeys(item["source_id"] for item in claim["evidence"]
                                     if item["stance"] == "supports"))
        sentences.insert(position, {"text": claim["fact"], "fact_id": claim["id"],
                                    "source_ids": sources})
        position += 1
    return sentences


def trim_redundant_claims(sentences: list[dict], approved: list[dict]) -> list[dict]:
    """Remove a repeated fact from a composite line while keeping its new fact."""
    by_id = {claim["id"]: claim for claim in approved}
    seen_scores: set[tuple[str, tuple[int, int]]] = set()
    output = []
    for sentence in sentences:
        ids = sentence.get("fact_ids", [sentence["fact_id"]])
        kept = []
        for claim_id in ids:
            fact = by_id[claim_id]["fact"]
            # Prefer a checked composite fact over a shorter fact it contains.
            # Otherwise "won 4-1 and took gold" collapses to "won 4-1"
            # and the gold medal is awkwardly reintroduced in another line.
            if any(fact in by_id[other]["fact"] and len(by_id[other]["fact"]) > len(fact)
                   for other in ids if other != claim_id):
                continue
            scores = game_results(fact)
            process = bool(re.search(r"平后|领先后|连得|暂停|反手|正手|追至", fact))
            if scores and scores <= seen_scores and not process:
                continue
            kept.append(claim_id)
            seen_scores.update(scores)
        if not kept:
            continue
        if kept == ids:
            output.append(sentence)
            continue
        sources = list(dict.fromkeys(e["source_id"] for i in kept for e in by_id[i]["evidence"]
                                     if e["stance"] == "supports"))
        revised = {"text": "；".join(by_id[i]["fact"] for i in kept), "fact_id": kept[0],
                   "source_ids": sources}
        if len(kept) > 1:
            revised["fact_ids"] = kept
        output.append(revised)
    return output


def collapse_repeated_games(sentences: list[dict]) -> list[dict]:
    """Drop a plain score restatement already covered by an earlier sentence."""
    seen, output = set(), []
    for sentence in sentences:
        scores = game_results(sentence["text"])
        has_process_detail = bool(re.search(r"平后|领先后|连得|暂停|反手|正手|追至", sentence["text"]))
        if scores and scores <= seen and not has_process_detail:
            continue
        output.append(sentence)
        seen.update(scores)
    return output


def collapse_repeated_awards(sentences: list[dict]) -> list[dict]:
    """Keep the most informative mention of one athlete's medal and milestone."""
    selected = set(range(len(sentences)))
    for term in ("金牌", "大满贯"):
        groups = {}
        for index, sentence in enumerate(sentences):
            text = sentence["text"]
            if term not in text:
                continue
            athlete = re.search(r"[\u3400-\u9fff]{2,4}(?=在|以|赢得|获得|实现|完成)", text)
            if athlete:
                groups.setdefault(athlete[0], []).append(index)
        for indexes in groups.values():
            if len(indexes) < 2:
                continue
            best = max(indexes, key=lambda i: (bool(re.search(r"第\d+位|\d+\s*[比:∶]\s*\d+", sentences[i]["text"])),
                                               len(sentences[i]["text"])))
            selected.difference_update(i for i in indexes if i != best)
    return [sentence for i, sentence in enumerate(sentences) if i in selected]


def retain_earlier_round(sentences: list[dict], approved: list[dict]) -> list[dict]:
    """Preserve a verified preceding round as context for a multi-game final recap."""
    if sum(bool(re.search(r"第[一二三四五六七]局|首局", s["text"])) for s in sentences) < 2:
        return sentences
    if any(re.search(r"1/4决赛|四分之一决赛", s["text"]) for s in sentences):
        return sentences
    for claim in approved:
        if re.search(r"1/4决赛|四分之一决赛", claim["fact"]) and claim.get("evidence"):
            sources = list(dict.fromkeys(e["source_id"] for e in claim["evidence"] if e["stance"] == "supports"))
            return [*sentences, {"text": claim["fact"], "fact_id": claim["id"], "source_ids": sources}]
    return sentences


def add_uncovered_facts(sentences: list[dict], approved: list[dict], target_chars: int) -> list[dict]:
    """Fill a short script only with independently verified, genuinely new facts."""
    if target_chars <= 0 or sum(len(s["text"]) for s in sentences) >= target_chars:
        return sentences
    used = {i for sentence in sentences for i in sentence.get("fact_ids", [sentence["fact_id"]])}
    candidates = [claim for claim in approved if claim["id"] not in used and claim.get("evidence")]
    if not candidates:
        return sentences
    verdict = model_json("逐条判断候选事实相对于已播报稿件是否增加可单独核查的新信息。"
        "同一人击败同一对手、同一局比分的换说法，即使增加年份或赛事全称也判false。"
        "比赛胜利和所获奖牌可分别报道；具体一分如何赢得属于新细节，即使该局最终比分已经播报，也判true。"
        "只按事实含义判断，不要为了凑时长保留重复项。"
        '只返回 {"new_ids":["F1"]}；不改写事实。',
        {"script": [s["text"] for s in sentences],
         "candidates": [{"id": c["id"], "fact": c["fact"]} for c in candidates]})
    novel = {item for item in verdict.get("new_ids", []) if isinstance(item, str)} if isinstance(verdict.get("new_ids"), list) else set()
    for claim in candidates:
        if claim["id"] not in novel:
            continue
        if any(same_game_result(claim["fact"], sentence["text"])
               or same_match_result(claim["fact"], sentence["text"]) for sentence in sentences):
            continue
        source_ids = list(dict.fromkeys(e["source_id"] for e in claim["evidence"] if e["stance"] == "supports"))
        sentences.append({"text": claim["fact"], "fact_id": claim["id"], "source_ids": source_ids})
        if sum(len(s["text"]) for s in sentences) >= target_chars:
            break
    return sentences


def same_match_result(left: str, right: str) -> bool:
    """Catch another wording of the same overall win, without dropping point details."""
    if any(re.search(r"1/4决赛|四分之一决赛|半决赛|16强|32强|第[一二三四五六七]局|首局", text)
           for text in (left, right)):
        return False
    if not all(re.search(r"击败|战胜", text) for text in (left, right)):
        return False
    if not any(re.search(r"[4-9]\s*[比:∶]\s*[0-3]", text) for text in (left, right)):
        return False
    bigrams = lambda text: set(re.findall(r"(?=([\u3400-\u9fff]{2}))", text))
    a, b = bigrams(left), bigrams(right)
    return bool(a and b and len(a & b) / len(a | b) >= 0.2)


def retain_key_outcome(sentences: list[dict], approved: list[dict]) -> list[dict]:
    """Restore a verified final score if model ordering/deduplication omitted it."""
    if any(re.search(r"[4-9]\s*[比:∶]\s*[0-3]", s["text"])
           and re.search(r"战胜|击败|夺冠", s["text"])
           and not re.search(r"1/4决赛|四分之一决赛|半决赛|16强赛|32强赛", s["text"]) for s in sentences):
        return sentences
    used = {i for sentence in sentences for i in sentence.get("fact_ids", [sentence["fact_id"]])}
    candidates = [claim for claim in approved if claim["id"] not in used and claim.get("evidence")
                  and re.search(r"[4-9]\s*[比:∶]\s*[0-3]", claim["fact"])
                  and re.search(r"战胜|击败|夺冠", claim["fact"])
                  and not re.search(r"1/4决赛|四分之一决赛|半决赛|16强赛|32强赛|第[一二三四五六七]局|首局",
                                    claim["fact"])]
    if candidates:
        claim = max(candidates, key=lambda item: (
            bool(re.search(r"金牌|冠军", item["fact"])), len(item["fact"])))
        sources = list(dict.fromkeys(e["source_id"] for e in claim["evidence"] if e["stance"] == "supports"))
        return [{"text": claim["fact"], "fact_id": claim["id"], "source_ids": sources}, *sentences]
    return sentences


def lead_with_result(sentences: list[dict]) -> list[dict]:
    """Put a clearly identified final match outcome before its round-by-round recap."""
    if sum(bool(re.search(r"第[一二三四五六七]局|首局", s["text"])) for s in sentences) >= 2:
        games = {"首": 1, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}
        def rank(sentence):
            text = sentence["text"]
            if (re.search(r"[4-9]\s*[比:∶]\s*[0-3]", text) and re.search(r"战胜|击败|夺冠", text)
                    and not re.search(r"1/4决赛|四分之一决赛|半决赛|第[一二三四五六七]局|首局", text)):
                return (0, 0)
            if re.search(r"20\d{2}年\s*\d{1,2}月\s*\d{1,2}日", text):
                return (1, 0)
            if re.search(r"大满贯|全满贯|金牌|冠军", text):
                return (2, 0)
            if "1/4决赛" in text or "四分之一决赛" in text or "半决赛" in text:
                return (3, 0)
            game = re.search(r"第([一二三四五六七])局|首局", text)
            if game:
                phase = 0 if re.search(r"领先后|追至|平后", text) else 1 if "暂停后" in text else 2
                return (3 + games[game[1] or "首"], phase)
            return (11, 0)
        return sorted(sentences, key=rank)
    for index, sentence in enumerate(sentences):
        text = sentence["text"]
        if (re.search(r"[4-9]\s*[比:∶]\s*[0-3]", text) and re.search(r"战胜|击败|夺冠", text)
                and not re.search(r"1/4决赛|四分之一决赛|半决赛|第[一二三四五六七]局|首局", text)):
            return [sentence, *sentences[:index], *sentences[index + 1:]]
    return sentences


def write_script(path: Path, topic: str, checked: str, sentences: list[dict], sources: list[dict]) -> None:
    lines = [f"# {topic}", "", f"核查截止时间：{checked}", ""]
    for sentence in sentences:
        lines.append(f"{sentence['text']} [{', '.join(sentence['source_ids'])}]")
    lines += ["", "## 来源", ""]
    lines += [f"- [{s['id']}] {s['title']}，{s['url']}" for s in sources]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def run(args: argparse.Namespace) -> int:
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    checked = now()
    urls = list(args.url or [])
    if args.topic:
        urls += discover(args.topic)
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
        urls += re.findall(r"https?://[^\s)]+", text)
    sources, errors, seen = [], [], set()
    for url in urls:
        try:
            source = read_source(url, len(sources) + 1)
            if source["url"] not in seen:
                sources.append(source)
                seen.add(source["url"])
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"{url}: {exc}")
    if args.file:
        sources.append({"id": f"S{len(sources)+1}", "title": Path(args.file).name,
                        "publisher": "用户提供资料", "url": str(Path(args.file).resolve()),
                        "published": "", "retrieved": checked, "text": text[:12000]})
    topic = args.topic or (sources[0]["title"] if sources else "用户提供的资料")
    claims = verify(extract_claims(sources), sources) if sources else []
    (out / "evidence.json").write_text(json.dumps({"checked": checked, "sources": sources, "claims": claims}, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(out / "verification.md", topic, checked, claims, sources, errors)
    approved = [c for c in claims if c["status"] == "verified"]
    if not approved:
        print("证据不足，已生成核查报告。", file=sys.stderr)
        return 2
    sentences = check_script(draft(topic, args.style, args.duration, approved), approved,
                             round(args.duration * NARRATION_CHARS_PER_SECOND))
    if not sentences:
        print("没有可追溯的稿件句子，已生成核查报告。", file=sys.stderr)
        return 2
    write_script(out / "script.md", topic, checked, sentences, sources)
    from .video import render
    render(out, topic, checked, sentences, sources, args.duration, args.voice)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="生成带证据的新闻视频")
    parser.add_argument("topic", nargs="?")
    parser.add_argument("--url", action="append")
    parser.add_argument("--file")
    parser.add_argument("--duration", type=int, default=90)
    parser.add_argument("--style", choices=["flash", "analysis"], default="flash")
    parser.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    parser.add_argument("--output", default="output/news")
    args = parser.parse_args()
    if not (args.topic or args.url or args.file) or not 60 <= args.duration <= 180:
        parser.error("提供主题、--url 或 --file，时长须在 60–180 秒之间")
    try:
        return run(args)
    except (requests.RequestException, OSError, RuntimeError, ValueError, KeyError) as exc:
        print(f"生成失败：{exc}", file=sys.stderr)
        return 1

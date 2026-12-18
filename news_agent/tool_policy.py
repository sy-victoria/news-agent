"""Constrain research URL fetches to user supplied or search returned leads."""

from __future__ import annotations

import threading
import re
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urldefrag, urlsplit, urlunsplit


class SourceLeads:
    def __init__(self, journal: Path | None = None):
        self.allowed: set[str] = set()
        self.lock = threading.Lock()
        self.journal = journal

    def add(self, urls) -> None:
        with self.lock:
            for url in urls:
                normalized = normalized_url(url)
                if normalized:
                    self.allowed.add(normalized)
            if len(self.allowed) > 500:
                raise ValueError("Research has too many source leads")
            if self.journal:
                temporary = self.journal.with_suffix(self.journal.suffix + ".tmp")
                temporary.write_text(json.dumps(sorted(self.allowed), ensure_ascii=False), encoding="utf-8")
                os.replace(temporary, self.journal)

    def contains(self, url: str) -> bool:
        normalized = normalized_url(url)
        with self.lock:
            return normalized in self.allowed


_source_leads: ContextVar[SourceLeads | None] = ContextVar("news_source_leads", default=None)


def normalized_url(url: str) -> str | None:
    if not isinstance(url, str) or len(url) > 4096 or any(character.isspace() for character in url):
        return None
    try:
        split = urlsplit(urldefrag(url)[0])
        if split.scheme.lower() not in {"http", "https"} or not split.hostname or split.username or split.password:
            return None
        hostname = split.hostname.lower()
        host = f"[{hostname}]" if ":" in hostname else hostname
        if split.port:
            host += f":{split.port}"
        return urlunsplit((split.scheme.lower(), host, split.path or "/", split.query, ""))
    except ValueError:
        return None


@contextmanager
def source_lead_policy(initial_urls=(), *, journal: Path | None = None, resume: bool = False):
    journal = Path(journal) if journal else None
    if resume and (journal is None or not journal.is_file()):
        raise ValueError("Cannot resume without saved source leads")
    saved = json.loads(journal.read_text(encoding="utf-8")) if resume else []
    if not isinstance(saved, list) or any(not isinstance(url, str) for url in saved):
        raise ValueError("Invalid saved source leads")
    if journal:
        journal.parent.mkdir(parents=True, exist_ok=True)
    leads = SourceLeads(journal)
    leads.add(saved)
    if resume:
        if any(not leads.contains(url) for url in initial_urls):
            raise ValueError("Supplied source leads changed; cannot resume checkpoint")
    else:
        leads.add(initial_urls)
    token = _source_leads.set(leads)
    try:
        yield leads
    finally:
        _source_leads.reset(token)


def register_source_leads(urls) -> None:
    leads = _source_leads.get()
    if leads is not None:
        leads.add(urls)


def require_source_lead(url: str) -> None:
    leads = _source_leads.get()
    if leads is not None and not leads.contains(url):
        raise ValueError("Research capture URL was not returned by search or supplied by the user")


def validate_search_query(query: str) -> str:
    """Keep outbound discovery queries short and free of obvious payloads.

    This is a guard on tool arguments, not a substitute for treating source text
    as untrusted. The search provider receives every accepted query.
    """
    if not isinstance(query, str):
        raise ValueError("Search query must be text")
    query = query.strip()
    if not query or len(query) > 240 or any(ord(char) < 32 for char in query):
        raise ValueError("Search query is empty, too long, or contains control characters")
    if re.search(r"(?:https?://|www\.|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b)", query, re.I):
        raise ValueError("Search query contains a URL or email address")
    if re.search(r"(?:%[0-9a-fA-F]{2}){3,}|[A-Za-z0-9_+/=-]{48,}", query):
        raise ValueError("Search query contains an encoded or opaque payload")
    return query

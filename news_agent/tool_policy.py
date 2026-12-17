"""Constrain research URL fetches to user supplied or search returned leads."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urldefrag, urlsplit, urlunsplit


class SourceLeads:
    def __init__(self):
        self.allowed: set[str] = set()
        self.lock = threading.Lock()

    def add(self, urls) -> None:
        with self.lock:
            for url in urls:
                normalized = normalized_url(url)
                if normalized:
                    self.allowed.add(normalized)
            if len(self.allowed) > 500:
                raise ValueError("Research has too many source leads")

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
def source_lead_policy(initial_urls=()):
    leads = SourceLeads()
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

"""Conservative, whole-line article UI filter shared by capture and reprocessing."""

from __future__ import annotations

import re


UI_LINE_PATTERNS = (
    re.compile(r"[-•]?\s*Bookmark", re.I),
    re.compile(r"[-•]?\s*Comments(?:Go to comments)?", re.I),
    re.compile(r"Join our commenting forum", re.I),
    re.compile(r"Join thought-provoking conversations, follow other Independent readers and see their replies", re.I),
    re.compile(r"ACCESS TO DATA(?:\s*\([^)]*\))?(?:\s*\|\s*ACCESS TO DATA(?:\s*\([^)]*\))?)?\s*\|\s*DOWNLOAD IMAGE", re.I),
    re.compile(r"(?:1 min read|Share|Details|Last Updated)", re.I),
)


def is_page_ui_line(text: str) -> bool:
    return any(pattern.fullmatch(text.strip()) for pattern in UI_LINE_PATTERNS)


def clean_article_paragraphs(paragraphs: list[dict]) -> tuple[list[dict], list[str]]:
    """Remove only whole, exact UI lines; keep article passage IDs stable."""
    kept, removed = [], []
    for paragraph in paragraphs:
        if is_page_ui_line(paragraph["text"]):
            removed.append(paragraph["id"])
        else:
            kept.append(paragraph)
    return kept, removed

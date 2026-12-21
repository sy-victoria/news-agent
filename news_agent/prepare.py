"""Turn saved Open Deep Research captures into a reviewable episode draft."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

from .app import NARRATION_CHARS_PER_SECOND, check_script, draft, extract_claims, verify
from .editorial import editorial_draft
from .episode import EpisodeStore
from .research_tools import validate_pdf_capture


MAX_SOURCE_CONTEXT_CHARS = 12000
MAX_CONTEXT_PASSAGE_CHARS = 1000


def shared_context_terms(snapshots: list[dict]) -> set[str]:
    """Find distinctive event names repeated in independent source metadata."""
    excluded = {"about", "article", "earth", "global", "national", "news",
                "report", "reports", "science", "story", "weather", "year"}
    counts = Counter()
    for snapshot in snapshots:
        metadata = f"{snapshot.get('title', '')} {urlparse(snapshot['url']).path}"
        counts.update(set(re.findall(r"[a-z]{4,}", metadata.casefold())) - excluded)
    return {term for term, count in counts.items() if count >= 2}


def topic_focus_terms(topic: str) -> set[str]:
    """Translate explicit metric dimensions so late English passages stay visible."""
    dimensions = {"陆地": "land", "海洋": "ocean"}
    return {english for chinese, english in dimensions.items() if chinese in topic}


def model_source_text(paragraphs: list[dict], terms: set[str] | None = None) -> str:
    """Keep article lead and event passages within a bounded model context."""
    if not paragraphs:
        return ""
    # Some publishers put the whole article in one paragraph. Split only the
    # model view; source snapshots and exact evidence quotations stay intact.
    texts = ([item["text"][start:start + MAX_CONTEXT_PASSAGE_CHARS]
              for item in paragraphs
              for start in range(0, len(item["text"]), MAX_CONTEXT_PASSAGE_CHARS)]
             if terms else [item["text"] for item in paragraphs])
    if sum(len(text) + 1 for text in texts) <= MAX_SOURCE_CONTEXT_CHARS:
        return "\n".join(texts)
    chosen, used = set(), 0
    for index, text in enumerate(texts[:2]):
        if used + len(text) + 1 <= min(3500, MAX_SOURCE_CONTEXT_CHARS):
            chosen.add(index)
            used += len(text) + 1
    # Sports result pages often put the final after many heat and semi-final
    # tables. Preserve the end of a long tabular page before ranking snippets.
    table_rows = sum(text.startswith("|") and text.count("|") >= 4 for text in texts)
    if len(texts) >= 40 and table_rows >= 20:
        for index in range(max(0, len(texts) - 18), len(texts)):
            text = texts[index]
            if used + len(text) + 1 <= MAX_SOURCE_CONTEXT_CHARS:
                chosen.add(index)
                used += len(text) + 1
    ranked = sorted(range(len(texts)), key=lambda index: (
        -sum(1 for term in (terms or set())
             if re.search(rf"\b{re.escape(term)}\b", texts[index].casefold())), index))
    for index in ranked:
        if index in chosen:
            continue
        text = texts[index]
        if used + len(text) + 1 <= MAX_SOURCE_CONTEXT_CHARS:
            chosen.add(index)
            used += len(text) + 1
    if not chosen:
        return texts[0][:MAX_SOURCE_CONTEXT_CHARS]
    return "\n".join(texts[index] for index in sorted(chosen))


def prepare_episode(topic: str, capture_dir: Path, store: EpisodeStore,
                    style: str = "flash", duration: int = 90,
                    episode_id: str | None = None,
                    already_covered: list[str] | None = None,
                    writing_mode: str = "editorial",
                    reserved_revision_id: str | None = None,
                    preparation_key: str | None = None) -> tuple[str, str]:
    """Import captured passages, then write model candidates into the evidence ledger."""
    captures = []
    for path in sorted(capture_dir.glob("*.json")):
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        html_path = path.with_suffix(".html")
        if not html_path.is_file():
            raise ValueError(f"Missing saved HTML for {path.name}")
        body = html_path.read_bytes()
        if hashlib.sha256((snapshot["url"] + body.decode("utf-8")).encode("utf-8")).hexdigest()[:16] != snapshot["id"]:
            raise ValueError(f"Snapshot hash mismatch for {path.name}")
        validate_pdf_capture(snapshot, html_path)
        captures.append((snapshot, html_path, hashlib.sha256(body).hexdigest()))
    if not captures:
        raise ValueError("Research produced no saved article captures")
    context_terms = (shared_context_terms([snapshot for snapshot, _html, _digest in captures])
                     | topic_focus_terms(topic))

    if reserved_revision_id is not None:
        if episode_id is None:
            raise ValueError("Reserved revision requires an episode")
        row = store.connection.execute("SELECT episode_id FROM revision WHERE id=?",
                                       (reserved_revision_id,)).fetchone()
        if row is None or row["episode_id"] != episode_id:
            raise ValueError("Reserved revision does not belong to the episode")
        revision_id = reserved_revision_id
    elif episode_id is None:
        episode_id, revision_id = store.new_episode(topic)
    else:
        revision_id = store.new_revision(episode_id)
    research_sources = []
    source_ids = {}
    for index, (snapshot, html_path, digest) in enumerate(captures, 1):
        research_id = f"S{index}"
        ledger_id = store.add_source(episode_id, snapshot, html_path, digest,
                                     preparation_key=preparation_key)
        source_ids[research_id] = ledger_id
        research_sources.append({"id": research_id, "title": snapshot.get("title") or snapshot["url"],
                                 "publisher": snapshot.get("publisher") or "未知",
                                 "author": snapshot.get("author") or "",
                                 "url": snapshot["url"], "published": snapshot.get("published") or "",
                                 "retrieved": snapshot.get("retrieved") or "",
                                 "text": model_source_text(snapshot["paragraphs"], context_terms),
                                 "passages": snapshot["paragraphs"]})

    facts = verify(extract_claims(research_sources, topic=topic,
                                  already_covered=already_covered,
                                  focus_terms=context_terms), research_sources)
    ledger_claim_ids = {}
    for fact in facts:
        evidence = []
        seen_passages = set()
        for item in fact["evidence"]:
            snapshot = captures[int(item["source_id"][1:]) - 1][0]
            passage = next((part for part in snapshot["paragraphs"] if item["quote"] in part["text"]), None)
            if passage is None:
                continue
            key = (item["source_id"], passage["id"], item["stance"])
            if key in seen_passages:
                continue
            seen_passages.add(key)
            evidence.append({"source_id": source_ids[item["source_id"]],
                             "passage_id": passage["id"], "quote": item["quote"],
                             "stance": item["stance"], "origin": item["origin"]})
        ledger_claim_ids[fact["id"]] = store.add_claim(revision_id, fact["fact"], evidence,
                                                       "候选核查结论，待编辑复核原文与出处")

    approved = [fact for fact in facts if store.connection.execute(
        "SELECT status FROM claim WHERE id=?", (ledger_claim_ids[fact["id"]],)).fetchone()["status"] == "verified"]
    if approved:
        if writing_mode == "editorial":
            sentences, audit = editorial_draft(topic, style, duration, approved)
            revision_dir = store.root / episode_id / "revisions" / revision_id
            (revision_dir / "editorial.json").write_text(
                json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
        elif writing_mode == "legacy":
            sentences = check_script(draft(topic, style, duration, approved), approved,
                                     round(duration * NARRATION_CHARS_PER_SECOND))
        else:
            raise ValueError("Unknown writing mode")
        for position, sentence in enumerate(sentences, 1):
            store.add_sentence(revision_id, position, sentence["text"],
                               [ledger_claim_ids[i] for i in sentence.get("fact_ids", [sentence["fact_id"]])],
                               validation=sentence.get("validation"))
    return episode_id, revision_id

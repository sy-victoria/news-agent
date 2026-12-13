"""Turn saved Open Deep Research captures into a reviewable episode draft."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .app import NARRATION_CHARS_PER_SECOND, check_script, draft, extract_claims, verify
from .editorial import editorial_draft
from .episode import EpisodeStore


MAX_SOURCE_CONTEXT_CHARS = 12000


def model_source_text(paragraphs: list[dict]) -> str:
    """Bound model context while retaining whole passages and the full saved snapshot."""
    selected, used = [], 0
    for paragraph in paragraphs:
        passage = paragraph["text"]
        if used + len(passage) > MAX_SOURCE_CONTEXT_CHARS:
            break
        selected.append(passage)
        used += len(passage) + 1
    if not selected and paragraphs:
        selected.append(paragraphs[0]["text"][:MAX_SOURCE_CONTEXT_CHARS])
    return "\n".join(selected)


def prepare_episode(topic: str, capture_dir: Path, store: EpisodeStore,
                    style: str = "flash", duration: int = 90,
                    episode_id: str | None = None,
                    already_covered: list[str] | None = None,
                    writing_mode: str = "editorial") -> tuple[str, str]:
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
        captures.append((snapshot, html_path, hashlib.sha256(body).hexdigest()))
    if not captures:
        raise ValueError("Research produced no saved article captures")

    if episode_id is None:
        episode_id, revision_id = store.new_episode(topic)
    else:
        revision_id = store.new_revision(episode_id)
    research_sources = []
    source_ids = {}
    for index, (snapshot, html_path, digest) in enumerate(captures, 1):
        research_id = f"S{index}"
        ledger_id = store.add_source(episode_id, snapshot, html_path, digest)
        source_ids[research_id] = ledger_id
        research_sources.append({"id": research_id, "title": snapshot.get("title") or snapshot["url"],
                                 "publisher": snapshot.get("publisher") or "未知",
                                 "url": snapshot["url"], "published": snapshot.get("published") or "",
                                 "retrieved": snapshot.get("retrieved") or "",
                                 "text": model_source_text(snapshot["paragraphs"])})

    facts = verify(extract_claims(research_sources, topic=topic,
                                  already_covered=already_covered), research_sources)
    ledger_claim_ids = {}
    for fact in facts:
        evidence = []
        for item in fact["evidence"]:
            snapshot = captures[int(item["source_id"][1:]) - 1][0]
            passage = next((part for part in snapshot["paragraphs"] if item["quote"] in part["text"]), None)
            if passage is None:
                continue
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

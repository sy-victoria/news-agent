"""Inspect saved evidence ledgers and guard evaluation splits against reuse."""

from __future__ import annotations

import json
import hashlib
import re
import sqlite3
from collections import Counter
from pathlib import Path

from .agent_policy import choose_skill


def evidence_fingerprint(connection: sqlite3.Connection, revision_id: str) -> str:
    rows = connection.execute("""SELECT claim.statement, evidence.stance, evidence.quote,
        evidence.origin, evidence.passage_id, source.url, source.snapshot_hash
        FROM claim JOIN evidence ON evidence.claim_id=claim.id
        JOIN source ON source.id=evidence.source_id
        WHERE claim.revision_id=? AND claim.status='verified'
        ORDER BY claim.statement, source.url, evidence.passage_id, evidence.quote""",
        (revision_id,)).fetchall()
    payload = [tuple(row) for row in rows]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                     sort_keys=True).encode("utf-8")).hexdigest()


def inventory(root: Path) -> list[dict]:
    """Read existing episode databases without migrating or changing them."""
    records = []
    for database in sorted(root.rglob("episodes.sqlite3")):
        connection = sqlite3.connect(f"file:{database.resolve().as_posix()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            revisions = connection.execute("""SELECT revision.id, revision.episode_id,
                episode.topic, revision.created_at FROM revision JOIN episode
                ON episode.id=revision.episode_id ORDER BY revision.created_at""")
            for revision in revisions:
                claims = connection.execute("""SELECT id, status FROM claim
                    WHERE revision_id=?""", (revision["id"],)).fetchall()
                verified = [row["id"] for row in claims if row["status"] == "verified"]
                urls = sorted({row["url"] for row in connection.execute("""SELECT source.url
                    FROM source JOIN evidence ON source.id=evidence.source_id
                    JOIN claim ON claim.id=evidence.claim_id
                    WHERE claim.revision_id=? AND claim.status='verified'
                    AND evidence.stance='supports'""", (revision["id"],))})
                sentences = connection.execute("""SELECT text FROM sentence
                    WHERE revision_id=? ORDER BY position""", (revision["id"],)).fetchall()
                records.append({"runs_dir": str(database.parent.resolve()),
                                "revision_id": revision["id"], "episode_id": revision["episode_id"],
                                "topic": revision["topic"], "category": choose_skill(revision["topic"]),
                                "created_at": revision["created_at"],
                                "verified_claims": len(verified),
                                "conflicts": sum(row["status"] == "conflict" for row in claims),
                                "source_urls": urls, "script_sentences": len(sentences),
                                "script_chars": sum(len(row["text"]) for row in sentences),
                                "evidence_sha256": evidence_fingerprint(connection, revision["id"]),
                                "candidate": len(verified) >= 3 and len(urls) >= 2})
        finally:
            connection.close()
    return records


def validate_corpus(cases: list[dict], *, strict: bool = True,
                    base_dir: Path | None = None) -> dict:
    """Require distinct events and frozen evidence for a held-out benchmark."""
    if not isinstance(cases, list):
        raise ValueError("Corpus must be a JSON array")
    ids, events = set(), set()
    by_split = Counter()
    categories = {"development": Counter(), "holdout": Counter()}
    urls_by_split = {"development": set(), "holdout": set()}
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("Every case must be an object")
        identifier, event = case.get("id"), case.get("event_key")
        split, category = case.get("split"), case.get("category")
        if not isinstance(identifier, str) or not identifier.isidentifier() or identifier in ids:
            raise ValueError("Case IDs must be unique identifiers")
        if not isinstance(event, str) or not event.strip() or event in events:
            raise ValueError("Cases must have unique nonempty event_key values")
        if split not in categories or category not in {"sports", "public_safety", "statistics"}:
            raise ValueError("Use development/holdout splits and the three target categories")
        if not isinstance(case.get("revision_id"), str) or not case.get("runs_dir"):
            raise ValueError("Every case requires a saved revision and runs_dir")
        if not isinstance(case.get("evidence_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", case["evidence_sha256"]):
            raise ValueError("Freeze each case with a 64-character evidence_sha256")
        urls = case.get("source_urls")
        if (not isinstance(urls, list) or not all(isinstance(url, str) for url in urls)
                or len(set(urls)) < 2):
            raise ValueError("Each case needs at least two source URLs")
        if base_dir is not None:
            runs_dir = Path(case["runs_dir"])
            if not runs_dir.is_absolute():
                runs_dir = base_dir / runs_dir
            database = runs_dir / "episodes.sqlite3"
            if not database.is_file():
                raise ValueError(f"Missing saved evidence database for {identifier}")
            connection = sqlite3.connect(f"file:{database.resolve().as_posix()}?mode=ro", uri=True)
            try:
                revision = connection.execute("""SELECT episode.topic FROM revision
                    JOIN episode ON episode.id=revision.episode_id
                    WHERE revision.id=?""", (case["revision_id"],)).fetchone()
                if revision is None:
                    raise ValueError(f"Unknown saved revision for {identifier}")
                verified_count = connection.execute("""SELECT COUNT(*) FROM claim
                    WHERE revision_id=? AND status='verified'""", (case["revision_id"],)).fetchone()[0]
                if verified_count < 3:
                    raise ValueError(f"At least three verified claims required for {identifier}")
                saved_urls = {row[0] for row in connection.execute("""SELECT DISTINCT source.url
                    FROM source JOIN evidence ON source.id=evidence.source_id
                    JOIN claim ON claim.id=evidence.claim_id
                    WHERE claim.revision_id=? AND claim.status='verified'
                    AND evidence.stance='supports'""", (case["revision_id"],))}
                if set(urls) != saved_urls:
                    raise ValueError(f"Source URLs differ from saved evidence for {identifier}")
                if evidence_fingerprint(connection, case["revision_id"]) != case["evidence_sha256"]:
                    raise ValueError(f"Frozen evidence changed for {identifier}")
            finally:
                connection.close()
        ids.add(identifier)
        events.add(event)
        by_split[split] += 1
        categories[split][category] += 1
        urls_by_split[split].update(urls)
    shared = urls_by_split["development"] & urls_by_split["holdout"]
    if shared:
        raise ValueError(f"Source URLs leak across splits: {sorted(shared)[:3]}")
    if strict:
        if by_split != {"development": 18, "holdout": 12}:
            raise ValueError("Final corpus requires 18 development and 12 holdout cases")
        if any(categories["development"][category] < 4 or categories["holdout"][category] < 3
               for category in ("sports", "public_safety", "statistics")):
            raise ValueError("Each target category needs at least 4 development and 3 holdout cases")
    return {"cases": len(cases), "splits": dict(by_split),
            "categories": {split: dict(counts) for split, counts in categories.items()},
            "shared_source_urls": 0}


def write_inventory(root: Path, output: Path) -> dict:
    records = inventory(root)
    candidates = [row for row in records if row["candidate"]]
    duplicate_hints = []
    for left_index, left in enumerate(candidates):
        left_urls = set(left["source_urls"])
        for right in candidates[left_index + 1:]:
            shared = sorted(left_urls & set(right["source_urls"]))
            if len(shared) >= 2:
                duplicate_hints.append({"first_revision": left["revision_id"],
                                        "second_revision": right["revision_id"],
                                        "shared_source_urls": shared})
    result = {"databases": len({row["runs_dir"] for row in records}),
              "revisions": len(records), "candidate_revisions": sum(row["candidate"] for row in records),
              "duplicate_hints": duplicate_hints, "records": records}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result

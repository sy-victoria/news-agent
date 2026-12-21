"""Inspect saved evidence ledgers and guard evaluation splits against reuse."""

from __future__ import annotations

import json
import hashlib
import re
import sqlite3
from collections import Counter
from pathlib import Path

from .agent_policy import choose_skill, distinct_verified_statements
from .app import record_scope_supported
from .episode import (explicit_quote_scope_supported, file_sha256,
                      independently_supported, validate_source_artifacts)


def evidence_fingerprint(connection: sqlite3.Connection, revision_id: str) -> str:
    screenshot_column = ("source.screenshot_sha256" if "screenshot_sha256" in {
        row[1] for row in connection.execute("PRAGMA table_info(source)")} else "NULL")
    rows = connection.execute(f"""SELECT claim.statement, evidence.stance, evidence.quote,
        evidence.origin, evidence.passage_id, source.url, source.snapshot_hash,
        {screenshot_column}
        FROM claim JOIN evidence ON evidence.claim_id=claim.id
        JOIN source ON source.id=evidence.source_id
        WHERE claim.revision_id=? AND claim.status='verified'
        ORDER BY claim.statement, source.url, evidence.passage_id, evidence.quote""",
        (revision_id,)).fetchall()
    payload = [tuple(row) for row in rows]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False,
                                     sort_keys=True).encode("utf-8")).hexdigest()


def currently_supported_evidence(connection: sqlite3.Connection,
                                 revision_id: str) -> tuple[list[str], set[str]]:
    """Recheck saved claims under the current source-independence policy."""
    accepted, urls = [], set()
    claims = list(connection.execute(
        "SELECT id, statement FROM claim WHERE revision_id=? AND status='verified'", (revision_id,)))
    for claim_id, statement in claims:
        rows = connection.execute("""SELECT evidence.source_id, evidence.stance,
            evidence.origin, evidence.quote, passage.text, source.url,
            source.capture_review
            FROM evidence JOIN source ON source.id=evidence.source_id
            JOIN passage ON passage.source_id=evidence.source_id
                AND passage.id=evidence.passage_id
            WHERE evidence.claim_id=?""", (claim_id,)).fetchall()
        if any(row[1] == "contradicts" for row in rows):
            continue
        evidence = [{"source_id": row[0], "stance": row[1], "origin": row[2],
                     "quote": row[3], "passage_text": row[4]}
                     for row in rows if row[3] in row[4]
                     and row[6] != "rejected"
                     and record_scope_supported(statement, row[3])
                     and explicit_quote_scope_supported(statement, row[3])]
        source_urls = {row[0]: row[5] for row in rows}
        if independently_supported(evidence, source_urls, statement):
            accepted.append(claim_id)
            urls.update(source_urls[item["source_id"]] for item in evidence
                        if item["stance"] == "supports")
    return accepted, urls


def resolve_capture_path(stored_path: str, database: Path) -> Path:
    """Resolve legacy relative capture paths against their own evidence DB."""
    path = Path(stored_path)
    if path.is_absolute():
        return path
    for parent in (database.parent, *database.parent.parents):
        candidate = parent / path
        if candidate.is_file():
            return candidate.resolve()
    return (database.parent / path).resolve()


def actual_sha256(path: Path) -> str | None:
    try:
        return file_sha256(path) if path.is_file() else None
    except OSError:
        return None


def source_review_gaps(connection: sqlite3.Connection, revision_id: str,
                       source_urls: set[str], database: Path) -> list[dict]:
    """Identify cited captures that still need human review or artifact repair."""
    has_hash = "screenshot_sha256" in {
        row[1] for row in connection.execute("PRAGMA table_info(source)")}
    digest_column = "source.screenshot_sha256" if has_hash else "NULL"
    rows = connection.execute(f"""SELECT DISTINCT source.id, source.url, source.snapshot_path,
        source.snapshot_hash, source.capture_review, {digest_column}
        FROM source JOIN evidence ON evidence.source_id=source.id
        JOIN claim ON claim.id=evidence.claim_id
        WHERE claim.revision_id=? AND claim.status='verified'
        AND evidence.stance='supports' ORDER BY source.url""", (revision_id,)).fetchall()
    gaps = []
    for row in rows:
        if row[1] not in source_urls:
            continue
        snapshot_path = resolve_capture_path(row[2], database)
        try:
            validate_source_artifacts(snapshot_path, row[3], row[5] if row[4] == "approved" else None)
        except (OSError, ValueError, json.JSONDecodeError):
            reason = "source_artifact_changed_or_missing"
        else:
            if row[4] != "approved":
                reason = "capture_review_required"
            elif not row[5]:
                reason = "screenshot_hash_review_required"
            else:
                continue
        screenshot = snapshot_path.with_suffix(".png")
        gaps.append({"source_id": row[0], "url": row[1], "reason": reason,
                     "snapshot_path": str(snapshot_path), "screenshot_path": str(screenshot),
                     "screenshot_exists": screenshot.is_file(),
                     "screenshot_bytes": screenshot.stat().st_size if screenshot.is_file() else 0,
                     "snapshot_sha256_actual": actual_sha256(snapshot_path),
                     "screenshot_sha256_actual": actual_sha256(screenshot)})
    return gaps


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
                verified, current_urls = currently_supported_evidence(connection, revision["id"])
                stale_verified = sum(row["status"] == "verified" for row in claims) - len(verified)
                statements = [connection.execute("SELECT statement FROM claim WHERE id=?", (claim_id,))
                              .fetchone()[0] for claim_id in verified]
                unique_count = len(distinct_verified_statements(
                    statements, choose_skill(revision["topic"])))
                urls = sorted(current_urls)
                review_gaps = source_review_gaps(connection, revision["id"], current_urls, database)
                sentences = connection.execute("""SELECT text FROM sentence
                    WHERE revision_id=? ORDER BY position""", (revision["id"],)).fetchall()
                records.append({"runs_dir": str(database.parent.resolve()),
                                "revision_id": revision["id"], "episode_id": revision["episode_id"],
                                "topic": revision["topic"], "category": choose_skill(revision["topic"]),
                                "created_at": revision["created_at"],
                                "verified_claims": len(verified),
                                "policy_drift_claims": stale_verified,
                                "distinct_verified_claims": unique_count,
                                "conflicts": sum(row["status"] == "conflict" for row in claims),
                                "source_urls": urls, "script_sentences": len(sentences),
                                "script_chars": sum(len(row["text"]) for row in sentences),
                                "evidence_sha256": evidence_fingerprint(connection, revision["id"]),
                                "source_review_gaps": review_gaps,
                                "candidate": unique_count >= 3 and len(urls) >= 2,
                                "ready_for_freeze": stale_verified == 0 and unique_count >= 3 and len(urls) >= 2
                                and not review_gaps})
        finally:
            connection.close()
    return records


def validate_corpus(cases: list[dict], *, strict: bool = True,
                    base_dir: Path | None = None) -> dict:
    """Require distinct events and frozen evidence for a held-out benchmark."""
    if not isinstance(cases, list):
        raise ValueError("Corpus must be a JSON array")
    ids, events = set(), set()
    source_owner: dict[str, str] = {}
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
                or len(set(urls)) < 2 or len(set(urls)) != len(urls)):
            raise ValueError("Each case needs at least two source URLs")
        for url in urls:
            if url in source_owner:
                raise ValueError(f"Source URL reused across cases: {source_owner[url]} and {identifier}")
        if base_dir is not None:
            runs_dir = Path(case["runs_dir"])
            if not runs_dir.is_absolute():
                # Normalize the relative path before checking it. On POSIX,
                # a missing manifest parent makes `parent/../runs` fail even
                # when the runs directory itself already exists.
                runs_dir = (base_dir / runs_dir).resolve()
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
                inferred_category = choose_skill(revision[0])
                if inferred_category != "general" and inferred_category != category:
                    raise ValueError(f"Category differs from saved topic for {identifier}")
                verified, saved_urls = currently_supported_evidence(connection, case["revision_id"])
                saved_verified = connection.execute("""SELECT count(*) FROM claim
                    WHERE revision_id=? AND status='verified'""", (case["revision_id"],)).fetchone()[0]
                if len(verified) != saved_verified:
                    raise ValueError(f"Saved verified claims fail current evidence policy for {identifier}")
                statements = [connection.execute("SELECT statement FROM claim WHERE id=?", (claim_id,))
                              .fetchone()[0] for claim_id in verified]
                if len(distinct_verified_statements(statements, category)) < 3:
                    raise ValueError(f"At least three verified claims required for {identifier}")
                if set(urls) != saved_urls:
                    raise ValueError(f"Source URLs differ from saved evidence for {identifier}")
                if "screenshot_sha256" not in {row[1] for row in connection.execute("PRAGMA table_info(source)")}:
                    raise ValueError(f"Source screenshot needs hash review for {identifier}")
                sources = connection.execute("""SELECT DISTINCT source.url, source.snapshot_path,
                    source.snapshot_hash, source.capture_review, source.screenshot_sha256 FROM source
                    JOIN evidence ON evidence.source_id=source.id
                    JOIN claim ON claim.id=evidence.claim_id
                    WHERE claim.revision_id=? AND claim.status='verified'
                    AND evidence.stance='supports'""", (case["revision_id"],)).fetchall()
                for source in sources:
                    if source[0] not in saved_urls:
                        continue
                    if source[3] != "approved":
                        raise ValueError(f"Source capture was not reviewed for {identifier}: {source[0]}")
                    if not source[4]:
                        raise ValueError(f"Source screenshot needs hash review for {identifier}: {source[0]}")
                    validate_source_artifacts(resolve_capture_path(source[1], database), source[2], source[4])
                if evidence_fingerprint(connection, case["revision_id"]) != case["evidence_sha256"]:
                    raise ValueError(f"Frozen evidence changed for {identifier}")
            finally:
                connection.close()
        ids.add(identifier)
        events.add(event)
        source_owner.update({url: identifier for url in urls})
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


def review_queue(records: list[dict]) -> list[dict]:
    """Group identical captures for inspection, while retaining every ledger decision."""
    groups: dict[tuple, dict] = {}
    for record in records:
        if not record["candidate"]:
            continue
        for gap in record["source_review_gaps"]:
            key = (gap["url"], gap["snapshot_sha256_actual"], gap["screenshot_sha256_actual"])
            group = groups.setdefault(key, {"url": gap["url"],
                "snapshot_sha256_actual": gap["snapshot_sha256_actual"],
                "screenshot_sha256_actual": gap["screenshot_sha256_actual"],
                "instances": []})
            group["instances"].append({"runs_dir": record["runs_dir"],
                "revision_id": record["revision_id"], "topic": record["topic"],
                "source_id": gap["source_id"], "reason": gap["reason"],
                "snapshot_path": gap["snapshot_path"], "screenshot_path": gap["screenshot_path"]})
    return sorted(groups.values(), key=lambda group: (group["instances"][0]["topic"], group["url"]))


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
              "freeze_ready_revisions": sum(row["ready_for_freeze"] for row in records),
              "candidate_topics_proxy": len({row["topic"] for row in candidates}),
              "review_gap_reasons": dict(Counter(gap["reason"] for row in candidates
                                                  for gap in row["source_review_gaps"])),
              "review_queue": review_queue(records),
              "duplicate_hints": duplicate_hints, "records": records}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result

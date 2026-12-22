"""Freeze a verified claim ledger and replay only the editorial writing stage."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .agent_policy import assess_gaps, draft_gate
from .app import NARRATION_CHARS_PER_SECOND
from .editorial import editorial_draft
from .episode import EpisodeStore, file_sha256
from .writer_config import writer_settings


def _write_new(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)


def _git_identity() -> dict:
    try:
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        dirty = bool(subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"], text=True).strip())
        return {"commit": commit, "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def _claim_record(claim: dict) -> dict:
    return {"id": claim["id"], "statement": claim["statement"],
            "status": claim["status"],
            "evidence": [{key: item.get(key) for key in (
                "source_id", "stance", "origin", "url", "published_at",
                "snapshot_hash")} | {"quote_sha256": hashlib.sha256(
                    (item.get("quote") or "").encode("utf-8")).hexdigest()}
                for item in claim["evidence"]]}


def lock_revision(runs_dir: Path, revision_id: str, output: Path,
                  *, style: str = "flash", duration: int = 60) -> dict:
    if style not in {"flash", "analysis"} or type(duration) is not int or not 60 <= duration <= 180:
        raise ValueError("Invalid style or duration")
    store = EpisodeStore(runs_dir)
    try:
        manifest = store.manifest(revision_id)
        episode_id = manifest["revision"]["episode_id"]
        episode = store.connection.execute("SELECT topic FROM episode WHERE id=?", (episode_id,)).fetchone()
        if episode is None:
            raise ValueError("Revision episode is missing")
        claims = [_claim_record(claim) for claim in manifest["claims"]]
    finally:
        store.close()
    verified = [claim for claim in claims if claim["status"] == "verified"]
    if not verified:
        raise ValueError("Revision has no verified claims to write from")
    facts = [{"id": f"F{index}", "claim_id": claim["id"],
              "fact": claim["statement"], "evidence": claim["evidence"]}
             for index, claim in enumerate(verified, 1)]
    lock = {"schema": 1, "kind": "editorial_fact_lock",
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "source_revision_id": revision_id, "topic": episode["topic"],
            "style": style, "duration": duration, "claims": claims, "facts": facts,
            "classification": "fixed_claims_not_source_approval"}
    _write_new(output, lock)
    return lock


def run_editorial_lock(lock_path: Path, output: Path) -> dict:
    lock_path = lock_path.resolve()
    locked_bytes = lock_path.read_bytes()
    locked_sha256 = hashlib.sha256(locked_bytes).hexdigest()
    lock = json.loads(locked_bytes)
    if lock.get("schema") != 1 or lock.get("kind") != "editorial_fact_lock":
        raise ValueError("Invalid editorial fact lock")
    if lock.get("style") not in {"flash", "analysis"} or type(lock.get("duration")) is not int \
            or not 60 <= lock["duration"] <= 180:
        raise ValueError("Invalid locked style or duration")
    claims = lock.get("claims")
    facts = lock.get("facts")
    if not isinstance(claims, list) or not isinstance(facts, list) or not facts:
        raise ValueError("Missing locked claims or verified facts")
    by_claim = {claim["id"]: claim for claim in claims}
    by_fact = {fact["id"]: fact for fact in facts}
    if (len(by_claim) != len(claims) or len(by_fact) != len(facts)
            or any(by_claim.get(fact["claim_id"], {}).get("status") != "verified"
                   or by_claim[fact["claim_id"]]["statement"] != fact["fact"]
                   or by_claim[fact["claim_id"]]["evidence"] != fact["evidence"]
                   for fact in facts)):
        raise ValueError("Fact links do not match the frozen claim ledger")
    if output.exists():
        raise FileExistsError(f"Editorial replay output already exists: {output}")
    approved = [{"id": fact["id"], "fact": fact["fact"],
                 "evidence": fact["evidence"]} for fact in facts]
    script, audit = editorial_draft(lock["topic"], lock["style"], lock["duration"], approved)
    sentences = []
    for sentence in script:
        ids = sentence.get("fact_ids", [sentence["fact_id"]])
        if not ids or any(identifier not in by_fact for identifier in ids):
            raise ValueError("Writer returned an unknown or empty fact link")
        sentences.append({"text": sentence["text"],
                          "fact_ids": ids,
                          "claims": [by_claim[by_fact[identifier]["claim_id"]] for identifier in ids]})
    target_chars = round(lock["duration"] * NARRATION_CHARS_PER_SECOND)
    gaps = assess_gaps(lock["topic"], {"claims": claims, "sentences": sentences}, target_chars)
    if file_sha256(lock_path) != locked_sha256:
        raise ValueError("Fact lock changed during editorial replay")
    result = {"schema": 1, "kind": "editorial_replay_result",
              "classification": "fixed_claims_editorial_only_not_unattended_acceptance",
              "lock_sha256": locked_sha256, "lock_path": str(lock_path),
              "source_revision_id": lock["source_revision_id"],
              "locked_fact_count": len(facts),
              "code": _git_identity(),
              "model": {"research_model": os.getenv("NEWS_AGENT_RESEARCH_MODEL"),
                        "openai_model": os.getenv("OPENAI_MODEL"),
                        "writer_model": writer_settings().get("model")},
              "created_utc": datetime.now(timezone.utc).isoformat(),
              "status": "writing_gate_met" if draft_gate(gaps) else "writing_gate_failed",
              "script": sentences, "research_gaps": gaps, "editorial_audit": audit}
    _write_new(output, result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Freeze a claim ledger or replay only writing")
    commands = parser.add_subparsers(dest="command", required=True)
    lock = commands.add_parser("lock")
    lock.add_argument("--runs-dir", type=Path, required=True)
    lock.add_argument("--revision", required=True)
    lock.add_argument("--style", choices=["flash", "analysis"], default="flash")
    lock.add_argument("--duration", type=int, default=60)
    lock.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("run")
    run.add_argument("--lock", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = (lock_revision(args.runs_dir, args.revision, args.output,
                            style=args.style, duration=args.duration)
              if args.command == "lock" else run_editorial_lock(args.lock, args.output))
    print(json.dumps({"kind": result["kind"], "status": result.get("status"),
                      "facts": result.get("locked_fact_count", len(result.get("facts", []))),
                      "script_chars": result.get("research_gaps", {}).get("script_chars")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()

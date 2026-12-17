"""Audit unattended research outcomes against frozen benchmark cases."""

from __future__ import annotations

import json
import hashlib
import sqlite3
from pathlib import Path

from .agent_policy import assess_gaps, draft_gate
from .app import NARRATION_CHARS_PER_SECOND
from .corpus import validate_corpus
from .episode import EpisodeStore


def script_fingerprint(manifest: dict) -> str:
    sentences = [{"text": row["text"],
                  "claims": sorted(claim["id"] for claim in row.get("claims", []))}
                 for row in manifest["sentences"]]
    payload = json.dumps(sentences, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def job_receipt(case: dict, runs_dir: Path, record_path: Path, record: dict) -> str | None:
    """Require a completed queued research job matching the exact saved result."""
    job_id = case.get("job_id")
    database = runs_dir / "jobs.sqlite3"
    if not isinstance(job_id, str) or not job_id or not database.is_file():
        return "missing_job_receipt"
    connection = sqlite3.connect(f"file:{database.resolve().as_posix()}?mode=ro", uri=True)
    try:
        row = connection.execute("""SELECT kind, status, payload_json, result_json, attempts
            FROM job WHERE id=?""", (job_id,)).fetchone()
    finally:
        connection.close()
    if row is None or row[0] != "research" or row[1] != "completed":
        return "job_not_completed"
    payload = json.loads(row[2])
    saved_result = json.loads(row[3]) if row[3] else None
    if payload.get("benchmark_case_id") != case["id"]:
        return "job_case_mismatch"
    if payload.get("topic") != record.get("topic") or payload.get("duration", 90) != case.get("duration", 90):
        return "job_input_mismatch"
    if saved_result != record:
        return "job_result_mismatch"
    allowed = {runs_dir / "attempts" / "jobs" / job_id / str(number) / "research.json"
               for number in range(1, row[4] + 1)}
    if record_path.resolve() not in {path.resolve() for path in allowed}:
        return "research_result_not_job_artifact"
    return None


def evaluate_unattended(manifest_path: Path, output: Path) -> dict:
    cases = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate_corpus(cases, strict=True, base_dir=manifest_path.parent)
    results = []
    for case in cases:
        reason = "missing_research_result"
        record_path = case.get("research_result")
        if isinstance(record_path, str) and record_path:
            record_path = Path(record_path)
            if not record_path.is_absolute():
                record_path = manifest_path.parent / record_path
            if record_path.is_file() and record_path.name == "research.json":
                try:
                    record = json.loads(record_path.read_text(encoding="utf-8"))
                    if not isinstance(record, dict):
                        reason = "invalid_research_result"
                    elif record.get("run_mode") != "autonomous_research":
                        reason = "not_autonomous_research"
                    elif record.get("revision_id") != case["revision_id"]:
                        reason = "revision_mismatch"
                    elif record.get("status") != "awaiting_review":
                        reason = str(record.get("status") or "missing_status")
                    else:
                        runs_dir = Path(case["runs_dir"])
                        if not runs_dir.is_absolute():
                            runs_dir = manifest_path.parent / runs_dir
                        receipt_error = job_receipt(case, runs_dir, record_path, record)
                        if receipt_error:
                            reason = receipt_error
                        else:
                            store = EpisodeStore(runs_dir)
                            try:
                                revision = store.manifest(case["revision_id"])
                                episode_id = revision["revision"]["episode_id"]
                                topic_row = store.connection.execute(
                                    "SELECT topic FROM episode WHERE id=?", (episode_id,)).fetchone()
                            finally:
                                store.close()
                            duration = case.get("duration", 90)
                            if type(duration) is not int or not 60 <= duration <= 180:
                                reason = "invalid_duration"
                            elif not topic_row or record.get("topic") != topic_row["topic"]:
                                reason = "topic_mismatch"
                            elif record.get("episode_id") != episode_id:
                                reason = "episode_mismatch"
                            elif record.get("target_chars") != round(duration * NARRATION_CHARS_PER_SECOND):
                                reason = "target_mismatch"
                            elif record.get("script_sha256") != script_fingerprint(revision):
                                reason = "script_changed"
                            elif not draft_gate(assess_gaps(topic_row["topic"], revision,
                                                            record["target_chars"])):
                                reason = "draft_gate_failed"
                            else:
                                reason = "awaiting_review"
                except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
                    reason = "invalid_research_result"
        results.append({"id": case["id"], "success": reason == "awaiting_review", "reason": reason})
    successful = sum(item["success"] for item in results)
    summary = {"total": len(results), "successful": successful,
               "success_rate": successful / len(results), "target_met": successful >= 27,
               "cases": results}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary

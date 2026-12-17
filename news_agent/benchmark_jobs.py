"""Submit development source candidates to the durable research queue."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path

from .corpus import inventory
from .jobs import JobStore


def source_candidates(path: Path) -> list[dict]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("Development candidate manifest must be a nonempty array")
    ids, events, urls = set(), set(), set()
    for case in cases:
        if not isinstance(case, dict) or case.get("proposed_split") != "development":
            raise ValueError("Only development candidates may be submitted")
        identifier, event = case.get("id"), case.get("event_key")
        sources = case.get("source_urls")
        if (not isinstance(identifier, str) or not identifier.isidentifier() or identifier in ids
                or not isinstance(event, str) or not event or event in events
                or not isinstance(case.get("topic"), str) or not case["topic"].strip()
                or not isinstance(sources, list) or len(sources) < 2
                or any(not isinstance(url, str) or not url.startswith("https://") for url in sources)
                or len(set(sources)) != len(sources) or any(url in urls for url in sources)):
            raise ValueError(f"Invalid or repeated development candidate: {identifier}")
        ids.add(identifier)
        events.add(event)
        urls.update(sources)
    return cases


def submit_development(manifest: Path, runs_dir: Path, tag: str,
                       selected: set[str] | None = None, duration: int = 60) -> list[dict]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", tag):
        raise ValueError("Experiment tag must use letters, digits, dots, dashes or underscores")
    if not 60 <= duration <= 180:
        raise ValueError("Duration must be 60 to 180 seconds")
    cases = source_candidates(manifest)
    known = {case["id"] for case in cases}
    if selected and not selected <= known:
        raise ValueError(f"Unknown candidate IDs: {sorted(selected - known)}")
    selected_cases = [case for case in cases if not selected or case["id"] in selected]
    queue = JobStore(runs_dir)
    saved = []
    try:
        for case in selected_cases:
            payload = {"topic": case["topic"], "urls": case["source_urls"], "duration": duration,
                       "style": "flash", "search_api": None, "benchmark_case_id": case["id"],
                       "experiment_tag": tag}
            canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            key = "benchmark-development:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            job_id = queue.submit("research", payload, idempotency_key=key)
            record = {"case_id": case["id"], "job_id": job_id, "tag": tag,
                      "event_key": case["event_key"], "source_urls": case["source_urls"]}
            destination = runs_dir / "benchmarks" / tag / f"{case['id']}.json"
            destination.parent.mkdir(parents=True, exist_ok=True)
            pending = destination.with_suffix(".json.tmp")
            pending.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(destination)
            saved.append(record)
    finally:
        queue.close()
    return saved


def job_report(runs_dir: Path, tag: str) -> list[dict]:
    revisions = {row["revision_id"]: row for row in inventory(runs_dir)}
    queue = JobStore(runs_dir)
    rows = []
    try:
        for path in sorted((runs_dir / "benchmarks" / tag).glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            job = queue.get(record["job_id"])
            result = job.get("result") or {}
            attempt_root = runs_dir / "attempts" / "jobs" / job["id"]
            completed_record = None
            if job["status"] == "completed" and result:
                for number in range(1, job["attempts"] + 1):
                    path = attempt_root / str(number) / "research.json"
                    if not path.is_file():
                        continue
                    try:
                        if json.loads(path.read_text(encoding="utf-8")) == result:
                            completed_record = path
                            break
                    except (OSError, ValueError):
                        continue
            revision = revisions.get(result.get("revision_id"))
            rows.append({"case_id": record["case_id"], "job_id": job["id"],
                         "job_status": job["status"], "attempts": job["attempts"],
                         "draft_status": result.get("status"), "revision_id": result.get("revision_id"),
                         "last_error": job.get("last_error"),
                         "research_result": str(completed_record) if completed_record else None,
                         "freeze_ready": bool(revision and revision["ready_for_freeze"]),
                         "source_review_gaps": revision["source_review_gaps"] if revision else []})
    finally:
        queue.close()
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Queue development candidates; holdout cases are excluded")
    parser.add_argument("command", choices=["submit", "report"])
    parser.add_argument("--manifest", type=Path, default=Path("benchmarks/candidate_sources.json"))
    parser.add_argument("--runs-dir", type=Path, default=Path("runs/benchmark-development"))
    parser.add_argument("--tag", help="Experiment ID; defaults to the current Git commit")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--duration", type=int, default=60)
    args = parser.parse_args()
    tag = args.tag or subprocess.check_output(["git", "rev-parse", "--short=12", "HEAD"],
                                               text=True).strip()
    if args.command == "submit":
        result = submit_development(args.manifest, args.runs_dir, tag,
                                    set(args.case) or None, args.duration)
    else:
        result = job_report(args.runs_dir, tag)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

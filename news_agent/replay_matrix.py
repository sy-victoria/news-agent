"""Lock saved evidence and compare writing changes across development events.

This measures controlled replays, never the unattended research acceptance rate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .episode import file_sha256
from .replay import replay_captures
from .research_tools import validate_pdf_capture
from .writer_config import writer_settings


def _read_cases(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("Manifest needs a nonempty cases list")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,79}", case.get("id", "")):
            raise ValueError("Case ID must be a safe, nonempty slug")
        if case["id"] in seen:
            raise ValueError(f"Duplicate case ID: {case['id']}")
        seen.add(case["id"])
        if not isinstance(case.get("topic"), str) or not case["topic"].strip():
            raise ValueError(f"Missing topic: {case['id']}")
        if case.get("style", "flash") not in {"flash", "analysis"}:
            raise ValueError(f"Invalid style: {case['id']}")
        if type(case.get("duration", 90)) is not int or not 60 <= case.get("duration", 90) <= 180:
            raise ValueError(f"Invalid duration: {case['id']}")
        if not isinstance(case.get("capture_dirs"), list) or not case["capture_dirs"]:
            raise ValueError(f"Missing capture directories: {case['id']}")
        if any(not isinstance(item, str) or not item for item in case["capture_dirs"]):
            raise ValueError(f"Invalid capture directory: {case['id']}")
    return cases


def _capture_artifacts(directories: list[Path]) -> list[dict]:
    """Enumerate every source artifact that replay uses, including raw data and PDF pages."""
    result, urls, basenames = [], set(), set()
    for directory in directories:
        if not directory.is_dir():
            raise ValueError(f"Missing capture directory: {directory}")
        snapshots = sorted(directory.glob("*.json"))
        if not snapshots:
            raise ValueError(f"Empty capture directory: {directory}")
        for snapshot_path in snapshots:
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            url = snapshot.get("url")
            if not isinstance(url, str) or not url or url in urls:
                raise ValueError(f"Missing or duplicate source URL: {snapshot_path}")
            if snapshot_path.name in basenames:
                raise ValueError(f"Duplicate capture filename: {snapshot_path.name}")
            urls.add(url)
            basenames.add(snapshot_path.name)
            html_path = snapshot_path.with_suffix(".html")
            png_path = snapshot_path.with_suffix(".png")
            if not html_path.is_file() or not png_path.is_file():
                raise ValueError(f"Missing article or screenshot: {snapshot_path}")
            extra = validate_pdf_capture(snapshot, html_path)
            if snapshot.get("method") == "usgs_geojson":
                raw_path = snapshot_path.with_suffix(".json.raw")
                expected = snapshot.get("raw_response_sha256")
                if (not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)
                        or not raw_path.is_file() or file_sha256(raw_path) != expected):
                    raise ValueError(f"Original structured response is missing or changed: {snapshot_path}")
                extra = [*extra, raw_path]
            files = [snapshot_path, html_path, png_path, *extra]
            result.append({"url": url, "snapshot": snapshot_path.name,
                           "artifacts": {file.name: file_sha256(file) for file in files}})
    if len(urls) < 2:
        raise ValueError("Replay requires at least two distinct saved source URLs")
    return sorted(result, key=lambda item: item["snapshot"])


def _paths(case: dict, base: Path) -> list[Path]:
    return [(base / item).resolve() for item in case["capture_dirs"]]


def lock_manifest(manifest: Path, output: Path) -> dict:
    """Create a new immutable input lock; never overwrite an existing lock."""
    manifest, output = manifest.resolve(), output.resolve()
    cases = _read_cases(manifest)
    locked = []
    for case in cases:
        directories = _paths(case, manifest.parent)
        artifacts = _capture_artifacts(directories)
        locked.append({"id": case["id"], "topic": case["topic"],
                       "style": case.get("style", "flash"), "duration": case.get("duration", 90),
                       "capture_dirs": [os.path.relpath(path, output.parent).replace("\\", "/")
                                        for path in directories],
                       "inputs": artifacts})
    lock = {"schema": 1, "kind": "development_capture_replay_lock",
            "created_utc": datetime.now(timezone.utc).isoformat(), "cases": locked}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as file:
        json.dump(lock, file, ensure_ascii=False, indent=2)
    return lock


def _git_identity() -> dict:
    def run(*args: str) -> str:
        result = subprocess.run(["git", *args], capture_output=True, text=True, check=True)
        return result.stdout.strip()
    try:
        return {"commit": run("rev-parse", "HEAD"), "dirty": bool(run("status", "--porcelain", "--untracked-files=no"))}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def run_matrix(lock_path: Path, output_root: Path) -> dict:
    """Verify all inputs before model calls, then save each result or failure."""
    lock_path, output_root = lock_path.resolve(), output_root.resolve()
    raw = lock_path.read_bytes()
    lock = json.loads(raw)
    if lock.get("schema") != 1 or lock.get("kind") != "development_capture_replay_lock":
        raise ValueError("Invalid replay lock")
    cases = _read_cases(lock_path)
    for case in cases:
        if not isinstance(case.get("inputs"), list):
            raise ValueError(f"Missing locked inputs: {case['id']}")
        actual = _capture_artifacts(_paths(case, lock_path.parent))
        if actual != case["inputs"]:
            raise ValueError(f"Capture artifacts changed for {case['id']}; no model calls were made")
    if output_root.exists():
        raise FileExistsError(f"Replay output already exists: {output_root}")
    output_root.mkdir(parents=True)
    summary = {"schema": 1, "kind": "development_capture_replay_result",
               "lock_sha256": file_sha256(lock_path), "lock_path": str(lock_path),
               "started_utc": datetime.now(timezone.utc).isoformat(),
               "code": _git_identity(),
               "model": {"research_model": os.getenv("NEWS_AGENT_RESEARCH_MODEL"),
                         "openai_model": os.getenv("OPENAI_MODEL"),
                         "writer_model": writer_settings().get("model"),
                         "disable_thinking": os.getenv("NEWS_AGENT_DISABLE_MODEL_THINKING"),
                         "max_tokens": os.getenv("NEWS_AGENT_MODEL_MAX_TOKENS")},
               "classification": "controlled_replay_not_unattended_acceptance", "cases": []}
    for case in cases:
        try:
            result = replay_captures(case["topic"], _paths(case, lock_path.parent),
                                     output_root / case["id"], case.get("style", "flash"),
                                     case.get("duration", 90))
            staged = _capture_artifacts([Path(result["attempt_dir"]) / "evidence"])
            if staged != case["inputs"]:
                raise ValueError("Staged evidence differs from locked inputs; discard this replay")
            gaps = result["research_gaps"]
            row = {"id": case["id"], "status": result["status"],
                   "episode_id": result["episode_id"], "revision_id": result["revision_id"],
                   "result_path": str(Path(result["attempt_dir"]) / "replay.json"),
                   "verified_claims": result["verified_claims"],
                   "distinct_verified_facts": gaps["distinct_verified_count"],
                   "distinct_cited_facts": gaps["distinct_cited_count"],
                   "conflicts": gaps["conflict_count"],
                   "script_chars": result["script_chars"],
                   "target_chars": result["target_chars"]}
        except Exception as error:
            row = {"id": case["id"], "status": "error",
                   "error_type": type(error).__name__, "error": str(error)}
        summary["cases"].append(row)
        temporary = output_root / "summary.json.tmp"
        temporary.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(output_root / "summary.json")
    summary["finished_utc"] = datetime.now(timezone.utc).isoformat()
    summary["counts"] = {status: sum(row["status"] == status for row in summary["cases"])
                         for status in sorted({row["status"] for row in summary["cases"]})}
    (output_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Lock or run a controlled development evidence replay")
    commands = parser.add_subparsers(dest="command", required=True)
    lock = commands.add_parser("lock")
    lock.add_argument("--manifest", type=Path, required=True)
    lock.add_argument("--output", type=Path, required=True)
    run = commands.add_parser("run")
    run.add_argument("--lock", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = lock_manifest(args.manifest, args.output) if args.command == "lock" else run_matrix(args.lock, args.output)
    print(json.dumps({"kind": result["kind"], "cases": len(result["cases"]),
                      **({"counts": result["counts"]} if "counts" in result else {})}, ensure_ascii=False))


if __name__ == "__main__":
    main()

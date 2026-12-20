"""Re-run candidate writing against immutable article captures for controlled tests."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from uuid import uuid4

from .agent_policy import assess_gaps, draft_gate
from .app import NARRATION_CHARS_PER_SECOND
from .episode import EpisodeStore, file_sha256
from .prepare import prepare_episode
from .research_tools import validate_pdf_capture


def stage_captures(capture_dirs: list[Path], destination: Path) -> list[dict]:
    """Copy each unique saved URL with its original HTML and optional screenshot."""
    inputs, urls, filenames = [], set(), set()
    for directory in capture_dirs:
        if not directory.is_dir():
            raise ValueError(f"Missing capture directory: {directory}")
        for snapshot_path in sorted(directory.glob("*.json")):
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            url = snapshot.get("url")
            if not isinstance(url, str) or not url:
                raise ValueError(f"Invalid source URL in {snapshot_path}")
            if url in urls:
                raise ValueError(f"Duplicate source URL in replay: {url}")
            if snapshot_path.name in filenames:
                raise ValueError(f"Duplicate capture filename in replay: {snapshot_path.name}")
            html_path = snapshot_path.with_suffix(".html")
            if not html_path.is_file():
                raise ValueError(f"Missing saved HTML for {snapshot_path}")
            if not snapshot_path.with_suffix(".png").is_file():
                raise ValueError(f"Missing saved screenshot for {snapshot_path}")
            extra_files = validate_pdf_capture(snapshot, html_path)
            if snapshot.get("method") == "usgs_geojson":
                raw_path = snapshot_path.with_suffix(".json.raw")
                expected_raw = snapshot.get("raw_response_sha256")
                if (not isinstance(expected_raw, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_raw)
                        or not raw_path.is_file() or file_sha256(raw_path) != expected_raw):
                    raise ValueError(f"Original structured response is missing or changed: {snapshot_path}")
                extra_files = [*extra_files, raw_path]
            screenshot_path = snapshot_path.with_suffix(".png")
            urls.add(url)
            filenames.add(snapshot_path.name)
            inputs.append({"url": url, "snapshot": str(snapshot_path.resolve()),
                           "json_sha256": file_sha256(snapshot_path),
                           "html_sha256": file_sha256(html_path),
                           "png_sha256": file_sha256(screenshot_path),
                           "extra_files": [str(path.resolve()) for path in extra_files],
                           "extra_sha256": {path.name: file_sha256(path) for path in extra_files}})
    if len(urls) < 2:
        raise ValueError("Replay requires at least two distinct saved source URLs")
    destination.mkdir(parents=True)
    for item in inputs:
        source = Path(item["snapshot"])
        for suffix in (".json", ".html", ".png"):
            sibling = source.with_suffix(suffix)
            if sibling.is_file():
                shutil.copy2(sibling, destination / sibling.name)
        for extra_path in item["extra_files"]:
            extra = Path(extra_path)
            shutil.copy2(extra, destination / extra.name)
        copied = destination / source.name
        if (file_sha256(copied) != item["json_sha256"]
                or file_sha256(copied.with_suffix(".html")) != item["html_sha256"]
                or file_sha256(copied.with_suffix(".png")) != item["png_sha256"]
                or any(file_sha256(destination / name) != digest
                       for name, digest in item["extra_sha256"].items())):
            raise ValueError(f"Capture changed while staging: {source}")
    (destination.parent / "replay_inputs.json").write_text(
        json.dumps(inputs, ensure_ascii=False, indent=2), encoding="utf-8")
    return inputs


def replay_captures(topic: str, capture_dirs: list[Path], runs_dir: Path,
                    style: str = "flash", duration: int = 90) -> dict:
    if not 60 <= duration <= 180:
        raise ValueError("Duration must be between 60 and 180 seconds")
    attempt = runs_dir / "attempts" / "replay" / uuid4().hex
    inputs = stage_captures(capture_dirs, attempt / "evidence")
    store = EpisodeStore(runs_dir)
    try:
        episode_id, revision_id = prepare_episode(topic, attempt / "evidence", store,
                                                   style=style, duration=duration)
        manifest = store.manifest(revision_id)
    finally:
        store.close()
    target_chars = round(duration * NARRATION_CHARS_PER_SECOND)
    gaps = assess_gaps(topic, manifest, target_chars)
    chars = gaps["script_chars"]
    status = "awaiting_review" if draft_gate(gaps) else (
        "short_script_needs_research" if chars and gaps["core_result_verified"]
        and gaps["distinct_verified_count"] >= 3 else "insufficient_evidence")
    result = {"topic": topic, "status": status, "episode_id": episode_id,
              "revision_id": revision_id, "attempt_dir": str(attempt),
              "source_urls": [item["url"] for item in inputs],
              "verified_claims": gaps["verified_count"], "script_chars": chars,
              "target_chars": target_chars, "research_gaps": gaps}
    (attempt / "replay.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result

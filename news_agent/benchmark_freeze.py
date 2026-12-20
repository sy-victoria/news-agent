"""Freeze a reviewed evidence revision into a benchmark manifest."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .corpus import inventory, validate_corpus
from .operations_eval import job_receipt


def freeze_case(candidates_path: Path, case_id: str, runs_dir: Path,
                revision_id: str, manifest_path: Path, *, duration: int = 60,
                style: str = "flash", job_id: str | None = None,
                research_result: Path | None = None) -> dict:
    if type(duration) is not int or not 60 <= duration <= 180:
        raise ValueError("Duration must be 60 to 180 seconds")
    if style not in {"flash", "analysis"}:
        raise ValueError("Style must be flash or analysis")
    if bool(job_id) != bool(research_result):
        raise ValueError("Provide both job_id and research_result, or neither")
    candidates = json.loads(candidates_path.read_text(encoding="utf-8"))
    matches = [item for item in candidates if item.get("id") == case_id]
    if len(matches) != 1:
        raise ValueError(f"Expected one candidate named {case_id}")
    candidate = matches[0]
    rows = [row for row in inventory(runs_dir) if row["revision_id"] == revision_id
            and Path(row["runs_dir"]).resolve() == runs_dir.resolve()]
    if len(rows) != 1:
        raise ValueError("Revision was not found in the selected runs directory")
    row = rows[0]
    if not row["ready_for_freeze"]:
        raise ValueError(f"Evidence is not ready for freeze: {row['source_review_gaps']}")
    base = manifest_path.parent.resolve()
    split = candidate.get("proposed_split", candidate.get("split"))
    if split not in {"development", "holdout"}:
        raise ValueError(f"Invalid candidate split: {split}")
    case = {"id": case_id, "event_key": candidate["event_key"],
            "split": split, "category": candidate["category"],
            "runs_dir": os.path.relpath(runs_dir.resolve(), base),
            "revision_id": revision_id, "evidence_sha256": row["evidence_sha256"],
            "source_urls": row["source_urls"], "duration": duration, "style": style}
    if job_id and research_result:
        result_path = research_result.resolve()
        record = json.loads(result_path.read_text(encoding="utf-8"))
        if record.get("revision_id") != revision_id:
            raise ValueError("Research result revision differs from selected revision")
        case["job_id"] = job_id
        case["research_result"] = os.path.relpath(result_path, base)
        receipt_error = job_receipt(case, runs_dir.resolve(), result_path, record)
        if receipt_error:
            raise ValueError(f"Invalid research job receipt: {receipt_error}")
    cases = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else []
    validate_corpus([*cases, case], strict=False, base_dir=base)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    pending = manifest_path.with_name(manifest_path.name + ".tmp")
    pending.write_text(json.dumps([*cases, case], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(manifest_path)
    return case


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--runs-dir", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--style", choices=["flash", "analysis"], default="flash")
    parser.add_argument("--job-id")
    parser.add_argument("--research-result", type=Path)
    args = parser.parse_args()
    result = freeze_case(args.candidates, args.case, args.runs_dir, args.revision,
                         args.manifest, duration=args.duration, style=args.style,
                         job_id=args.job_id, research_result=args.research_result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

"""Run and summarize paired newsroom writing evaluations."""

from __future__ import annotations

import json
import hashlib
from pathlib import Path

from .comparison import compare_drafts
from .corpus import validate_corpus
from .episode import EpisodeStore


def comparable_duration(comparison: dict, requested_seconds: int) -> bool:
    """Require both drafts to be near the requested length before blind scoring."""
    target = comparison.get("target_chars")
    if (comparison.get("duration_seconds") != requested_seconds or
            not isinstance(target, int) or target <= 0):
        return False
    return all(isinstance(comparison.get(method), dict)
               and isinstance(comparison[method].get("chars"), int)
               and 0.85 * target <= comparison[method]["chars"] <= 1.15 * target
               for method in ("baseline", "editorial"))


def evaluate_set(manifest_path: Path, output: Path) -> dict:
    cases = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases:
        raise ValueError("Evaluation manifest must be a nonempty JSON array")
    has_splits = any(isinstance(case, dict) and "split" in case for case in cases)
    if has_splits:
        validate_corpus(cases, strict=len(cases) == 30, base_dir=manifest_path.parent)
    identifiers = [case.get("id") for case in cases if isinstance(case, dict)]
    if (len(identifiers) != len(cases) or any(not isinstance(i, str) or not i.isidentifier() for i in identifiers)
            or len(set(identifiers)) != len(identifiers)):
        raise ValueError("Each evaluation case needs a unique identifier")
    output.mkdir(parents=True, exist_ok=True)
    summaries = []
    for case in cases:
        duration = case.get("duration", 90)
        if not isinstance(duration, int) or not 60 <= duration <= 180:
            raise ValueError(f"Invalid duration for case {case['id']}")
        case_dir = output / case["id"]
        comparison_path = case_dir / "comparison.json"
        if comparison_path.exists():
            comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
            if comparison["revision_id"] != case["revision_id"]:
                raise ValueError(f"Existing comparison does not match case {case['id']}")
            if case.get("evidence_sha256") and comparison["evidence_sha256"] != case["evidence_sha256"]:
                raise ValueError(f"Comparison evidence differs from frozen case {case['id']}")
        else:
            runs_dir = Path(case["runs_dir"])
            if not runs_dir.is_absolute():
                runs_dir = manifest_path.parent / runs_dir
            store = EpisodeStore(runs_dir)
            try:
                comparison = compare_drafts(store, case["revision_id"], case_dir,
                                            case.get("style", "flash"), duration)
            finally:
                store.close()
        assignment = comparison.get("blind_assignment")
        if (not isinstance(assignment, dict) or set(assignment) != {"A", "B"}
                or set(assignment.values()) != {"baseline", "editorial"}):
            raise ValueError(f"Invalid blind assignment for case {case['id']}")
        summary = {"id": case["id"], "split": case.get("split"),
                   "category": case.get("category", "unspecified"),
                   "evidence_sha256": comparison["evidence_sha256"],
                   "baseline_chars": comparison["baseline"]["chars"],
                   "editorial_chars": comparison["editorial"]["chars"],
                   "duration_comparable": comparable_duration(comparison, duration),
                   "rated": False}
        scorecard_path = case_dir / "scorecard.json"
        if scorecard_path.exists():
            score = json.loads(scorecard_path.read_text(encoding="utf-8"))
            preferred = score.get("preferred")
            if preferred in {"A", "B", "tie"} and score.get("comparison_sha256") != hashlib.sha256(
                    comparison_path.read_bytes()).hexdigest():
                raise ValueError(f"Scorecard comparison changed for case {case['id']}")
            review_path = case_dir / "review.md"
            if preferred in {"A", "B", "tie"} and (not review_path.is_file()
                    or score.get("review_sha256") != hashlib.sha256(review_path.read_bytes()).hexdigest()):
                raise ValueError(f"Scorecard review sheet changed for case {case['id']}")
            if (summary["duration_comparable"] and isinstance(preferred, str)
                    and preferred in {"A", "B", "tie"}):
                summary["rated"] = True
                summary["preferred"] = (assignment[preferred]
                                        if preferred != "tie" else "tie")
                minutes = score.get("edit_minutes") or {}
                if not isinstance(minutes, dict):
                    minutes = {}
                if all(type(minutes.get(label)) in (int, float) and minutes[label] >= 0
                       for label in ("A", "B")):
                    summary["edit_minutes"] = {assignment[label]: minutes[label]
                                               for label in ("A", "B")}
        summaries.append(summary)
    result = {"cases": summaries, **_score_summary(summaries)}
    holdout = [item for item in summaries if item["split"] == "holdout"]
    holdout_score = _score_summary(holdout)
    complete_corpus = (has_splits and len(cases) == 30
                       and sum(item["split"] == "development" for item in summaries) == 18
                       and len(holdout) == 12)
    holdout_score["complete_corpus"] = complete_corpus
    holdout_score["writing_target_met"] = bool(
        complete_corpus and holdout_score["rated"] == 12
        and holdout_score["paired_timing"] == 12
        and holdout_score["editorial_preferred"] >= 9
        and holdout_score["edit_time_reduction"] is not None
        and holdout_score["edit_time_reduction"] >= 0.30)
    result["holdout"] = holdout_score
    (output / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _score_summary(rows: list[dict]) -> dict:
    rated = [item for item in rows if item["rated"]]
    paired_times = [item["edit_minutes"] for item in rated if "edit_minutes" in item]
    baseline_minutes = sum(item["baseline"] for item in paired_times)
    editorial_minutes = sum(item["editorial"] for item in paired_times)
    return {"total": len(rows), "rated": len(rated), "paired_timing": len(paired_times),
            "editorial_preferred": sum(item.get("preferred") == "editorial" for item in rated),
            "baseline_preferred": sum(item.get("preferred") == "baseline" for item in rated),
            "ties": sum(item.get("preferred") == "tie" for item in rated),
            "edit_time_reduction": ((baseline_minutes - editorial_minutes) / baseline_minutes
                                    if baseline_minutes else None)}

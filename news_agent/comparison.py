"""Compare newsroom writing methods on an identical saved evidence set."""

from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path

from .app import NARRATION_CHARS_PER_SECOND, check_script, draft
from .editorial import editorial_draft
from .episode import EpisodeStore


def compare_drafts(store: EpisodeStore, revision_id: str, output: Path,
                   style: str = "flash", duration: int = 90) -> dict:
    manifest = store.manifest(revision_id)
    episode_id = manifest["revision"]["episode_id"]
    episode = store.connection.execute("SELECT topic FROM episode WHERE id=?", (episode_id,)).fetchone()
    topic = episode["topic"]
    claims = [item for item in manifest["claims"] if item["status"] == "verified"]
    if not claims:
        raise ValueError("The revision has no verified facts to compare")
    approved = [{"id": f"F{index}", "fact": item["statement"], "evidence": item["evidence"],
                 "ledger_claim_id": item["id"]} for index, item in enumerate(claims, 1)]
    target = round(duration * NARRATION_CHARS_PER_SECOND)
    baseline = check_script(draft(topic, style, duration, approved), approved, target)
    editorial, audit = editorial_draft(topic, style, duration, approved)
    result = {"topic": topic, "episode_id": episode_id, "revision_id": revision_id,
              "duration_seconds": duration, "style": style, "target_chars": target,
              "model": os.environ.get("OPENAI_MODEL", ""),
              "evidence_sha256": hashlib.sha256(json.dumps(
                  [{"id": item["ledger_claim_id"], "fact": item["fact"],
                    "evidence": item["evidence"]} for item in approved],
                  ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest(),
              "facts": [{"id": item["id"], "ledger_claim_id": item["ledger_claim_id"],
                         "fact": item["fact"]} for item in approved],
              "baseline": _summary(baseline), "editorial": _summary(editorial),
              "editorial_audit": audit,
              "blind_assignment": ({"A": "editorial", "B": "baseline"}
                                   if int(hashlib.sha256(revision_id.encode()).hexdigest(), 16) & 1
                                   else {"A": "baseline", "B": "editorial"})}
    output.mkdir(parents=True, exist_ok=True)
    (output / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "review.md").write_text(_review_sheet(result), encoding="utf-8")
    scorecard = {"preferred": None, "edit_minutes": {"A": None, "B": None},
                 "naturalness": {"A": None, "B": None}, "clarity": {"A": None, "B": None},
                 "factual_errors": {"A": [], "B": []}, "notes": ""}
    if not (output / "scorecard.json").exists():
        (output / "scorecard.json").write_text(json.dumps(scorecard, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def _summary(sentences: list[dict]) -> dict:
    return {"chars": sum(len(item["text"]) for item in sentences),
            "sentence_count": len(sentences),
            "claim_ids": list(dict.fromkeys(identifier for item in sentences
                                             for identifier in item.get("fact_ids", [item["fact_id"]]))),
            "sentences": sentences}


def _review_sheet(result: dict) -> str:
    lines = [f"# 同证据稿件对比：{result['topic']}", "",
             f"原始版本：{result['revision_id']}；目标字数：{result['target_chars']}", "",
             "两版使用同一组已核实事实。请在不知道 A/B 对应方法的情况下评分，记录修改时间。", ""]
    for label, key in result["blind_assignment"].items():
        summary = result[key]
        lines += [f"## {label}：{summary['chars']} 字，{summary['sentence_count']} 句", ""]
        for sentence in summary["sentences"]:
            ids = sentence.get("fact_ids", [sentence["fact_id"]])
            lines.append(f"- {sentence['text']} 〔{', '.join(ids)}〕")
        lines.append("")
    lines += ["## 编辑记录", "", "- 偏好版本：", "- A 修改分钟数：", "- B 修改分钟数：",
              "- 事实错误或遗漏：", "- 口播自然度（A/B，1–5）：", "- 结构清晰度（A/B，1–5）：", ""]
    return "\n".join(lines)

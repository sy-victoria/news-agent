"""Export one approved episode revision with its evidence and rendered video."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from .episode import EpisodeStore


def export_revision(store: EpisodeStore, revision_id: str, destination: Path) -> Path:
    manifest = store.manifest(revision_id)
    revision = manifest["revision"]
    if revision["status"] != "approved":
        raise ValueError("Only an approved revision can be exported")
    video = store.root / revision["episode_id"] / "revisions" / revision_id / "news.mp4"
    subtitles = video.with_name("subtitles.srt")
    if not video.is_file() or video.stat().st_size == 0:
        raise ValueError("Approved revision has no rendered video")
    if not subtitles.is_file() or subtitles.stat().st_size == 0:
        raise ValueError("Approved revision has no timed subtitles")
    if destination.exists():
        raise FileExistsError("Delivery destination already exists")

    destination.parent.mkdir(parents=True, exist_ok=True)
    script_lines = ["# 新闻稿", "", f"核查截止时间：{revision['checked_at'] or '未记录'}", ""]
    for sentence in manifest["sentences"]:
        references = []
        for claim in sentence["claims"]:
            references.extend(f"{item['source_id'][:8]}/{item['passage_id']}" for item in claim["evidence"]
                              if item["stance"] == "supports")
        script_lines.append(f"{sentence['text']} [{', '.join(dict.fromkeys(references))}]")

    report_lines = ["# 核查报告", "", f"核查截止时间：{revision['checked_at'] or '未记录'}", ""]
    for claim in manifest["claims"]:
        report_lines += [f"## {claim['statement']}", "",
                         f"状态：{claim['status']}；可信度：{claim['confidence']}；理由：{claim['reasoning']}", ""]
        for item in claim["evidence"]:
            report_lines.append(f"- {item['stance']} {item['source_id'][:8]}/{item['passage_id']}，"
                                f"原始渠道：{item['origin']}，摘录：“{item['quote']}”，来源：{item['url']}")
        report_lines.append("")

    staging = Path(tempfile.mkdtemp(prefix=".delivery-", dir=destination.parent))
    try:
        (staging / "script.md").write_text("\n".join(script_lines) + "\n", encoding="utf-8")
        (staging / "verification.md").write_text("\n".join(report_lines) + "\n", encoding="utf-8")
        (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.copy2(video, staging / "news.mp4")
        shutil.copy2(subtitles, staging / "subtitles.srt")
        staging.rename(destination)
    except Exception:
        shutil.rmtree(staging)
        raise
    return destination

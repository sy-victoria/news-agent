"""Export one approved episode revision with its evidence and rendered media."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from .episode import EpisodeStore, file_sha256, validate_narration


def script_markdown(manifest: dict) -> str:
    revision = manifest["revision"]
    lines = ["# 新闻稿", "", f"版本：{revision['id']}",
             f"核查截止时间：{revision['checked_at'] or '未记录'}", ""]
    cited_sources: dict[str, dict] = {}
    for sentence in manifest["sentences"]:
        references = []
        for claim in sentence["claims"]:
            for item in claim["evidence"]:
                if item["stance"] != "supports":
                    continue
                references.append(f"{item['source_id'][:8]}/{item['passage_id']}")
                cited_sources[item["source_id"]] = item
        lines.append(f"{sentence['text']} [{', '.join(dict.fromkeys(references))}]")
    lines += ["", "## 来源", ""]
    for source_id, item in cited_sources.items():
        lines.append(f"- [{source_id[:8]}] {item['publisher'] or '来源未标明'}；"
                     f"发布时间：{item['published_at'] or '未标明'}；"
                     f"采集时间：{item['captured_at']}；{item['url']}")
    return "\n".join(lines) + "\n"


def verification_markdown(manifest: dict) -> str:
    revision = manifest["revision"]
    lines = ["# 核查报告", "", f"版本：{revision['id']}",
             f"核查截止时间：{revision['checked_at'] or '未记录'}", ""]
    for title, status in [("已核实的事实", "verified"), ("存在冲突的信息", "conflict"),
                          ("未核实的信息", "unverified")]:
        lines += [f"## {title}", ""]
        matching = [claim for claim in manifest["claims"] if claim["status"] == status]
        if not matching:
            lines += ["无。", ""]
            continue
        for claim in matching:
            lines += [f"### {claim['statement']}", "",
                      f"状态：{claim['status']}；可信度：{claim['confidence']}；理由：{claim['reasoning']}", ""]
            for item in claim["evidence"]:
                page = (f"；PDF第{item['pdf_page']}页；页截图：{item['pdf_page_image']}"
                        if item.get("pdf_page") else "")
                lines.append(f"- {item['stance']} {item['source_id'][:8]}/{item['passage_id']}；"
                             f"原始渠道：{item['origin']}；摘录：“{item['quote']}”；"
                             f"发布：{item['published_at'] or '未标明'}；采集：{item['captured_at']}；"
                             f"来源：{item['url']}{page}")
            lines.append("")
    return "\n".join(lines) + "\n"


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
    staging = Path(tempfile.mkdtemp(prefix=".delivery-", dir=destination.parent))
    try:
        (staging / "script.md").write_text(script_markdown(manifest), encoding="utf-8")
        (staging / "verification.md").write_text(verification_markdown(manifest), encoding="utf-8")
        (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.copy2(video, staging / "news.mp4")
        shutil.copy2(subtitles, staging / "subtitles.srt")
        if revision.get("narration_sha256"):
            narration_file = video.with_name("narration.json")
            narration = validate_narration(narration_file, [s["text"] for s in manifest["sentences"]])
            shutil.copy2(narration_file, staging / "narration.json")
            if file_sha256(staging / "narration.json") != revision["narration_sha256"]:
                raise ValueError("File differs from approved version: narration.json")
            for segment in narration["segments"]:
                for field in ("generated_audio", "rendered_audio"):
                    relative = Path(segment[field])
                    target = staging / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(video.parent / relative, target)
        for sentence in manifest["sentences"]:
            for shot in sentence["shots"]:
                visual = shot.get("generated_visual")
                if visual:
                    target = staging / visual["path"]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(video.parent / visual["path"], target)
                    if file_sha256(target) != visual["sha256"]:
                        raise ValueError("Generated image differs from its rendered version")
                    if visual["kind"] == "ai_illustration":
                        from .antigravity_visual import candidate_directory, load_candidate
                        candidate_id = visual["chart"]["candidate_id"]
                        candidate, original = load_candidate(store, revision_id, sentence, candidate_id)
                        origin = candidate_directory(store, revision_id, candidate_id)
                        names = ["request.json", "result.json", "review.json", original.name]
                        if candidate.get("reference_asset"):
                            names += [item.name for item in origin.glob("reference.*")]
                        for name in names:
                            target = staging / "visual_candidates" / candidate_id / name
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(origin / name, target)
                            if file_sha256(target) != file_sha256(origin / name):
                                raise ValueError("AI illustration provenance changed during export")
        for name, field in [("news.mp4", "video_sha256"), ("subtitles.srt", "subtitles_sha256")]:
            if file_sha256(staging / name) != revision[field]:
                raise ValueError(f"File differs from approved version: {name}")
        staging.rename(destination)
    except Exception:
        shutil.rmtree(staging)
        raise
    return destination

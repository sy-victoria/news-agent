"""Render a reviewable video from one evidence-linked episode revision."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .episode import EpisodeStore, actionable_asset_license, file_sha256, independently_supported
from .antigravity_visual import load_candidate
from .video import render


def supported_share(sentence: dict) -> dict | None:
    """Draw a part-of-whole bar only for a single exact, corroborated share."""
    text = unicodedata.normalize("NFKC", sentence["text"]).strip().rstrip("。")
    match = re.fullmatch(r"[^%。，；！？]{1,24}占[^%。，；！？]{1,24}的([0-9]{1,3}(?:\.[0-9]+)?)%", text)
    if not match or float(match[1]) > 100 or len(sentence["claims"]) != 1:
        return None
    claim = sentence["claims"][0]
    refs = [e for e in claim["evidence"] if e["stance"] == "supports"
            and text in unicodedata.normalize("NFKC", e["quote"])]
    if not independently_supported(refs, {e["source_id"]: e["url"] for e in refs}):
        return None
    return {"percent": float(match[1]), "label": text, "claim_id": claim["id"],
            "passages": [[e["source_id"], e["passage_id"]] for e in refs]}


def supported_score(sentence: dict) -> dict | None:
    """Compare the final score only when the script and separate reports agree."""
    def winning_score(text):
        normalized = unicodedata.normalize("NFKC", text)
        scores = re.findall(r"(?:以|总比分|大比分)\s*(\d{1,2})\s*[比:∶]\s*(\d{1,2})(?:的(?:总|大)?比分)?"
                            r"\s*(?:逆转|战胜|击败|取胜|获胜|获得金牌|夺冠)", normalized)
        if len(scores) == 1:
            winner, loser = map(int, scores[0])
            if winner > loser:
                return [winner, loser]
        return None

    score = winning_score(sentence["text"])
    if not score or len(sentence["claims"]) != 1:
        return None
    claim = sentence["claims"][0]
    refs = [e for e in claim["evidence"] if e["stance"] == "supports" and winning_score(e["quote"]) == score]
    if not independently_supported(refs, {e["source_id"]: e["url"] for e in refs}):
        return None
    return {"kind": "比分对比", "score": score, "claim_id": claim["id"],
            "passages": [[e["source_id"], e["passage_id"]] for e in refs]}


def supported_game_score(sentence: dict) -> dict | None:
    """Visualize an individually verified game score, without implying a match score."""
    text = unicodedata.normalize("NFKC", sentence["text"])
    match = re.search(r"第([一二三四五六七])局[^。]{0,45}?以\s*(\d{1,2})\s*[比:∶]\s*(\d{1,2})\s*(?:战胜|击败|取胜|获胜)", text)
    if not match or len(sentence["claims"]) != 1:
        return None
    winner, loser = int(match[2]), int(match[3])
    if winner <= loser or winner > 11 and winner - loser != 2:
        return None
    claim = sentence["claims"][0]
    refs = [e for e in claim["evidence"] if e["stance"] == "supports"]
    if not independently_supported(refs, {e["source_id"]: e["url"] for e in refs}):
        return None
    return {"kind": "单局比分", "score": [winner, loser], "game": match[1],
            "claim_id": claim["id"], "passages": [[e["source_id"], e["passage_id"]] for e in refs]}


def render_revision(store: EpisodeStore, revision_id: str, topic: str,
                    target_seconds: int = 90, voice: str = "zh-CN-XiaoxiaoNeural",
                    asset_map: dict[int, str] | None = None,
                    visual_map: dict[int, str] | None = None) -> None:
    manifest = store.manifest(revision_id)
    revision = manifest["revision"]
    if revision["status"] != "draft":
        raise ValueError("Only a draft revision can be rendered")
    if not revision["checked_at"]:
        raise ValueError("Mark the evidence cutoff before rendering")
    if not manifest["sentences"]:
        raise ValueError("No evidence-linked sentences to render")
    asset_map = asset_map or {}
    visual_map = visual_map or {}
    for name, mapping in (("Asset", asset_map), ("Visual", visual_map)):
        if any(not isinstance(position, int) or position < 1 or position > len(manifest["sentences"])
               for position in mapping):
            raise ValueError(f"{name} map contains an invalid sentence position")
    if asset_map.keys() & visual_map.keys():
        raise ValueError("A sentence cannot use both a photo and an AI visual candidate")
    destination = store.root / revision["episode_id"] / "revisions" / revision_id
    sources = {}
    sentences = []
    for index, sentence in enumerate(manifest["sentences"], 1):
        source_ids = []
        for claim in sentence["claims"]:
            for evidence in claim["evidence"]:
                if evidence["stance"] != "supports":
                    continue
                source_id = evidence["source_id"]
                sources[source_id] = {"id": source_id, "publisher": evidence["publisher"] or "来源"}
                if source_id not in source_ids:
                    source_ids.append(source_id)
        entry = {"text": sentence["text"], "fact_id": sentence["claims"][0]["id"],
                 "source_ids": source_ids, "chart": supported_share(sentence) or supported_score(sentence)
                 or supported_game_score(sentence)}
        if index in asset_map:
            asset = store.connection.execute("SELECT * FROM asset WHERE id=? AND episode_id=?",
                                             (asset_map[index], revision["episode_id"])).fetchone()
            if (asset is None or asset["review_status"] != "approved" or not asset["sha256"]
                    or not actionable_asset_license(asset["license_text"]) or not asset["attribution"]
                    or not Path(asset["path"]).is_file()
                    or file_sha256(Path(asset["path"])) != asset["sha256"]):
                raise ValueError(f"Visual asset for sentence {index} is not approved or has changed")
            entry.update(photo=asset["path"], asset_attribution=asset["attribution"])
        if index in visual_map:
            candidate, image = load_candidate(store, revision_id, sentence, visual_map[index])
            entry.update(photo=str(image), asset_attribution="AI 生成画面 · 示意",
                         visual_candidate_id=candidate["candidate_id"],
                         visual_candidate_sha256=candidate["image_sha256"])
        sentences.append(entry)
    render(destination, topic, revision["checked_at"], sentences,
           list(sources.values()), target_seconds, voice)
    storyboard = json.loads((destination / "storyboard.json").read_text(encoding="utf-8"))
    if len(storyboard) != len(manifest["sentences"]):
        raise ValueError("Storyboard must contain exactly one shot per script sentence")
    with store.connection:
        store.connection.execute("DELETE FROM generated_visual WHERE shot_id IN (SELECT id FROM shot WHERE revision_id=?)",
                                 (revision_id,))
        store.connection.execute("DELETE FROM shot WHERE revision_id=?", (revision_id,))
    for index, (sentence, shot) in enumerate(zip(manifest["sentences"], storyboard, strict=True), start=1):
        image_name = f"card_{index:03d}.png"
        if shot["image"] != image_name:
            raise ValueError("Unexpected storyboard image for this sentence")
        relative_path = f"render_work/{image_name}"
        digest = file_sha256(destination / relative_path)
        shot_id = store.add_shot(revision_id, sentence["id"], round(shot["start"] * 1000),
                                  round(shot["end"] * 1000), ", ".join(source_id[:8] for source_id in shot["source_ids"]),
                                  asset_id=asset_map.get(index))
        provenance = ({"chart": shot.get("chart"), "candidate_id": shot["visual_candidate_id"],
                       "candidate_sha256": shot["visual_candidate_sha256"],
                       "source_ids": shot["source_ids"]} if shot.get("visual_candidate_id")
                      else shot.get("chart"))
        with store.connection:
            store.connection.execute("""INSERT OR REPLACE INTO generated_visual
                (shot_id, path, sha256, kind, chart_json) VALUES (?, ?, ?, ?, ?)""",
                (shot_id, relative_path, digest, shot["visual"],
                 json.dumps(provenance, ensure_ascii=False)))

def render_auto_imagery(store: EpisodeStore, revision_id: str, topic: str,
                        target_seconds: int = 90, voice: str = "zh-CN-XiaoxiaoNeural",
                        out_dir: Path | None = None) -> tuple[Path, int]:
    """Collect photo leads, then render using approved and unchanged assets only."""
    from .imagery import gather_images, match_images_to_sentences, register_assets

    manifest = store.manifest(revision_id)
    revision = manifest["revision"]
    if revision["status"] != "draft" or not revision["checked_at"] or not manifest["sentences"]:
        raise ValueError("Only a checked draft with sentences can be rendered")
    episode_id = revision["episode_id"]
    if out_dir is None:
        out_dir = store.root / episode_id / "auto-images"
    leads = gather_images(store, episode_id, out_dir)
    register_assets(store, episode_id, match_images_to_sentences(manifest, leads))
    approved_by_url: dict[str, dict] = {}
    for row in store.connection.execute(
            "SELECT id, path, origin_url, attribution, license_text, sha256 FROM asset "
            "WHERE episode_id=? AND review_status='approved'", (episode_id,)):
        path = Path(row["path"])
        if (row["origin_url"] and actionable_asset_license(row["license_text"]) and row["attribution"]
                and row["sha256"] and path.is_file() and file_sha256(path) == row["sha256"]):
            approved_by_url[row["origin_url"]] = {
                "asset_id": row["id"], "path": path, "url": row["origin_url"],
                "publisher": row["attribution"]}
    approved = [{**approved_by_url[lead["url"]], "source_id": lead["source_id"]}
                for lead in leads if lead["url"] in approved_by_url]
    matched = match_images_to_sentences(manifest, approved, require_source_link=True)
    asset_map = {position: image["asset_id"] for position, image in matched.items()}
    render_revision(store, revision_id, topic, target_seconds, voice, asset_map)
    destination = store.root / episode_id / "revisions" / revision_id
    return destination / "news.mp4", len(asset_map)


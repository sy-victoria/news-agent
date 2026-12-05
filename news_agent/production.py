"""Render a reviewable video from one evidence-linked episode revision."""

from __future__ import annotations

import json
import re
import unicodedata

from .episode import EpisodeStore, file_sha256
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
    if len({e["url"] for e in refs}) < 2 or len({e["origin"] for e in refs}) < 2:
        return None
    return {"percent": float(match[1]), "label": text, "claim_id": claim["id"],
            "passages": [[e["source_id"], e["passage_id"]] for e in refs]}


def render_revision(store: EpisodeStore, revision_id: str, topic: str,
                    target_seconds: int = 90, voice: str = "zh-CN-XiaoxiaoNeural") -> None:
    manifest = store.manifest(revision_id)
    revision = manifest["revision"]
    if revision["status"] != "draft":
        raise ValueError("Only a draft revision can be rendered")
    if not revision["checked_at"]:
        raise ValueError("Mark the evidence cutoff before rendering")
    if not manifest["sentences"]:
        raise ValueError("No evidence-linked sentences to render")
    destination = store.root / revision["episode_id"] / "revisions" / revision_id
    sources = {}
    sentences = []
    for sentence in manifest["sentences"]:
        source_ids = []
        for claim in sentence["claims"]:
            for evidence in claim["evidence"]:
                if evidence["stance"] != "supports":
                    continue
                source_id = evidence["source_id"]
                sources[source_id] = {"id": source_id, "publisher": evidence["publisher"] or "来源"}
                if source_id not in source_ids:
                    source_ids.append(source_id)
        sentences.append({"text": sentence["text"], "fact_id": sentence["claims"][0]["id"],
                          "source_ids": source_ids, "chart": supported_share(sentence)})
    render(destination, topic, revision["checked_at"], sentences,
           list(sources.values()), target_seconds, voice)
    storyboard = json.loads((destination / "storyboard.json").read_text(encoding="utf-8"))
    for index, (sentence, shot) in enumerate(zip(manifest["sentences"], storyboard, strict=True), start=1):
        image_name = f"card_{index:03d}.png"
        if shot["image"] != image_name:
            raise ValueError("Unexpected storyboard image for this sentence")
        relative_path = f"render_work/{image_name}"
        digest = file_sha256(destination / relative_path)
        shot_id = store.add_shot(revision_id, sentence["id"], round(shot["start"] * 1000),
                                 round(shot["end"] * 1000), ", ".join(source_id[:8] for source_id in shot["source_ids"]))
        with store.connection:
            store.connection.execute("""INSERT OR REPLACE INTO generated_visual
                (shot_id, path, sha256, kind, chart_json) VALUES (?, ?, ?, ?, ?)""",
                (shot_id, relative_path, digest, shot["visual"],
                 json.dumps(shot.get("chart"), ensure_ascii=False)))

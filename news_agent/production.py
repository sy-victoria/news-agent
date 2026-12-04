"""Render a reviewable video from one evidence-linked episode revision."""

from __future__ import annotations

import json

from .episode import EpisodeStore
from .video import render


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
                          "source_ids": source_ids})
    render(destination, topic, revision["checked_at"], sentences,
           list(sources.values()), target_seconds, voice)
    storyboard = json.loads((destination / "storyboard.json").read_text(encoding="utf-8"))
    for sentence, shot in zip(manifest["sentences"], storyboard, strict=True):
        store.add_shot(revision_id, sentence["id"], round(shot["start"] * 1000),
                       round(shot["end"] * 1000), ", ".join(source_id[:8] for source_id in shot["source_ids"]))

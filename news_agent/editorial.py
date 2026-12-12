"""Evidence scoped editorial planning and narration experiments.

The model may propose structure and wording. Only verified claims can enter the
script, and the existing sentence guard remains the final authority.
"""

from __future__ import annotations

from .app import NARRATION_CHARS_PER_SECOND, check_script, draft, model_json, rewrite_supported_by_fact


def make_brief(topic: str, style: str, duration: int, approved: list[dict]) -> dict:
    """Plan a lead and distinct story beats using current, verified facts only."""
    facts = {item["id"]: item for item in approved}
    raw = model_json(
        "你是新闻编辑。根据已核实事实，拟定口播提纲。先给核心结果，再给必要的时间、地点和经过，"
        "最后给有证据支持的影响。每个事实只安排一次，避免用重复事实凑时长。"
        "不要加入推论、评论或未提供的背景。"
        '仅返回 JSON：{"angle":"一句话报道角度","beats":[{"purpose":"导语/背景/经过/影响",'
        '"fact_ids":["F1"]}]}。',
        {"topic": topic, "style": style, "duration_seconds": duration,
         "verified_facts": [{"id": item["id"], "fact": item["fact"]} for item in approved]},
    )
    if not isinstance(raw, dict):
        raw = {}
    beats, used = [], set()
    for item in raw.get("beats", []) if isinstance(raw.get("beats"), list) else []:
        if not isinstance(item, dict):
            continue
        ids = item.get("fact_ids")
        if not isinstance(ids, list):
            continue
        selected = [identifier for identifier in ids if isinstance(identifier, str)
                    and identifier in facts and identifier not in used]
        if selected:
            used.update(selected)
            beats.append({"purpose": str(item.get("purpose", "经过"))[:24], "fact_ids": selected})
    if not beats:
        beats = [{"purpose": "导语", "fact_ids": [item["id"] for item in approved]}]
        used = set(facts)
    angle = raw.get("angle")
    return {"topic": topic, "style": style, "duration_seconds": duration,
            "angle": angle[:120] if isinstance(angle, str) else "", "beats": beats,
            "omitted_fact_ids": [identifier for identifier in facts if identifier not in used]}


def write_from_brief(brief: dict, approved: list[dict]) -> tuple[list[dict], dict]:
    """Compose narration, recording every rejected model sentence for audit."""
    by_id = {item["id"]: item for item in approved}
    ordered = [identifier for beat in brief["beats"] for identifier in beat["fact_ids"]]
    raw = model_json(
        "你是中文新闻主持人。按提纲写连贯、自然、客观的口播稿，读起来像完整报道。"
        "重要消息在前，交代事件发生时间和进展。不要逐条照搬事实清单，避免重复完整事件名称。"
        "每句话单独列出所用的已核实 fact_ids，最多两个；句子只能陈述这些事实。"
        "可以使用不增加新事实的连接词。不要杜撰引语、原因、评价、趋势和现场细节。"
        "如证据不足，稿件可短于目标时长。"
        '仅返回 JSON：{"sentences":[{"text":"完整口播句。","fact_ids":["F1"]}]}。',
        {"brief": brief, "target_chars": round(brief["duration_seconds"] * NARRATION_CHARS_PER_SECOND),
         "facts": [{"id": identifier, "fact": by_id[identifier]["fact"]} for identifier in ordered]},
    )
    if not isinstance(raw, dict):
        raw = {}
    sentences, rejected = [], []
    for item in raw.get("sentences", []) if isinstance(raw.get("sentences"), list) else []:
        if not isinstance(item, dict):
            continue
        ids, wording = item.get("fact_ids"), item.get("text")
        if (not isinstance(ids, list) or not 1 <= len(ids) <= 2
                or any(not isinstance(identifier, str) or identifier not in ordered for identifier in ids)
                or len(ids) != len(set(ids))
                or not isinstance(wording, str) or not 1 <= len(wording.strip()) <= 100):
            rejected.append({"candidate": item, "reason": "invalid_fact_links_or_length"})
            continue
        wording = wording.strip()
        basis = "；".join(by_id[identifier]["fact"] for identifier in ids)
        if not rewrite_supported_by_fact(wording, basis):
            rejected.append({"candidate": item, "reason": "unsupported_wording"})
            wording = basis
        sources = list(dict.fromkeys(evidence["source_id"] for identifier in ids
                                     for evidence in by_id[identifier]["evidence"]
                                     if evidence["stance"] == "supports"))
        sentences.append({"text": wording, "fact_id": ids[0], "fact_ids": ids,
                          "source_ids": sources, "fallback_fact": True})
    return sentences, {"model_response": raw, "rejected": rejected}


def editorial_draft(topic: str, style: str, duration: int, approved: list[dict]) -> tuple[list[dict], dict]:
    """Return a checked script and the intermediate editorial decisions."""
    brief = make_brief(topic, style, duration, approved)
    candidates, audit = write_from_brief(brief, approved)
    if not candidates:
        # A malformed writing response must not silently create an empty episode.
        candidates = draft(topic, style, duration, approved)
        audit["legacy_fallback"] = True
    script = check_script(candidates, approved, round(duration * NARRATION_CHARS_PER_SECOND))
    return script, {"brief": brief, "writing": audit,
                    "checked_sentences": script}

"""Evidence scoped editorial planning and narration experiments.

The model may propose structure and wording. Only verified claims can enter the
script, and the existing sentence guard remains the final authority.
"""

from __future__ import annotations

import hashlib
import re

from .app import (NARRATION_CHARS_PER_SECOND, check_script, collapse_contained_sentences,
                  collapse_duplicate_world_records, collapse_repeated_podium_claims, draft, model_json,
                   rewrite_supported_by_fact, same_match_result, writer_model_json)
from .agent_policy import choose_skill, distinct_fact_key, distinct_verified_statements


GUARDED_WORDING = ("领先", "优势", "逆转", "扳平", "追平", "锁定胜局", "夺冠", "晋级",
                   "淘汰", "赛点", "纪录", "首次", "首位", "突破", "原因", "导致",
                   "因此", "使得", "促使", "奠定", "证明", "显示", "意味着", "关键", "压力", "反击",
                   "实力", "碾压", "完胜", "压倒性", "表现顽强",
                   "加剧", "气候异常", "显著影响")


def make_brief(topic: str, style: str, duration: int, approved: list[dict]) -> dict:
    """Plan a lead and distinct story beats using current, verified facts only."""
    facts = {item["id"]: item for item in approved}
    raw = writer_model_json(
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
    skill = choose_skill(topic)
    eligible = set(distinct_verified_statements([item["fact"] for item in approved], skill))
    beats, used, covered = [], set(), set()
    for item in raw.get("beats", []) if isinstance(raw.get("beats"), list) else []:
        if not isinstance(item, dict):
            continue
        ids = item.get("fact_ids")
        if not isinstance(ids, list):
            continue
        selected = []
        for identifier in ids:
            if not isinstance(identifier, str) or identifier not in facts or identifier in used:
                continue
            fact = facts[identifier]["fact"]
            key = distinct_fact_key(fact, skill)
            if fact in eligible and key not in covered:
                selected.append(identifier)
                covered.add(key)
        if selected:
            used.update(selected)
            beats.append({"purpose": str(item.get("purpose", "经过"))[:24], "fact_ids": selected})
    if not beats:
        beats = []
    # A model may outline only the lead even when the ledger holds separate,
    # independently verified developments. Keep those facts available to the
    # writer; downstream sentence checks still decide what can be spoken.
    for item in approved:
        identifier = item["id"]
        key = distinct_fact_key(item["fact"], skill)
        if identifier not in used and item["fact"] in eligible and key not in covered:
            beats.append({"purpose": "补充经过" if beats else "导语", "fact_ids": [identifier]})
            used.add(identifier)
            covered.add(key)
    angle = raw.get("angle")
    return {"topic": topic, "style": style, "duration_seconds": duration,
            "angle": angle[:120] if isinstance(angle, str) else "", "beats": beats,
            "omitted_fact_ids": [identifier for identifier in facts if identifier not in used]}


def write_from_brief(brief: dict, approved: list[dict]) -> tuple[list[dict], dict]:
    """Compose narration, recording every rejected model sentence for audit."""
    by_id = {item["id"]: item for item in approved}
    ordered = [identifier for beat in brief["beats"] for identifier in beat["fact_ids"]]
    raw = writer_model_json(
        "你是中文新闻主持人。按提纲写一篇完整的口播报道，先讲核心进展，再交代时间和经过。"
        "先在脑中组织段落，再拆成可配音的完整句。将相关事实合并成有主谓关系的句子，"
        "相邻句衔接自然，避免逐条照搬事实、重复人名和比赛名称。一般每句 30 至 55 个汉字。"
        "每句列出实际使用的 fact_ids，最多两个；只能陈述这些事实。"
        "允许同义改写和不增加事实的承接语。不得杜撰引语、原因、评价、趋势、现场细节。"
        "报道历年最热、最高等会随时间变化的纪录时，不得把旧报道写成当前仍成立的纪录；"
        "只有给定事实包含报告发布时间时才能在口播中说明该时点，否则舍弃该纪录句。"
        "例如，事实 A 是'市气象台上午发布暴雨预警'，事实 B 是'该市部分学校下午停课'，"
        "可写'市气象台上午发布暴雨预警。随后，该市部分学校宣布下午停课。'，分别绑定 A、B。"
        "证据不足时稿件可以短于目标时长。"
        '仅返回 JSON：{"sentences":[{"text":"完整口播句。","fact_ids":["F1"]}]}。',
        {"brief": brief, "target_chars": round(brief["duration_seconds"] * NARRATION_CHARS_PER_SECOND),
         "facts": [{"id": identifier, "fact": by_id[identifier]["fact"]} for identifier in ordered]},
    )
    if not isinstance(raw, dict):
        raw = {}
    sentences, rejected, pending = [], [], []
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
        sources = list(dict.fromkeys(evidence["source_id"] for identifier in ids
                                     for evidence in by_id[identifier]["evidence"]
                                     if evidence["stance"] == "supports"))
        sentence = {"text": wording, "fact_id": ids[0], "fact_ids": ids,
                    "source_ids": sources, "fallback_fact": True}
        if not rewrite_supported_by_fact(wording, basis):
            if semantic_surface_guard(wording, basis):
                pending.append((len(sentences), wording, basis, item))
            else:
                sentence["text"] = basis
                rejected.append({"candidate": item, "reason": "surface_guard_failed"})
        sentences.append(sentence)
    verdict = {}
    if pending:
        verdict = model_json(
            "你是独立的新闻逐句核查员。仅以给定的已核实事实为证据，判断口播句中的每一个可核查断言"
            "是否都由对应事实直接支持，包括人物、时间、数字、结果、因果和限定词。"
            "同义改写与无新事实的衔接词可通过；额外推论、错误关系、未经证实的现场细节一律 false。"
            '仅返回 JSON：{"decisions":[{"index":0,"supported":true,"reason":"简述依据"}]}。',
            {"items": [{"index": index, "sentence": wording, "verified_facts": basis}
                       for index, wording, basis, _item in pending]},
        )
        if not isinstance(verdict, dict):
            verdict = {}
    decisions = {item.get("index"): item for item in verdict.get("decisions", [])
                 if isinstance(item, dict) and isinstance(item.get("index"), int)}
    for index, wording, basis, item in pending:
        decision = decisions.get(index, {})
        if decision.get("supported") is True:
            sentences[index]["validation"] = semantic_certificate(wording, basis, str(decision.get("reason", "")))
        else:
            rejected.append({"candidate": item, "reason": "semantic_check_failed",
                             "verdict": decision})
            sentences[index]["text"] = basis
    return sentences, {"model_response": raw, "semantic_verdict": verdict, "rejected": rejected}


def numbers_supported(text: str, basis: str) -> bool:
    """A semantic rewrite cannot introduce a new Arabic number."""
    return set(re.findall(r"\d+(?:\.\d+)?", text)).issubset(
        re.findall(r"\d+(?:\.\d+)?", basis))


def semantic_surface_guard(text: str, basis: str) -> bool:
    """Block common inference and outcome language absent from the cited facts."""
    return numbers_supported(text, basis) and all(word not in text or word in basis
                                                   for word in GUARDED_WORDING)


def semantic_certificate(text: str, basis: str, reason: str) -> dict:
    return {"mode": "model_entailment", "supported": True,
            "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "facts_sha256": hashlib.sha256(basis.encode("utf-8")).hexdigest(),
            "reason": reason[:500]}


def validate_editor_edit(text: str, basis: str) -> dict | None:
    """Check a human rewrite before storing it in a new, unreviewed revision."""
    if rewrite_supported_by_fact(text, basis):
        return None
    if not semantic_surface_guard(text, basis):
        raise ValueError("Edited sentence adds an unsupported number or outcome term")
    decision = model_json(
        "你是独立的新闻事实核查员。只依据给定的已核实事实，逐项检查编辑改写句中的人物、"
        "数字、时间、事件、结果、因果、限定词。任何新增或无法直接支持的断言都判 false。"
        '仅返回 JSON：{"supported":true,"reason":"逐项依据"}。',
        {"sentence": text, "verified_facts": basis},
    )
    if not isinstance(decision, dict) or decision.get("supported") is not True:
        raise ValueError("Edited sentence is not supported by its linked facts")
    return semantic_certificate(text, basis, str(decision.get("reason", "")))


def editorial_draft(topic: str, style: str, duration: int, approved: list[dict]) -> tuple[list[dict], dict]:
    """Return a checked script and the intermediate editorial decisions."""
    brief = make_brief(topic, style, duration, approved)
    candidates, audit = write_from_brief(brief, approved)
    if not candidates:
        # A malformed writing response must not silently create an empty episode.
        candidates = draft(topic, style, duration, approved)
        audit["legacy_fallback"] = True
    strict_candidates = []
    by_id = {item["id"]: item for item in approved}
    for candidate in candidates:
        ids = candidate["fact_ids"]
        basis = "；".join(by_id[identifier]["fact"] for identifier in ids)
        strict_candidates.append({**candidate, "text": basis})
    script = check_script(strict_candidates, approved, round(duration * NARRATION_CHARS_PER_SECOND))
    proposed = {tuple(item.get("fact_ids", [item["fact_id"]])): item for item in candidates}
    for sentence in script:
        key = tuple(sentence.get("fact_ids", [sentence["fact_id"]]))
        candidate = proposed.get(key)
        if candidate and candidate.get("validation"):
            sentence["text"] = candidate["text"]
            sentence["validation"] = candidate["validation"]
        elif candidate and rewrite_supported_by_fact(candidate["text"],
                "；".join(by_id[identifier]["fact"] for identifier in key)):
            sentence["text"] = candidate["text"]
    script = merge_repeated_lead(script, by_id)
    for sentence in script:
        if (not sentence.get("validation") and 0 < len(sentence["text"]) < 100
                and sentence["text"][-1] not in "。！？.!?"):
            sentence["text"] += "。"
    script, polish_audit = polish_checked_script(script, approved)
    before_deduplication = len(script)
    script = collapse_duplicate_world_records(collapse_contained_sentences(script))
    if choose_skill(topic) == "statistics":
        seen_records = set()
        unique_script = []
        for sentence in script:
            # Polishing can replace the year with a pronoun. Use the linked,
            # verified facts so that equivalent records remain identifiable.
            keys = {distinct_fact_key(by_id[identifier]["fact"], "statistics")
                    for identifier in sentence.get("fact_ids", [sentence["fact_id"]])}
            key = next(iter(keys)) if len(keys) == 1 else ""
            if key.startswith("annual-global-temperature-record:"):
                if key in seen_records:
                    continue
                seen_records.add(key)
            unique_script.append(sentence)
        script = unique_script
    if choose_skill(topic) == "sports":
        seen_milestones = set()
        unique_script = []
        for sentence in script:
            keys = {distinct_fact_key(by_id[identifier]["fact"], "sports")
                    for identifier in sentence.get("fact_ids", [sentence["fact_id"]])}
            milestone = next(iter(keys)) if len(keys) == 1 else ""
            if milestone.startswith(("tennis-title-defense-since:", "tennis-final-result:")):
                if milestone in seen_milestones:
                    continue
                seen_milestones.add(milestone)
            unique_script.append(sentence)
        script = unique_script
        script = collapse_repeated_podium_claims(script, approved)
    script = anchor_deictic_lead(promote_core_statistic_lead(script, topic, by_id), by_id)
    polish_audit["removed_restatements"] = before_deduplication - len(script)
    return script, {"brief": brief, "writing": audit,
                    "polish": polish_audit, "checked_sentences": script}


def anchor_deictic_lead(script: list[dict], by_id: dict[str, dict] | None = None) -> list[dict]:
    """Introduce the dated event before referring to it as 'this year'."""
    if not script or not re.match(r"^(?:(?:这|那|当)一年|这是)", script[0]["text"]):
        return script
    for index, sentence in enumerate(script[1:], 1):
        if re.search(r"(?<!\d)20\d{2}年", sentence["text"]):
            return [sentence, *script[:index], *script[index + 1:]]
    if by_id:
        for identifier in script[0].get("fact_ids", [script[0]["fact_id"]]):
            fact = by_id[identifier]["fact"]
            if re.search(r"(?<!\d)20\d{2}年", fact):
                anchored = {**script[0], "text": fact.rstrip("。") + "。"}
                anchored.pop("validation", None)
                return [anchored, *script[1:]]
    return script


def promote_core_statistic_lead(script: list[dict], topic: str,
                                by_id: dict[str, dict]) -> list[dict]:
    """Lead a global temperature report with its annual result, if verified."""
    if (choose_skill(topic) != "statistics" or
            not ("全球" in topic and re.search(r"气温|温度", topic))):
        return script
    for index, sentence in enumerate(script):
        facts = (by_id[identifier]["fact"] for identifier in
                 sentence.get("fact_ids", [sentence["fact_id"]]))
        if any((year := re.search(r"20\d{2}年", fact)) and
               year[0] in sentence["text"] and
               re.search(r"最热|最暖", fact) and
               re.search(r"全球|地球|有记录以来|自18\d{2}年以来", fact) and
               not re.search(r"海洋|海面|陆地", fact) for fact in facts):
            return [sentence, *script[:index], *script[index + 1:]]
    return script


def polish_checked_script(script: list[dict], approved: list[dict]) -> tuple[list[dict], dict]:
    """Rewrite the final ordered script without changing its fact links or count.

    The writer sees the complete narration for flow. Each changed sentence is
    independently checked against its original verified facts before adoption.
    """
    if not script:
        return script, {"changed": [], "rejected": []}
    by_id = {fact["id"]: fact["fact"] for fact in approved}
    repeated_context = []
    prefixes = [re.match(r"^[\u3400-\u9fff]{2,4}在20\d{2}年[^，。]{4,40}?中", sentence["text"])
                for sentence in script]
    for match in prefixes:
        if match and sum(bool(other and other.group() == match.group()) for other in prefixes) > 1:
            if match.group() not in repeated_context:
                repeated_context.append(match.group())
    raw = writer_model_json(
        "你是中文电视新闻口播编辑。逐句润色已核实的完整稿件，让主持人读起来连贯、自然。"
        "保持原句顺序与句数，每个 index 只对应原句，不能合并、拆分、增删事实。"
        "第一句说清人物和结果。输入列出的 repeated_context 是当前稿件中反复出现的长片段；"
        "从第二句起，务必删除其中重复的年份和赛事全称，保留人物或明确指代、局次及结果。"
        "例如‘樊振东在2024年巴黎奥运会男单决赛中首局以7比11输球’改为"
        "‘首局，樊振东以7比11输球’，前提是前文已交代赛事。"
        "比分、统计值、时间关系和限定词必须准确。"
        "只可改变表达，不可加入现场描写、引语、因果、评价或新的事实。"
        "某句无法安全润色时原样返回。"
        '仅返回 JSON：{"sentences":[{"index":0,"text":"完整句。"}]}。',
        {"repeated_context": repeated_context,
         "sentences": [{"index": index, "text": sentence["text"],
                        "verified_facts": "；".join(by_id[identifier] for identifier in
                                                   sentence.get("fact_ids", [sentence["fact_id"]]))}
                       for index, sentence in enumerate(script)]},
    )
    proposals = raw.get("sentences", []) if isinstance(raw, dict) else []
    if not isinstance(proposals, list):
        proposals = []
    seen, pending, changed, rejected = set(), [], [], []
    output = [dict(sentence) for sentence in script]
    for item in proposals:
        if not isinstance(item, dict) or not isinstance(item.get("index"), int):
            continue
        index, wording = item["index"], item.get("text")
        if index in seen or not 0 <= index < len(script):
            continue
        seen.add(index)
        if not isinstance(wording, str) or not 1 <= len(wording.strip()) <= 100:
            rejected.append({"index": index, "reason": "invalid_length"})
            continue
        wording = wording.strip()
        if wording == script[index]["text"]:
            continue
        ids = script[index].get("fact_ids", [script[index]["fact_id"]])
        basis = "；".join(by_id[identifier] for identifier in ids)
        if not semantic_surface_guard(wording, basis) or any(
                marker in wording and marker not in basis for marker in '“”‘’"'):
            rejected.append({"index": index, "reason": "surface_guard_failed"})
            continue
        if rewrite_supported_by_fact(wording, basis):
            output[index]["text"] = wording
            changed.append(index)
        else:
            pending.append((index, wording, basis))
    if pending:
        verdict = model_json(
            "你是独立的新闻逐句核查员。每条候选句必须完全由该条已核实事实直接支持，"
            "逐项核查人物或指代、比赛局次、比分、时间、统计口径、结果及任何因果关系。"
            "允许上文明确的人物指代与无新事实的自然衔接；如果有含混指代或省略了"
            "该句唯一的重要结果，也判 false。新增引语、细节、评价一律 false。"
            '仅返回 JSON：{"decisions":[{"index":0,"supported":true,"reason":"依据"}]}。',
            {"context": [sentence["text"] for sentence in script],
             "items": [{"index": index, "sentence": wording, "verified_facts": basis}
                       for index, wording, basis in pending]},
        )
        decisions = {item.get("index"): item for item in verdict.get("decisions", [])
                     if isinstance(item, dict) and isinstance(item.get("index"), int)} if isinstance(verdict, dict) else {}
        for index, wording, basis in pending:
            decision = decisions.get(index, {})
            if decision.get("supported") is True:
                output[index]["text"] = wording
                output[index]["validation"] = semantic_certificate(
                    wording, basis, str(decision.get("reason", "")))
                changed.append(index)
            else:
                rejected.append({"index": index, "reason": "semantic_check_failed",
                                 "verdict": decision})
    return output, {"changed": sorted(changed), "rejected": rejected,
                    "model_response": raw}


def merge_repeated_lead(script: list[dict], by_id: dict[str, dict]) -> list[dict]:
    """Combine complementary score/date leads only after a fresh entailment check."""
    if len(script) < 2:
        return script
    left, right = script[:2]
    left_ids = left.get("fact_ids", [left["fact_id"]])
    right_ids = right.get("fact_ids", [right["fact_id"]])
    if (set(left_ids) & set(right_ids) or len(left_ids) + len(right_ids) > 2
            or not same_match_result(left["text"], right["text"])):
        return script
    ids = left_ids + right_ids
    basis = "；".join(by_id[identifier]["fact"] for identifier in ids)
    proposal = writer_model_json(
        "将两句报道同一赛果的口播合成一句自然、简洁的导语，保留全部数字、日期和奖项，"
        "不要加入新的事实或推断。仅返回 JSON：{\"text\":\"完整一句话。\"}。",
        {"first": left["text"], "second": right["text"], "verified_facts": basis},
    )
    text = proposal.get("text", "") if isinstance(proposal, dict) else ""
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 100:
        return script
    text = text.strip()
    if not semantic_surface_guard(text, basis):
        return script
    if rewrite_supported_by_fact(text, basis):
        validation = None
    else:
        decision = model_json(
            "新闻事实核查。判断句子中的每一项事实是否都由给定事实直接支持，"
            "只要增加了任何关系、因果、结果或数字就判 false。"
            '仅返回 JSON：{"supported":true,"reason":"依据"}。',
            {"sentence": text, "verified_facts": basis},
        )
        if not isinstance(decision, dict) or decision.get("supported") is not True:
            return script
        validation = semantic_certificate(text, basis, str(decision.get("reason", "")))
    merged = {"text": text, "fact_id": ids[0], "fact_ids": ids,
              "source_ids": list(dict.fromkeys(left.get("source_ids", []) + right.get("source_ids", []))),
              "fallback_fact": True}
    if validation:
        merged["validation"] = validation
    return [merged, *script[2:]]

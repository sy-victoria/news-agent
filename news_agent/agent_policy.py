"""Topic skills and bounded evidence gaps for the adapted research agent."""

from __future__ import annotations

import re


SKILLS = {
    "public_safety": ("优先核实官方预警或通报的发布时间、适用区域、已确认影响与措施。"
                      "区分预报与已发生情况；不得把旧预警写成当前状态。"),
    "sports": ("核实赛事名称、阶段、日期、对手和最终比分，再核实分局或过程。"
               "不同轮次和总比分不得混淆；奖项与里程碑须单独有证据。"),
    "statistics": ("核实指标定义、统计口径、发布机构、时间范围和单位。"
                   "比较数据时核对基期；不得把相关性写成因果。"),
    "general": ("核实事件时间、地点、主体、主要进展和已确认影响。"
                "保留未解决冲突，不把推测写成事实。"),
}


def choose_skill(topic: str) -> str:
    if re.search(r"暴雨|洪水|洪灾|洪涝|地震|台风|飓风|风暴|火灾|山火|事故|坍塌|预警|应急|灾害|停课|疏散", topic):
        return "public_safety"
    if re.search(r"奥运|比赛|决赛|半决赛|冠军|比分|联赛|体育|乒乓球", topic):
        return "sports"
    if re.search(r"统计|指数|增长率|同比|环比|GDP|人口|就业率|通胀|气温|温度|气候|碳排放|temperature|climate", topic, re.I):
        return "statistics"
    return "general"


def assess_gaps(topic: str, manifest: dict, target_chars: int) -> dict:
    """Use the current evidence ledger, never the research model's free-form report."""
    verified = [claim for claim in manifest["claims"] if claim["status"] == "verified"]
    conflicts = [claim for claim in manifest["claims"] if claim["status"] == "conflict"]
    unverified = [claim for claim in manifest["claims"] if claim["status"] == "unverified"]
    chars = sum(len(sentence["text"]) for sentence in manifest["sentences"])
    skill = choose_skill(topic)
    missing = []
    if not verified:
        missing.append("寻找至少两条独立原始出处支持的核心事实")
    if conflicts:
        missing.append("核对冲突事实的原始出处与发布时间")
    if unverified:
        missing.append("为尚未核实的关键事实寻找独立来源，无法核实则舍弃")
    facts_text = "。".join(claim["statement"] for claim in verified)
    if verified and not re.search(r"20\d{2}年|\d{1,2}月\d{1,2}日|今天|昨日|当地时间|UTC", facts_text):
        missing.append("核实事件发生或官方发布的具体时间")
    if chars < target_chars:
        missing.append("查找已有报道中遗漏的独立、可核实过程或后续进展；不要重复同一结果")
    needs_followup = len(verified) < 3 or chars < target_chars or bool(conflicts)
    return {"skill": skill, "skill_instruction": SKILLS[skill], "verified_count": len(verified),
            "conflict_count": len(conflicts), "unverified_count": len(unverified),
            "script_chars": chars, "target_chars": target_chars, "missing": missing,
            "unresolved_claims": [claim["statement"] for claim in conflicts + unverified][:12],
            "covered_claims": [claim["statement"] for claim in verified][:16],
            "needs_followup": needs_followup}


def evidence_score(gaps: dict) -> tuple[bool, bool, int, int, int]:
    """Select the revision closest to a usable draft without weakening the fact gate."""
    verified = gaps["verified_count"]
    chars = gaps["script_chars"]
    target = gaps.get("target_chars", chars or 1)
    return (verified >= 3, chars >= target, min(chars, target),
            verified, -gaps["conflict_count"])

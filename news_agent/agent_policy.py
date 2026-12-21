"""Topic skills and bounded evidence gaps for the adapted research agent."""

from __future__ import annotations

import re
from datetime import datetime, timezone


SKILLS = {
    "public_safety": ("优先核实官方预警或通报的发布时间、适用区域、已确认影响与措施。"
                      "区分预报与已发生情况；不得把旧预警写成当前状态。"),
    "sports": ("核实赛事名称、阶段、日期、对手和最终比分，再核实分局或过程。"
               "不同轮次和总比分不得混淆；奖项与里程碑须单独有证据。"),
    "statistics": ("核实指标定义、统计口径、发布机构、时间范围和单位。"
                   "比较数据时核对基期；不得把相关性写成因果。"
                   "旧年度的动态纪录须核实报告发布时间，不能冒充当前纪录。"),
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


def distinct_fact_key(statement: str, skill: str) -> str:
    """Collapse narrow, equivalent result claims while retaining separate milestones."""
    normalized = re.sub(r"\W+", "", statement).casefold()
    if skill == "statistics":
        if "南极" in statement and "海冰" in statement and re.search(r"最低|低位|纪录低", statement):
            scope = ("winter" if re.search(r"冬季|冬天|冬季最大", statement) else
                     "annual" if re.search(r"年度|全年|年平均|平均", statement) else
                     "february" if re.search(r"2月|二月", statement) else "generic")
            year = re.search(r"(20\d{2})年", statement)
            return f"antarctic-sea-ice-low:{year[1] if year else 'unspecified'}:{scope}"
        year = re.search(r"(20\d{2})年", statement)
        annual_record = re.search(
            r"最热|最暖|打破.{0,16}纪录|打破.{0,16}记录|达到历史最高纪录|"
            r"达到破纪录的高水平|(?:气温|温度).{0,24}(?:最高|峰值)", statement)
        global_scope = (re.search(r"全球|地球", statement)
                        or re.match(r"^20\d{2}年是自(?:18|19|20)\d{2}年以来最热", statement)
                        or re.match(r"^20\d{2}年(?:是|取代).{0,35}最热.{0,8}(?:一年|自然年)", statement)
                        or re.fullmatch(r"20\d{2}年是直接观测到的最热一年[。.]?", statement))
        if (year and annual_record and global_scope
                and not re.search(r"陆地|海洋|海面|国家|地区|[亚欧非美澳]洲|北极|南极|\d+(?:\.\d+)?\s*(?:摄氏度|华氏度)", statement)):
            return f"annual-global-temperature-record:{year[1]}"
    if skill == "public_safety":
        occurrence = re.fullmatch(
            r"地震发生在(20\d{2}年\d{1,2}月\d{1,2}日)(?:\d{1,2}时\d{1,2}分)?[。.]?", statement)
        if occurrence:
            return f"earthquake-occurrence-date:{occurrence[1]}"
    if skill == "sports":
        tennis = re.search(r"澳网|法网|温网|美网", statement)
        set_scores = re.findall(r"([0-7])(?:-|比|:|：)([0-7])", statement)
        winner = re.match(r"^([\u3400-\u9fff]{2,6}?)(?=在|以|击败|战胜)", statement)
        if (tennis and len(set_scores) >= 2 and winner
                and re.search(r"战胜|击败|赢得|夺冠|获胜", statement)):
            return (f"tennis-final-result:{tennis[0]}:{winner[1]}:"
                    + ":".join(left + "-" + right for left, right in set_scores))
        since = re.search(r"自(20\d{2})年(?:以来)?首位", statement)
        defended = ("卫冕" in statement or bool(re.search(
            r"连续(?:两|2)年.{0,20}(?:赢得|获得|夺得).{0,20}冠军", statement)))
        if since and tennis and defended:
            return f"tennis-title-defense-since:{tennis[0]}:{since[1]}"
    if skill != "sports" or re.search(r"首次|首位|连续|纪录|record|first", statement, re.I):
        return normalized
    athlete = (re.search(r"[A-Za-zÀ-ÿ]+(?:[- ][A-Za-zÀ-ÿ]+)+", statement)
               or re.search(r"[\u3400-\u9fff]{1,6}(?:·[\u3400-\u9fff]{1,6})+(?=在|以|的|获|夺|摘|，|。|$)", statement)
               or re.match(r"[\u3400-\u9fff]{2,4}(?=在|以|的)", statement))
    time = re.search(r"(?<!\d)(\d+\.\d{2})\s*秒", statement)
    medal = re.search(r"金牌|银牌|铜牌|冠军|亚军|季军", statement)
    if athlete and time and medal:
        placing = {"金牌": 1, "冠军": 1, "银牌": 2, "亚军": 2,
                   "铜牌": 3, "季军": 3}[medal[0]]
        surname = athlete[0].casefold().split("·")[-1]
        return f"podium:{surname}:{time[1]}:{placing}"
    return normalized


def distinct_verified_statements(statements: list[str], skill: str) -> list[str]:
    seen, result = {}, []
    for statement in statements:
        key = distinct_fact_key(statement, skill)
        if key not in seen:
            seen[key] = len(result)
            result.append(statement)
        elif len(statement) > len(result[seen[key]]):
            result[seen[key]] = statement
    if skill == "sports":
        # A set-level break does not add another event when a game-level break
        # for the same player and set is already independently verified.
        specific = set()
        for statement in result:
            match = re.search(r"^([\u3400-\u9fff]{2,6})在(首盘|第[一二三四五]盘|第二盘).{0,8}(?:第[一二三四五六七八九十]+局|首局).{0,8}破发", statement)
            if match:
                specific.add((match[1], match[2]))
        result = [statement for statement in result if not (
            (match := re.fullmatch(r"([\u3400-\u9fff]{2,6})在(首盘|第[一二三四五]盘|第二盘)比赛中实现破发[。.]?", statement))
            and (match[1], match[2]) in specific)]
    if skill == "statistics":
        specific_ice_years = {key.split(":")[1] for key in seen
                              if key.startswith("antarctic-sea-ice-low:")
                              and not key.endswith(":generic")}
        result = [statement for statement in result if not (
            (key := distinct_fact_key(statement, skill)).startswith("antarctic-sea-ice-low:")
            and key.endswith(":generic") and key.split(":")[1] in specific_ice_years)]
    return result


def core_result_verified(topic: str, statements: list[str], skill: str) -> bool:
    """A title about a sports champion needs a verified champion claim."""
    if skill == "sports" and "决赛" in topic and re.search(r"澳网|法网|温网|美网", topic):
        set_score = r"[0-7](?:-|比|:|：)[0-7]"
        return any(len(re.findall(set_score, statement)) >= 2 and re.search(
            r"战胜|击败|赢得|夺冠|卫冕|获胜", statement) for statement in statements)
    if skill != "sports" or not re.search(r"夺冠|摘金|赢得金牌|获得冠军", topic):
        return True
    prefix = re.split(r"夺冠|摘金|赢得金牌|获得冠军", topic, maxsplit=1)[0]
    subject = prefix.rsplit("决赛", 1)[-1] if "决赛" in prefix else prefix
    named_subject = subject if re.fullmatch(r"[\u3400-\u9fff·]{2,5}", subject) else ""
    return any(re.search(r"夺冠|摘金|金牌|冠军", statement)
               and (not named_subject or named_subject in statement) for statement in statements)


def historical_record_gaps(topic: str, manifest: dict, as_of_year: int) -> list[str]:
    """Require a sourced reporting date when an old annual record is narrated."""
    gaps = []
    for sentence in manifest["sentences"]:
        for claim in sentence.get("claims", []):
            if claim.get("status") != "verified":
                continue
            statement = claim["statement"]
            record = re.search(r"(?<!\d)(20\d{2})年.{0,65}(?:最热|最暖|最高|纪录|记录)", statement)
            global_scope = (re.search(r"全球|地球|自18\d{2}年以来", statement)
                            or re.search(r"全球|地球", topic))
            if (not record or int(record[1]) >= as_of_year or not global_scope
                    or re.search(r"陆地|海洋|海面|地区|国家|南极|北极|海冰", statement)):
                continue
            publication_years = {int(match[1]) for evidence in claim.get("evidence", [])
                                 if evidence.get("stance") == "supports"
                                 if (match := re.match(r"(20\d{2})", evidence.get("published_at") or ""))}
            narration = sentence["text"]
            has_reporting_context = any(
                re.search(rf"(?<!\d){year}年.{{0,16}}(?:发布|报告|通报|公布|截至)", narration)
                or re.search(rf"(?:截至|发布于|报告于)(?:(?:\d{{1,2}}月)?)(?<!\d){year}年", narration)
                for year in publication_years)
            if not has_reporting_context:
                gaps.append(statement)
    return list(dict.fromkeys(gaps))


def assess_gaps(topic: str, manifest: dict, target_chars: int,
                as_of_year: int | None = None) -> dict:
    """Use the current evidence ledger, never the research model's free-form report."""
    verified = [claim for claim in manifest["claims"] if claim["status"] == "verified"]
    conflicts = [claim for claim in manifest["claims"] if claim["status"] == "conflict"]
    unverified = [claim for claim in manifest["claims"] if claim["status"] == "unverified"]
    chars = sum(len(sentence["text"]) for sentence in manifest["sentences"])
    skill = choose_skill(topic)
    distinct = distinct_verified_statements([claim["statement"] for claim in verified], skill)
    core_result = core_result_verified(topic, [claim["statement"] for claim in verified], skill)
    historical_gaps = historical_record_gaps(
        topic, manifest, as_of_year or datetime.now(timezone.utc).year) if skill == "statistics" else []
    cited = list({claim.get("id", claim["statement"]): claim
                  for sentence in manifest["sentences"]
                  for claim in sentence.get("claims", [])
                  if claim["status"] == "verified"}.values())
    distinct_cited = distinct_verified_statements([claim["statement"] for claim in cited], skill)
    narrated_core_result = core_result_verified(topic, [sentence["text"] for sentence in manifest["sentences"]], skill)
    missing = []
    if not core_result:
        missing.append("核实选题中的冠军结果；不要用反应时间、其他名次或背景替代导语")
    elif not narrated_core_result:
        missing.append("将已核实的冠军结果写入口播导语")
    if len(distinct) < 3:
        missing.append("补足至少三条不同的、各有两条独立来源支持的核心事实")
    elif len(distinct_cited) < 3:
        missing.append("为口播关联至少三条不同的已核实事实，并核对是否实际播出")
    if conflicts:
        missing.append("核对冲突事实的原始出处与发布时间")
    if unverified:
        missing.append("为尚未核实的关键事实寻找独立来源，无法核实则舍弃")
    facts_text = "。".join(claim["statement"] for claim in verified)
    if verified and not re.search(r"20\d{2}年|\d{1,2}月\d{1,2}日|今天|昨日|当地时间|UTC", facts_text):
        missing.append("核实事件发生或官方发布的具体时间")
    if chars < target_chars:
        missing.append("查找已有报道中遗漏的独立、可核实过程或后续进展；不要重复同一结果")
    if historical_gaps:
        missing.append("历史年度纪录须在口播注明有来源支持的报告发布时间，不能写成当前仍成立的纪录")
    needs_followup = (not core_result or not narrated_core_result or len(distinct) < 3
                      or len(distinct_cited) < 3 or chars < target_chars or bool(conflicts)
                      or bool(historical_gaps))
    return {"skill": skill, "skill_instruction": SKILLS[skill], "verified_count": len(verified),
            "distinct_verified_count": len(distinct),
            "core_result_verified": core_result,
            "distinct_cited_count": len(distinct_cited),
            "core_result_narrated": narrated_core_result,
            "historical_record_gaps": historical_gaps,
            "temporal_scope_valid": not historical_gaps,
            "conflict_count": len(conflicts), "unverified_count": len(unverified),
            "script_chars": chars, "target_chars": target_chars, "missing": missing,
            "unresolved_claims": list(dict.fromkeys(
                [claim["statement"] for claim in conflicts + unverified] + historical_gaps))[:12],
            "covered_claims": distinct[:16],
            "cited_claims": distinct_cited[:16],
            "needs_followup": needs_followup}


def evidence_score(gaps: dict) -> tuple:
    """Select the revision closest to a usable draft without weakening the fact gate."""
    verified = gaps.get("distinct_verified_count", gaps["verified_count"])
    chars = gaps["script_chars"]
    target = gaps.get("target_chars", chars or 1)
    cited = gaps.get("distinct_cited_count", verified)
    return (gaps.get("core_result_verified", True) and gaps.get("core_result_narrated", True),
            verified >= 3, cited >= 3, gaps.get("temporal_scope_valid", True),
            chars >= target, min(chars, target),
            cited, verified, -gaps["conflict_count"])


def draft_gate(gaps: dict) -> bool:
    """Keep a long script from passing without its core result or distinct facts."""
    return (gaps.get("core_result_verified", True)
            and gaps.get("core_result_narrated", True)
            and gaps.get("temporal_scope_valid", True)
            and gaps.get("distinct_verified_count", gaps["verified_count"]) >= 3
            and gaps.get("distinct_cited_count", 0) >= 3
            and gaps["script_chars"] >= gaps["target_chars"])

import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from news_agent.editorial import (make_brief, write_from_brief, polish_checked_script,
                                  semantic_certificate, semantic_surface_guard,
                                  anchor_deictic_lead, promote_core_statistic_lead)
from news_agent.episode import EpisodeStore


class EditorialTests(unittest.TestCase):
    def test_composite_podium_line_prevents_repeating_single_medal(self):
        from news_agent.editorial import editorial_draft

        facts = [
            {"id": "F1", "fact": "肯尼斯·贝德纳雷克以19.62秒的成绩获得银牌。", "evidence": []},
            {"id": "F2", "fact": "诺亚·莱尔斯以19.70秒的成绩获得铜牌。", "evidence": []},
            {"id": "F3", "fact": "莱尔斯在决赛中以19.70秒的成绩获得铜牌。", "evidence": []},
        ]
        lines = [
            {"text": "贝德纳雷克获得银牌，莱尔斯获得铜牌。",
             "fact_id": "F1", "fact_ids": ["F1", "F2"]},
            {"text": facts[2]["fact"], "fact_id": "F3", "fact_ids": ["F3"]},
        ]
        with patch("news_agent.editorial.make_brief", return_value={"beats": []}), \
             patch("news_agent.editorial.write_from_brief", return_value=(lines, {})), \
             patch("news_agent.editorial.check_script", return_value=lines), \
             patch("news_agent.editorial.merge_repeated_lead", side_effect=lambda script, _: script), \
             patch("news_agent.editorial.polish_checked_script", return_value=(lines, {})):
            script, audit = editorial_draft("巴黎奥运会男子200米决赛", "flash", 60, facts)
        self.assertEqual(len(script), 1)
        self.assertEqual(script[0]["fact_ids"], ["F1", "F2"])
        self.assertEqual(audit["polish"]["removed_restatements"], 1)

    def test_tennis_title_defense_is_narrated_once(self):
        from news_agent.editorial import editorial_draft

        texts = ["萨巴伦卡是自2013年以来首位连续两年赢得澳网女单冠军的选手。",
                 "萨巴伦卡是自2013年以来首位成功卫冕澳网女单冠军的选手。"]
        facts = [{"id": f"F{i}", "fact": text, "evidence": []}
                 for i, text in enumerate(texts, 1)]
        lines = [{"text": text, "fact_id": f"F{i}", "fact_ids": [f"F{i}"]}
                 for i, text in enumerate(texts, 1)]
        with patch("news_agent.editorial.make_brief", return_value={"beats": []}), \
             patch("news_agent.editorial.write_from_brief", return_value=(lines, {})), \
             patch("news_agent.editorial.check_script", return_value=lines), \
             patch("news_agent.editorial.merge_repeated_lead", side_effect=lambda script, _: script), \
             patch("news_agent.editorial.polish_checked_script", return_value=(lines, {})):
            script, audit = editorial_draft("2024年澳网女单决赛", "flash", 60, facts)
        self.assertEqual([item["text"] for item in script], [texts[0]])
        self.assertEqual(audit["polish"]["removed_restatements"], 1)

    def test_same_tennis_final_score_is_narrated_once(self):
        from news_agent.editorial import editorial_draft

        texts = ["萨巴伦卡在澳网女单决赛中以6-3, 6-2战胜郑钦文。",
                 "萨巴伦卡以6比3、6比2战胜郑钦文，夺得澳网女单冠军。"]
        facts = [{"id": f"F{i}", "fact": text, "evidence": []}
                 for i, text in enumerate(texts, 1)]
        lines = [{"text": text, "fact_id": f"F{i}", "fact_ids": [f"F{i}"]}
                 for i, text in enumerate(texts, 1)]
        with patch("news_agent.editorial.make_brief", return_value={"beats": []}), \
             patch("news_agent.editorial.write_from_brief", return_value=(lines, {})), \
             patch("news_agent.editorial.check_script", return_value=lines), \
             patch("news_agent.editorial.merge_repeated_lead", side_effect=lambda script, _: script), \
             patch("news_agent.editorial.polish_checked_script", return_value=(lines, {})):
            script, audit = editorial_draft("2024年澳网女单决赛", "flash", 60, facts)
        self.assertEqual([item["text"] for item in script], [texts[0]])
        self.assertEqual(audit["polish"]["removed_restatements"], 1)

    def test_subjective_praise_requires_explicit_fact(self):
        self.assertFalse(semantic_surface_guard(
            "萨巴伦卡未失一盘，展现了强大的实力。", "萨巴伦卡未失一盘。"))

    def test_dated_verified_sentence_anchors_deictic_lead(self):
        lines = [
            {"text": "这一年全球气温比工业化前水平高出超过1°C。",
             "fact_id": "F1", "source_ids": ["S1", "S2"]},
            {"text": "2023年成为自1850年以来最热的一年。",
             "fact_id": "F2", "source_ids": ["S2", "S3"]},
        ]
        self.assertEqual(anchor_deictic_lead(lines), [lines[1], lines[0]])
        self.assertEqual(anchor_deictic_lead(lines[1:]), lines[1:])

    def test_unanchored_deictic_lead_restores_dated_verified_fact(self):
        sentence = {"text": "这是自1880年以来地球最热的一年。", "fact_id": "F1",
                    "validation": {"mode": "model_entailment"}}
        facts = {"F1": {"fact": "2023年是自1880年以来地球最热的一年"}}
        anchored = anchor_deictic_lead([sentence], facts)
        self.assertEqual(anchored[0]["text"], "2023年是自1880年以来地球最热的一年。")
        self.assertNotIn("validation", anchored[0])

    def test_global_temperature_result_precedes_ocean_detail(self):
        lines = [
            {"text": "2023年全球海洋表面温度达到历史最高。", "fact_id": "F1"},
            {"text": "2023年取代2016年成为有记录以来最热的年份。", "fact_id": "F2"},
        ]
        facts = {"F1": {"fact": lines[0]["text"]}, "F2": {"fact": lines[1]["text"]}}
        self.assertEqual(promote_core_statistic_lead(
            lines, "2023年全球气温报告", facts), [lines[1], lines[0]])
        self.assertEqual(promote_core_statistic_lead(
            lines, "2023年海洋温度报告", facts), lines)
        ambiguous = [lines[0], {**lines[1], "text": "这使得取代2016年成为最热的年份。"}]
        self.assertEqual(promote_core_statistic_lead(
            ambiguous, "2023年全球气温报告", facts), ambiguous)

    def test_causal_bridge_without_evidence_is_rejected(self):
        from news_agent.app import rewrite_supported_by_fact

        fact = "2023年取代2016年成为有记录以来最热的年份。"
        candidate = "这使得取代2016年成为有记录以来最热的年份。"
        self.assertFalse(semantic_surface_guard(candidate, fact))
        self.assertFalse(rewrite_supported_by_fact(candidate, fact))
        match_fact = "萨巴伦卡在首盘比赛中实现破发"
        unsupported_bridge = "萨巴伦卡在首盘比赛中实现破发，为最终胜利奠定了基础。"
        self.assertFalse(semantic_surface_guard(unsupported_bridge, match_fact))

    def test_editorial_path_removes_contained_podium_restatement(self):
        from news_agent.editorial import editorial_draft

        short = "Jasmine Camacho-Quinn以12.36秒获得铜牌。"
        fuller = "波多黎各选手Jasmine Camacho-Quinn以12.36秒获得铜牌。"
        facts = [{"id": "F1", "fact": short, "evidence": []},
                 {"id": "F2", "fact": fuller, "evidence": []}]
        lines = [{"text": short, "fact_id": "F1", "fact_ids": ["F1"]},
                 {"text": fuller, "fact_id": "F2", "fact_ids": ["F2"]}]
        with patch("news_agent.editorial.make_brief", return_value={"beats": []}), \
             patch("news_agent.editorial.write_from_brief", return_value=(lines, {})), \
             patch("news_agent.editorial.check_script", return_value=lines), \
             patch("news_agent.editorial.merge_repeated_lead", side_effect=lambda script, _: script), \
             patch("news_agent.editorial.polish_checked_script", return_value=(lines, {})):
            script, audit = editorial_draft("女子100米栏", "flash", 60, facts)
        self.assertEqual([item["text"] for item in script], [fuller])
        self.assertEqual(audit["polish"]["removed_restatements"], 1)

    def test_editorial_path_says_annual_global_record_once(self):
        from news_agent.editorial import editorial_draft

        texts = ["2024年是自1850年以来最热的一年。",
                 "2024年地球经历了有记录以来最热的一年。",
                 "2024年全球陆地表面是有记录以来最热的一年。"]
        facts = [{"id": f"F{i}", "fact": text, "evidence": []}
                 for i, text in enumerate(texts, 1)]
        lines = [{"text": text, "fact_id": f"F{i}", "fact_ids": [f"F{i}"]}
                 for i, text in enumerate(texts, 1)]
        with patch("news_agent.editorial.make_brief", return_value={"beats": []}), \
             patch("news_agent.editorial.write_from_brief", return_value=(lines, {})), \
             patch("news_agent.editorial.check_script", return_value=lines), \
             patch("news_agent.editorial.merge_repeated_lead", side_effect=lambda script, _: script), \
             patch("news_agent.editorial.polish_checked_script", return_value=(lines, {})):
            script, audit = editorial_draft("2024年全球气温", "flash", 60, facts)
        self.assertEqual([item["text"] for item in script], [texts[0], texts[2]])
        self.assertEqual(audit["polish"]["removed_restatements"], 1)

    def test_editorial_deduplicates_record_after_pronoun_polish(self):
        from news_agent.editorial import editorial_draft

        facts = [{"id": "F1", "fact": "2024年是自1850年以来最热的一年。", "evidence": []},
                 {"id": "F2", "fact": "2024年打破了2023年创下的全球气温记录。", "evidence": []},
                 {"id": "F3", "fact": "2024年全球陆地表面是有记录以来最热的一年。", "evidence": []}]
        lines = [{"text": fact["fact"], "fact_id": fact["id"], "fact_ids": [fact["id"]]}
                 for fact in facts]
        polished = [lines[0], {**lines[1], "text": "它打破了2023年创下的全球气温记录。"}, lines[2]]
        with patch("news_agent.editorial.make_brief", return_value={"beats": []}), \
             patch("news_agent.editorial.write_from_brief", return_value=(lines, {})), \
             patch("news_agent.editorial.check_script", return_value=lines), \
             patch("news_agent.editorial.merge_repeated_lead", side_effect=lambda script, _: script), \
             patch("news_agent.editorial.polish_checked_script", return_value=(polished, {})):
            script, audit = editorial_draft("2024年全球气温", "flash", 60, facts)
        self.assertEqual([item["text"] for item in script], [polished[0]["text"], polished[2]["text"]])
        self.assertEqual(audit["polish"]["removed_restatements"], 1)

    def setUp(self):
        self.facts = [
            {"id": "F1", "fact": "8月4日，甲队以3比1战胜乙队。", "evidence": [
                {"source_id": "S1", "stance": "supports"}, {"source_id": "S2", "stance": "supports"}]},
            {"id": "F2", "fact": "甲队获得冠军。", "evidence": [
                {"source_id": "S1", "stance": "supports"}, {"source_id": "S3", "stance": "supports"}]},
        ]

    def test_brief_drops_unknown_and_repeated_facts(self):
        with patch("news_agent.editorial.writer_model_json", return_value={
            "angle": "冠军结果", "beats": [
                {"purpose": "导语", "fact_ids": ["F1", "F9"]},
                {"purpose": "经过", "fact_ids": ["F1", "F2"]}]}):
            brief = make_brief("比赛", "flash", 60, self.facts)
        self.assertEqual([beat["fact_ids"] for beat in brief["beats"]], [["F1"], ["F2"]])
        self.assertEqual(brief["omitted_fact_ids"], [])

    def test_brief_restores_omitted_distinct_facts_without_repeating_same_fact(self):
        facts = [
            {"id": "F1", "fact": "萨巴伦卡以6-3、6-2战胜郑钦文。"},
            {"id": "F2", "fact": "萨巴伦卡以6-3、6-2战胜郑钦文。"},
            {"id": "F3", "fact": "萨巴伦卡在第二盘开局实现破发。"},
        ]
        with patch("news_agent.editorial.writer_model_json", return_value={
            "angle": "决赛结果", "beats": [{"purpose": "导语", "fact_ids": ["F1"]}]}):
            brief = make_brief("2024年澳网女单决赛", "flash", 60, facts)
        self.assertEqual([beat["fact_ids"] for beat in brief["beats"]], [["F1"], ["F3"]])
        self.assertEqual(brief["omitted_fact_ids"], ["F2"])

    def test_brief_excludes_broad_break_when_specific_break_is_verified(self):
        facts = [
            {"id": "F1", "fact": "萨巴伦卡以6-3、6-2战胜郑钦文。"},
            {"id": "F2", "fact": "萨巴伦卡在第二盘比赛中实现破发"},
            {"id": "F3", "fact": "萨巴伦卡在第二盘第一局实现破发"},
        ]
        with patch("news_agent.editorial.writer_model_json", return_value={
            "angle": "决赛结果", "beats": [
                {"purpose": "导语", "fact_ids": ["F1"]},
                {"purpose": "经过", "fact_ids": ["F2", "F3"]}]}):
            brief = make_brief("2024年澳网女单决赛", "flash", 60, facts)
        self.assertEqual([beat["fact_ids"] for beat in brief["beats"]], [["F1"], ["F3"]])
        self.assertEqual(brief["omitted_fact_ids"], ["F2"])

    def test_invented_detail_falls_back_to_cited_fact(self):
        brief = {"duration_seconds": 60, "beats": [{"fact_ids": ["F1"]}]}
        with patch("news_agent.editorial.writer_model_json", return_value={"sentences": [
            {"text": "甲队在加时赛中以3比1逆转乙队。", "fact_ids": ["F1"]},
            {"text": "甲队获胜。", "fact_ids": [{"bad": "id"}]},
        ]}):
            sentences, audit = write_from_brief(brief, self.facts)
        self.assertEqual(sentences[0]["text"], self.facts[0]["fact"])
        self.assertEqual(sentences[0]["source_ids"], ["S1", "S2"])
        self.assertEqual([item["reason"] for item in audit["rejected"]],
                         ["surface_guard_failed", "invalid_fact_links_or_length"])

    def test_checked_paraphrase_is_stored_and_survives_fork(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            try:
                episode, revision = store.new_episode("比赛")
                evidence = []
                for index in range(2):
                    source = store.add_source(episode, {"url": f"https://site{index}.example/report",
                        "publisher": f"site{index}", "paragraphs": [{"id": "P1", "text": self.facts[0]["fact"]}]},
                        Path(folder) / f"site{index}.html", "digest")
                    evidence.append({"source_id": source, "passage_id": "P1",
                        "quote": self.facts[0]["fact"], "stance": "supports", "origin": f"site{index}"})
                claim = store.add_claim(revision, self.facts[0]["fact"], evidence, "two sources")
                spoken = "甲队在8月4日以3比1击败乙队。"
                certificate = semantic_certificate(spoken, self.facts[0]["fact"], "direct paraphrase")
                with self.assertRaises(ValueError):
                    store.add_sentence(revision, 1, spoken, [claim])
                store.add_sentence(revision, 1, spoken, [claim], validation=certificate)
                fork = store.fork_revision(revision)
                self.assertEqual(store.manifest(fork)["sentences"][0]["text"], spoken)
                self.assertEqual(store.manifest(fork)["sentences"][0]["validation_json"],
                                 store.manifest(revision)["sentences"][0]["validation_json"])
            finally:
                store.close()

    def test_surface_guard_rejects_implied_lead_and_new_score(self):
        basis = "樊振东在第四局以11比8获胜。"
        self.assertFalse(semantic_surface_guard("樊振东扩大领先优势。", basis))
        self.assertFalse(semantic_surface_guard("全球气温进一步加剧了气候异常。", "2023年全球气温比2022年上升。"))
        self.assertFalse(semantic_surface_guard("厄尔尼诺对全球气候产生显著影响。", "2023年从拉尼娜转为厄尔尼诺。"))
        self.assertFalse(semantic_surface_guard("樊振东以12比8获胜。", basis))
        self.assertTrue(semantic_surface_guard("第四局，樊振东以11比8获胜。", basis))

    def test_final_polish_keeps_links_and_rejects_invented_score(self):
        script = [{"text": self.facts[0]["fact"], "fact_id": "F1", "source_ids": ["S1", "S2"]},
                  {"text": self.facts[1]["fact"], "fact_id": "F2", "source_ids": ["S1", "S3"]}]
        with patch("news_agent.editorial.writer_model_json", return_value={"sentences": [
                {"index": 0, "text": "8月4日，甲队以4比1战胜乙队。"},
                {"index": 1, "text": "甲队也获得冠军。"}]}) as writer:
            with patch("news_agent.editorial.model_json", return_value={"decisions": [
                    {"index": 1, "supported": True, "reason": "仅增加承接词"}]}) as checker:
                polished, audit = polish_checked_script(script, self.facts)
        self.assertEqual(polished[0], script[0])
        self.assertEqual(polished[1]["text"], "甲队也获得冠军。")
        self.assertEqual(polished[1]["fact_id"], "F2")
        self.assertEqual(polished[1]["source_ids"], ["S1", "S3"])
        self.assertEqual(audit["changed"], [1])
        self.assertEqual(writer.call_count, 1)
        self.assertEqual(checker.call_count, 1)

    def test_final_polish_requires_semantic_check_for_paraphrase(self):
        script = [{"text": self.facts[0]["fact"], "fact_id": "F1", "source_ids": ["S1", "S2"]}]
        candidate = "8月4日，甲队以3比1击败乙队。"
        with patch("news_agent.editorial.writer_model_json", return_value={
                "sentences": [{"index": 0, "text": candidate}]}):
            with patch("news_agent.editorial.model_json", return_value={
                    "decisions": [{"index": 0, "supported": True, "reason": "同义改写"}]}):
                polished, audit = polish_checked_script(script, self.facts)
        self.assertEqual(polished[0]["text"], candidate)
        self.assertEqual(polished[0]["validation"]["mode"], "model_entailment")
        self.assertEqual(audit["changed"], [0])

    def test_final_polish_identifies_repeated_event_context(self):
        prefix = "樊振东在2024年巴黎奥运会男单决赛中"
        script = [{"text": prefix + "以4比1获胜。", "fact_id": "F1"},
                  {"text": "北京时间8月4日开赛。", "fact_id": "F3"},
                  {"text": prefix + "首局以7比11失利。", "fact_id": "F2"}]
        facts = [{"id": "F1", "fact": script[0]["text"]},
                 {"id": "F2", "fact": script[2]["text"]},
                 {"id": "F3", "fact": script[1]["text"]}]
        with patch("news_agent.editorial.writer_model_json", return_value={"sentences": []}) as model:
            polish_checked_script(script, facts)
        self.assertEqual(model.call_args.args[1]["repeated_context"], [prefix])


if __name__ == "__main__":
    unittest.main()

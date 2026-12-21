import unittest

from news_agent.agent_policy import (assess_gaps, choose_skill, distinct_verified_statements,
                                     draft_gate, evidence_score)


class AgentPolicyTests(unittest.TestCase):
    def test_global_warmest_year_wording_does_not_count_as_three_facts(self):
        statements = [
            "2024年是自1850年以来最热的一年",
            "NOAA将2024年列为自1850年以来全球温度最高的年份",
            "2024年地球表面温度为有记录以来最高",
            "2024年全球陆地表面是有记录以来最热的一年",
            "2024年全球海洋表面是有记录以来最热的一年",
        ]
        self.assertEqual(len(distinct_verified_statements(statements, "statistics")), 3)

    def test_full_and_short_athlete_names_share_one_podium_result(self):
        statements = [
            "诺亚·莱尔斯以19.70秒的成绩获得铜牌。",
            "莱尔斯在决赛中以19.70秒的成绩获得铜牌。",
        ]
        self.assertEqual(len(distinct_verified_statements(statements, "sports")), 1)

    def test_equivalent_tennis_title_defenses_count_once(self):
        from news_agent.agent_policy import distinct_verified_statements

        statements = [
            "萨巴伦卡是自2013年以来首位连续两年赢得澳网女单冠军的选手",
            "萨巴伦卡是自2013年以来首位成功卫冕澳网女单冠军的选手",
            "郑钦文在第二盘首局出现三次双误",
        ]
        self.assertEqual(len(distinct_verified_statements(statements, "sports")), 2)

    def test_tennis_final_requires_verified_score_and_winner(self):
        from news_agent.agent_policy import core_result_verified

        topic = "2024年澳网女单决赛萨巴伦卡对郑钦文"
        self.assertFalse(core_result_verified(topic, [
            "萨巴伦卡是自2013年以来首位成功卫冕澳网女单冠军的选手"], "sports"))
        self.assertTrue(core_result_verified(topic, [
            "萨巴伦卡以6比3、6比2战胜郑钦文，夺得澳网女单冠军"], "sports"))

    def test_same_tennis_final_score_is_one_result(self):
        statements = [
            "萨巴伦卡在澳网女单决赛中以6-3, 6-2战胜郑钦文",
            "萨巴伦卡以6比3、6比2战胜郑钦文，夺得澳网女单冠军",
        ]
        self.assertEqual(len(distinct_verified_statements(statements, "sports")), 1)

    def test_topic_skill_and_conflict_direct_the_next_search(self):
        self.assertEqual(choose_skill("某地暴雨最新预警"), "public_safety")
        self.assertEqual(choose_skill("乒乓球男单决赛比分"), "sports")
        self.assertEqual(choose_skill("2024年全球平均气温纪录"), "statistics")
        self.assertEqual(choose_skill("2024年飓风海伦妮登陆与洪灾"), "public_safety")
        manifest = {"claims": [
            {"statement": "甲地已停课", "status": "verified"},
            {"statement": "甲地停课范围扩大", "status": "conflict"}],
            "sentences": [{"text": "甲地已停课。"}]}
        gaps = assess_gaps("甲地暴雨进展", manifest, 100)
        self.assertIn("核对冲突事实的原始出处与发布时间", gaps["missing"])
        self.assertIn("核实事件发生或官方发布的具体时间", gaps["missing"])
        self.assertEqual(gaps["unresolved_claims"], ["甲地停课范围扩大"])
        self.assertTrue(gaps["needs_followup"])

    def test_no_new_evidence_does_not_count_as_progress(self):
        first = {"verified_count": 2, "conflict_count": 1, "script_chars": 100}
        second = {"verified_count": 2, "conflict_count": 1, "script_chars": 100}
        self.assertFalse(evidence_score(second) > evidence_score(first))
        second["conflict_count"] = 0
        self.assertTrue(evidence_score(second) > evidence_score(first))

    def test_old_global_record_requires_sourced_reporting_date(self):
        claims = [
            {"id": "C1", "status": "verified",
             "statement": "2023年全球气温是自1850年以来最热的一年",
             "evidence": [{"stance": "supports", "published_at": "2024-01-12"},
                          {"stance": "supports", "published_at": "2024-01-15"}]},
            {"id": "C2", "status": "verified", "statement": "2023年气温高于工业化前水平"},
            {"id": "C3", "status": "verified", "statement": "海洋表面温度创下纪录"},
        ]
        manifest = {"claims": claims, "sentences": [
            {"text": "2023年全球气温是自1850年以来最热的一年。", "claims": [claims[0]]},
            {"text": "2023年气温高于工业化前水平。", "claims": [claims[1]]},
            {"text": "海洋表面温度创下纪录。", "claims": [claims[2]]},
        ]}
        gaps = assess_gaps("2023年全球气温报告", manifest, 20, as_of_year=2026)
        self.assertEqual(gaps["historical_record_gaps"], [claims[0]["statement"]])
        self.assertFalse(draft_gate(gaps))
        self.assertIn(claims[0]["statement"], gaps["unresolved_claims"])
        manifest["sentences"][0]["text"] = "根据2025年发布的报告，2023年全球气温是自1850年以来最热的一年。"
        self.assertFalse(draft_gate(assess_gaps("2023年全球气温报告", manifest, 20, as_of_year=2026)))
        manifest["sentences"][0]["text"] = "根据2024年发布的报告，2023年全球气温是自1850年以来最热的一年。"
        self.assertTrue(draft_gate(assess_gaps("2023年全球气温报告", manifest, 20, as_of_year=2026)))

    def test_topic_scope_catches_yearless_historical_record_sentence(self):
        claim = {"id": "C1", "status": "verified",
                 "statement": "2023年取代2016年成为有记录以来最热的年份",
                 "evidence": [{"stance": "supports", "published_at": "2024-01-12"}]}
        polar = {"id": "C2", "status": "verified",
                 "statement": "2023年南极海冰面积创下最低纪录"}
        manifest = {"claims": [claim, polar], "sentences": [
            {"text": "这使得取代2016年成为有记录以来最热的年份。", "claims": [claim]},
            {"text": "2023年南极海冰面积创下最低纪录。", "claims": [polar]},
        ]}
        gaps = assess_gaps("2024年发布的2023年全球气温报告", manifest, 0, as_of_year=2026)
        self.assertEqual(gaps["historical_record_gaps"], [claim["statement"]])

    def test_followup_selects_usable_draft_and_stops_on_unrelated_unverified_claims(self):
        short = {"verified_count": 7, "conflict_count": 0,
                 "script_chars": 49, "target_chars": 228}
        longer = {"verified_count": 5, "conflict_count": 0,
                  "script_chars": 142, "target_chars": 228}
        self.assertGreater(evidence_score(longer), evidence_score(short))
        weak = {"verified_count": 2, "conflict_count": 0,
                "script_chars": 228, "target_chars": 228}
        self.assertGreater(evidence_score(longer), evidence_score(weak))
        ready = {"claims": [{"status": "verified", "statement": f"2024年事实{i}"}
                            for i in range(3)] + [{"status": "unverified", "statement": "未核实线索"}],
                 "sentences": [{"text": "已核实事实。" * 23,
                                "claims": [{"status": "verified", "statement": f"2024年事实{i}"}
                                           for i in range(3)]}]}
        gaps = assess_gaps("体育决赛", ready, 100)
        self.assertFalse(gaps["needs_followup"])
        self.assertEqual(gaps["unverified_count"], 1)

    def test_podium_paraphrases_count_as_one_fact_for_followup(self):
        statements = ["女子100米栏决赛中，Masai Russell以12.33秒获得金牌。",
                      "美国选手Masai Russell在决赛中以12.33秒获得金牌。",
                      "Cyréna Samba-Mayela以12.34秒获得银牌。"]
        self.assertEqual(len(distinct_verified_statements(statements, "sports")), 2)
        manifest = {"claims": [{"statement": text, "status": "verified"} for text in statements],
                    "sentences": [{"text": "女子100米栏决赛。" * 30}]}
        gaps = assess_gaps("女子100米栏决赛", manifest, 100)
        self.assertEqual(gaps["verified_count"], 3)
        self.assertEqual(gaps["distinct_verified_count"], 2)
        self.assertTrue(gaps["needs_followup"])
        self.assertFalse(draft_gate(gaps))

    def test_podium_medal_and_placing_wordings_are_one_fact(self):
        statements = ["Masai Russell以12.33秒获得金牌。",
                      "Masai Russell以12.33秒获得冠军。",
                      "Cyréna Samba-Mayela以12.34秒获得银牌。",
                      "Cyréna Samba-Mayela以12.34秒获得亚军。",
                      "Jasmine Camacho-Quinn以12.36秒获得铜牌。",
                      "Jasmine Camacho-Quinn以12.36秒获得季军。"]
        self.assertEqual(len(distinct_verified_statements(statements, "sports")), 3)

    def test_transliterated_athlete_result_is_counted_once(self):
        statements = ["诺亚·莱尔斯在男子200米决赛中获得铜牌，成绩为19.70秒。",
                      "诺亚·莱尔斯在决赛中以19.70秒的成绩获得铜牌。"]
        self.assertEqual(len(distinct_verified_statements(statements, "sports")), 1)

    def test_global_record_restatements_keep_distinct_baselines_and_land(self):
        statements = ["2024年是自1850年以来最热的一年",
                      "2024年地球经历了有记录以来最热的一年",
                      "2024年的全球平均气温打破了2023年创下的纪录",
                      "2024年全球陆地表面是自记录以来最热的一年",
                      "2024年全球平均气温比20世纪基准值高出1.28摄氏度",
                      "2024年全球平均气温比1850-1900年基准值高出1.46摄氏度"]
        self.assertEqual(len(distinct_verified_statements(statements, "statistics")), 4)

    def test_frozen_news_replays_do_not_count_narrow_restatements_as_new_facts(self):
        earthquake = ["地震发生在2024年1月1日",
                      "地震发生在2024年1月1日16时10分"]
        self.assertEqual(distinct_verified_statements(earthquake, "public_safety"),
                         [earthquake[1]])

        tennis = ["萨巴伦卡在第二盘比赛中实现破发",
                  "萨巴伦卡在第二盘第一局实现破发",
                  "萨巴伦卡在第二盘第五局实现破发"]
        self.assertEqual(distinct_verified_statements(tennis, "sports"), tennis[1:])

        climate = ["2023年是自1880年以来地球最热的一年",
                   "2023年是自1880年以来最热的一年",
                   "2023年是自1850年以来地球最热的一年",
                   "2023年是自1850年以来最热的一年",
                   "2023年全球气温达到历史最高纪录",
                   "2023年全球气温达到破纪录的高水平",
                   "2023年是174年观测记录中最热的一年",
                   "2023年是有记录以来最热的一年",
                   "2023年取代2016年成为有记录以来最热的自然年",
                   "2023年是直接观测到的最热一年",
                   "2023年全球气温超过1850-1900年平均水平1.5摄氏度"]
        self.assertEqual(len(distinct_verified_statements(climate, "statistics")), 2)
        ice = ["南极海冰范围是记录以来最低的", "南极海冰在冬季达到历史最低水平",
               "南极海冰全年平均范围达到历史最低水平"]
        self.assertEqual(distinct_verified_statements(ice, "statistics"), ice[1:])

    def test_champion_title_needs_verified_champion_result(self):
        statements = ["肯尼斯·贝德纳雷克以19.62秒获得银牌",
                      "诺亚·莱尔斯以19.70秒获得铜牌",
                      "特博戈的起跑反应时间为0.162秒",
                      "贝德纳雷克的起跑反应时间为0.163秒"]
        manifest = {"claims": [{"statement": text, "status": "verified"} for text in statements],
                    "sentences": [{"text": "这些都是双源核实的事实。" * 30}]}
        gaps = assess_gaps("巴黎奥运会男子200米决赛特博戈夺冠", manifest, 100)
        self.assertEqual(gaps["distinct_verified_count"], 4)
        self.assertFalse(gaps["core_result_verified"])
        self.assertTrue(gaps["needs_followup"])
        self.assertFalse(draft_gate(gaps))
        manifest["claims"].append({"statement": "诺亚·莱尔斯夺冠", "status": "verified"})
        wrong_winner = assess_gaps("巴黎奥运会男子200米决赛特博戈夺冠", manifest, 100)
        self.assertFalse(wrong_winner["core_result_verified"])
        manifest["claims"].append({"statement": "特博戈以19.46秒夺冠", "status": "verified"})
        manifest["sentences"][0]["claims"] = manifest["claims"]
        unspoken_winner = assess_gaps("巴黎奥运会男子200米决赛特博戈夺冠", manifest, 100)
        self.assertTrue(unspoken_winner["core_result_verified"])
        self.assertFalse(unspoken_winner["core_result_narrated"])
        self.assertFalse(draft_gate(unspoken_winner))
        manifest["sentences"][0]["text"] = "特博戈以19.46秒夺冠。" * 20
        complete = assess_gaps("巴黎奥运会男子200米决赛特博戈夺冠", manifest, 100)
        self.assertTrue(complete["core_result_verified"])
        self.assertTrue(draft_gate(complete))
        self.assertGreater(evidence_score(complete), evidence_score(gaps))

    def test_long_repeated_script_cannot_pass_with_unspoken_verified_facts(self):
        claims = [{"id": f"C{i}", "statement": f"2024年已核实事实{i}", "status": "verified"}
                  for i in range(3)]
        manifest = {"claims": claims,
                    "sentences": [{"text": "2024年已核实事实0。" * 20, "claims": [claims[0]]}]}
        gaps = assess_gaps("2024年统计报告", manifest, 100)
        self.assertEqual(gaps["distinct_verified_count"], 3)
        self.assertEqual(gaps["distinct_cited_count"], 1)
        self.assertFalse(draft_gate(gaps))
        manifest["sentences"] = [
            {"text": f"2024年已核实事实{i}。" * 8, "claims": [claims[i]]}
            for i in range(3)
        ]
        self.assertTrue(draft_gate(assess_gaps("2024年统计报告", manifest, 100)))


if __name__ == "__main__":
    unittest.main()

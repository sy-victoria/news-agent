import unittest

from news_agent.agent_policy import assess_gaps, choose_skill, evidence_score


class AgentPolicyTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()

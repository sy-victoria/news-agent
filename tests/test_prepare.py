import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.episode import (EpisodeStore, annual_temperature_threshold_supported,
                                explicit_quote_scope_supported,
                                forecast_quote_supports_claim, independently_supported)
from news_agent.app import (batch_source_evidence, canonical_source_quote, common_ground_claims,
                            common_ground_proposals,
                            extract_claims, focused_source_excerpt, paired_passages,
                            stage_supported, unique_claim_texts, validated_finding, verify)
from news_agent.prepare import (MAX_SOURCE_CONTEXT_CHARS, model_source_text,
                                prepare_episode, topic_focus_terms)


class PrepareTests(unittest.TestCase):
    def test_topic_dimensions_keep_late_land_and_ocean_evidence_in_pair_window(self):
        terms = topic_focus_terms("2024年全球、陆地与海洋表面气温报告")
        self.assertEqual(terms, {"land", "ocean"})
        paragraphs = [{"text": "Global surface temperature was highest. " * 180},
                      {"text": "On land, 2024 was the warmest year directly observed."},
                      {"text": "On the ocean surface, 2024 was the warmest year directly observed."}]
        excerpt = focused_source_excerpt(model_source_text(paragraphs, terms), terms)
        self.assertIn("On land, 2024", excerpt)
        self.assertIn("On the ocean surface, 2024", excerpt)

    def test_daily_temperature_exceedance_is_not_annual_exceedance(self):
        claim = "2023年全球气温比1850-1900年平均水平高出1.5°C以上"
        self.assertFalse(annual_temperature_threshold_supported(
            claim, "Close to 50% of days in 2023 were in excess of 1.5°C warmer than 1850-1900."))
        self.assertFalse(annual_temperature_threshold_supported(
            claim, "The 2023 annual mean was 1.45 °C above the 1850-1900 average."))
        self.assertTrue(annual_temperature_threshold_supported(
            claim, "The global annual average for 2023 was 1.54 °C above 1850-1900."))

    def test_candidate_budget_skips_annual_record_restatements(self):
        proposals = [
            "2023年是全球有记录以来最热的一年",
            "2023年是自1850年以来最热的一年",
            "2023年全球气温达到破纪录的高水平",
            "2023年南极海冰达到历史最低水平",
            "2023年全球海洋热含量达到历史最高水平",
        ]
        self.assertEqual(unique_claim_texts(proposals, "statistics", limit=3),
                         [proposals[0], proposals[3], proposals[4]])

    def test_transition_prior_year_and_observation_span_need_explicit_quotes(self):
        self.assertFalse(explicit_quote_scope_supported(
            "2023年从拉尼娜现象转为厄尔尼诺现象",
            "In 2023, an emerging El Niño event contributed to warmth."))
        self.assertTrue(explicit_quote_scope_supported(
            "2023年从拉尼娜现象转为厄尔尼诺现象",
            "A transition from La Niña to El Niño occurred in 2023."))
        self.assertFalse(explicit_quote_scope_supported(
            "2023年全球气温比前一年显著上升",
            "2023 exceeded the previous warmest year, 2016."))
        self.assertTrue(explicit_quote_scope_supported(
            "2023年全球气温比前一年显著上升",
            "The year-to-year increase from 2022 to 2023 was large."))
        self.assertFalse(explicit_quote_scope_supported(
            "2023年是174年观测记录中最热的一年",
            "2023 is the warmest year on record."))
        self.assertTrue(explicit_quote_scope_supported(
            "2023年是174年观测记录中最热的一年",
            "2023 was the warmest year in the 174-year observational record."))
        self.assertFalse(explicit_quote_scope_supported(
            "2024年全球海洋表面温度是自1850年以来最高的",
            "On the ocean surface, 2024 was the warmest year directly observed."))
        self.assertTrue(explicit_quote_scope_supported(
            "2024年是自1850年以来最热的一年",
            "We conclude that 2024 was the warmest year on Earth since 1850."))

    def test_forecast_of_agency_report_does_not_verify_completed_report(self):
        claim = "NOAA将2023年列为有记录以来最热的一年"
        forecast = ("Other routinely examined datasets (Berkeley Earth, GISTEMPv4, "
                    "HadCRUT5 and NOAAGlobalTempv5) are also expected to report "
                    "2023 to be the warmest year on record once their December values become available.")
        observed = "NOAA ranks 2023 as the warmest year in its global temperature record."
        self.assertFalse(forecast_quote_supports_claim(claim, forecast))
        self.assertTrue(forecast_quote_supports_claim("预计NOAA将报告2023年最热", forecast))
        sources = [
            {"id": "S1", "url": "https://climate.example/report", "text": forecast},
            {"id": "S2", "url": "https://noaa.gov/report", "text": observed},
        ]
        finding = {"quote": forecast, "stance": "supports", "origin": "climate.example"}
        self.assertIsNone(validated_finding({"fact": claim}, sources[0], finding))
        self.assertFalse(independently_supported([
            {"source_id": "S1", **finding},
            {"source_id": "S2", "quote": observed, "stance": "supports", "origin": "NOAA"}],
            {source["id"]: source["url"] for source in sources}, claim))
        checked = verify([{"fact": claim, "evidence": [
            {"source_id": "S1", **finding},
            {"source_id": "S2", "quote": observed, "stance": "supports", "origin": "NOAA"}]}], sources)
        self.assertEqual(checked[0]["status"], "unverified")

    def test_official_common_ground_keeps_exact_quoted_sources(self):
        sources = [
            {"id": "S1", "url": "https://www.ntsb.gov/report",
             "text": "The Dali struck the bridge on March 26, 2024."},
            {"id": "S2", "url": "https://governor.maryland.gov/report",
             "text": "The Dali collided with the bridge on March 26, 2024."},
        ]
        proposal = {"claims": [{"fact": "2024年3月26日Dali货轮撞击大桥",
                                "quote_a": "struck the bridge", "origin_a": "NTSB",
                                "quote_b": "collided with the bridge", "origin_b": "Maryland Governor"}]}
        with patch("news_agent.app.model_json", return_value=proposal):
            shared = common_ground_proposals(sources, "基桥事故")
        self.assertEqual(len(shared), 1)
        self.assertEqual([item["source_id"] for item in shared[0]["evidence"]], ["S1", "S2"])
        self.assertEqual([item["origin"] for item in shared[0]["evidence"]],
                         ["NTSB", "Maryland Governor"])
        self.assertEqual([item["quote"] for item in shared[0]["evidence"]],
                         [source["text"] for source in sources])

    def test_paired_official_quotes_survive_into_final_verification(self):
        sources = [
            {"id": "S1", "url": "https://www.ntsb.gov/report",
             "text": "On March 26, 2024, the Dali struck the Key Bridge."},
            {"id": "S2", "url": "https://governor.maryland.gov/report",
             "text": "On March 26, 2024, the Dali collided with the Key Bridge."},
        ]
        fact = "2024年3月26日Dali货轮撞击基桥"
        paired = {"fact": fact, "evidence": [
            {"source_id": source["id"], "quote": source["text"],
             "stance": "supports", "origin": source["url"].split("/")[2]}
            for source in sources]}

        def answer(system, payload):
            if "Judge textual entailment" in system:
                return {"verdicts": [{"id": pair["id"], "relation": "entails"}
                                     for pair in payload["pairs"]]}
            if "通读资料" in system:
                return {"facts": []}
            if "For each numbered Chinese claim" in system:
                return {"evidence": []}
            return {"facts": []}

        with patch("news_agent.app.common_ground_proposals", return_value=[paired]):
            with patch("news_agent.app.model_json", side_effect=answer):
                claims = extract_claims(sources, "巴尔的摩基桥事故")
        self.assertEqual(claims[0]["fact"], fact)
        self.assertEqual(len(claims[0]["evidence"]), 2)
        self.assertEqual(verify(claims, sources)[0]["status"], "verified")

    def test_quote_case_is_restored_from_immutable_source(self):
        source = {"id": "S1", "url": "https://example.org/report",
                  "text": "The first earthquake had a magnitude of 7.7."}
        claim = {"fact": "The first earthquake had a magnitude of 7.7."}
        finding = {"quote": "the first earthquake had a magnitude of 7.7.",
                   "stance": "supports", "origin": "agency"}
        evidence = validated_finding(claim, source, finding)
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["quote"], "The first earthquake had a magnitude of 7.7.")
        self.assertIsNone(canonical_source_quote(source["text"], "The first quake had a magnitude of 7.7."))

    def test_common_fact_excerpt_keeps_late_event_in_annual_report(self):
        text = "Annual overview.\n" + "\n".join(
            "Unrelated national statistics. " * 30 for _ in range(12))
        text += "\nHelene made landfall as a Category 4 storm in Florida."
        excerpt = focused_source_excerpt(text, {"helene", "hurricane"}, limit=3000)
        self.assertIn("Helene made landfall", excerpt)
        self.assertLessEqual(len(excerpt), 3000)

    def test_batch_matching_keeps_claim_ids_and_rejects_invented_quotes(self):
        source = {"id": "S1", "url": "https://example.org/report",
                  "text": "The report says 2024 was the warmest year on record."}
        claims = [{"fact": "2024年是有记录以来最热的一年", "evidence": []},
                  {"fact": "2023年是有记录以来最热的一年", "evidence": []}]
        response = {"evidence": [
            {"id": "C1", "quote": source["text"], "stance": "supports", "origin": "agency"},
            {"id": "C2", "quote": "fabricated", "stance": "supports", "origin": "agency"},
        ]}
        with patch("news_agent.app.model_json", return_value=response) as model:
            batch_source_evidence(source, claims, batch_size=2)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(len(claims[0]["evidence"]), 1)
        self.assertEqual(claims[1]["evidence"], [])

    def test_common_ground_requires_literal_support_in_both_sources(self):
        sources = [
            {"url": "https://a.example/report", "text": "The 2024 reading exceeded the 2023 record."},
            {"url": "https://b.example/report", "text": "Our data show 2024 exceeded the record set in 2023."},
        ]
        result = {"claims": [
            {"fact": "2024年的读数超过2023年纪录", "quote_a": sources[0]["text"],
             "quote_b": sources[1]["text"]},
            {"fact": "2024年的读数超过2022年纪录", "quote_a": sources[0]["text"],
             "quote_b": "invented quote"},
        ]}
        with patch("news_agent.app.model_json", return_value=result):
            self.assertEqual(common_ground_claims(sources, "temperature"),
                             ["2024年的读数超过2023年纪录"])

    def test_long_source_is_bounded_to_whole_passages(self):
        paragraphs = [{"text": "Lead finding. " * 300},
                      {"text": "Relevant detail. " * 300},
                      {"text": "Later section. " * 1000}]
        selected = model_source_text(paragraphs)
        self.assertLessEqual(len(selected), MAX_SOURCE_CONTEXT_CHARS)
        self.assertIn("Relevant detail.", selected)
        self.assertNotIn("Later section.", selected)

    def test_long_result_page_keeps_final_after_heats(self):
        paragraphs = [{"text": "Event: women's hurdles"}]
        paragraphs += [{"text": f"| heat {i} | runner | 12.53 | " + "detail " * 35}
                       for i in range(90)]
        paragraphs += [{"text": "Final results — 10 August 2024"},
                       {"text": "| 1 | Masai Russell | 12.33 |"},
                       {"text": "| 2 | Cyréna Samba-Mayela | 12.34 |"}]
        selected = model_source_text(paragraphs)
        self.assertLessEqual(len(selected), MAX_SOURCE_CONTEXT_CHARS)
        self.assertIn("Final results", selected)
        self.assertIn("Masai Russell", selected)

    def test_oversized_html_paragraph_can_retain_late_relevant_fact(self):
        article = "Background material. " * 1100 + "Noto earthquake occurred at 16:10 on January 1."
        selected = model_source_text([{"text": article}], {"noto"})
        self.assertLessEqual(len(selected), MAX_SOURCE_CONTEXT_CHARS)
        self.assertIn("Noto earthquake occurred at 16:10", selected)

    def test_focused_extraction_rechecks_prior_date_and_milestone(self):
        covered = ["2024年8月4日举行决赛", "这是甲职业生涯首个单打冠军", "甲以4比1获胜"]
        with patch("news_agent.app.model_json", return_value={"facts": []}):
            claims = extract_claims([], already_covered=covered)
        self.assertEqual([claim["fact"] for claim in claims], covered[:2])
        self.assertTrue(all(claim["evidence"] == [] for claim in claims))

    def test_shared_news_leads_skip_exact_reprints(self):
        left = "比赛进行到第三局时，中国选手顶住压力，以十一比九赢得这一局。"
        right = "第三局比赛中，中国选手在比分落后时顶住压力，最后以十一比九取胜。"
        self.assertEqual(paired_passages([{"text": left}, {"text": left}]), [])
        self.assertEqual(paired_passages([{"text": left}, {"text": right}]), [(left, right)])

    def test_long_article_paragraph_can_support_multiple_passage_matches(self):
        combined = "第一局中国选手落后后以七比十一告负。第二局双方战至九平，中国选手以十一比九取胜。"
        first = "第一局中国选手曾经落后，最终以七比十一输掉比赛。"
        second = "第二局双方战至九平，中国选手最后以十一比九赢得比赛。"
        matches = paired_passages([{"text": combined}, {"text": first + "\n" + second}])
        self.assertIn((combined, first), matches)
        self.assertIn((combined, second), matches)

    def test_pair_selection_covers_distinct_match_stages(self):
        first = "第一局中国选手落后后以七比十一告负。"
        second = "第二局中国选手扳回一城以十一比九获胜。"
        reports = [{"text": first + "\n" + second}, {"text":
            "第一局中国选手曾经落后，最终以七比十一输掉比赛。\n"
            "第二局中国选手追平比分，最后以十一比九赢得比赛。"}]
        matches = paired_passages(reports, limit=2)
        self.assertEqual(len(matches), 2)
        self.assertEqual({left for left, _right in matches}, {first, second})

    def test_pair_can_propose_multiple_distinct_claims(self):
        sources = [{"id": "S1", "text": "第一局开局落后，后来追平比分。"},
                   {"id": "S2", "text": "第一局开局落后，随后追平比分。"}]
        responses = [{"facts": []}, {"facts": ["选手首局开局落后", "选手随后追平比分"]}]
        responses.extend({"evidence": []} for _ in range(4))
        with patch("news_agent.app.paired_passages", return_value=[(sources[0]["text"], sources[1]["text"])]):
            with patch("news_agent.app.model_json", side_effect=responses):
                claims = extract_claims(sources)
        self.assertEqual([claim["fact"] for claim in claims], ["选手首局开局落后", "选手随后追平比分"])

    def test_match_stage_must_appear_in_the_supporting_quote(self):
        claim = "莫雷加德在半决赛中击败王楚钦"
        self.assertFalse(stage_supported(claim, "莫雷加德淘汰王楚钦后一路闯入决赛"))
        self.assertTrue(stage_supported(claim, "莫雷加德在半决赛中击败王楚钦"))
        self.assertFalse(stage_supported("莫雷加德在16强赛击败王楚钦", "莫雷加德淘汰王楚钦"))
        self.assertTrue(stage_supported("莫雷加德在16强赛击败王楚钦", "莫雷加德在16强赛击败王楚钦"))

    def test_each_source_checks_the_same_candidate_and_owns_its_citation(self):
        sources = [{"id": "S1", "url": "https://a.example", "text": "Eclipse observed on April 8."},
                   {"id": "S2", "url": "https://b.example", "text": "April 8 was eclipse day."}]
        responses = [{"facts": ["4月8日发生日食。"]},
                     {"evidence": [{"fact_id": "F1", "quote": sources[0]["text"], "stance": "supports", "origin": "A"}]},
                     {"evidence": [{"fact_id": "F1", "quote": "invented quote", "stance": "supports", "origin": "B"},
                                   {"fact_id": "F1", "source_id": "S1", "quote": sources[1]["text"],
                                    "stance": "supports", "origin": "B"}]},
                     {"verdicts": [{"id": "E1", "relation": "entails"}, {"id": "E2", "relation": "entails"}]}]
        with patch("news_agent.app.model_json", side_effect=responses) as model:
            facts = verify(extract_claims(sources), sources)
        self.assertEqual([call.args[1]["source"]["url"] for call in model.call_args_list[1:3]],
                         [source["url"] for source in sources])
        self.assertEqual(facts[0]["status"], "verified")
        self.assertEqual([item["source_id"] for item in facts[0]["evidence"]], ["S1", "S2"])
        responses[-1]["verdicts"][1]["relation"] = "insufficient"
        with patch("news_agent.app.model_json", side_effect=responses):
            facts = verify(extract_claims(sources), sources)
        self.assertEqual(facts[0]["status"], "unverified")
        responses[-1]["verdicts"][1]["relation"] = "contradicts"
        with patch("news_agent.app.model_json", side_effect=responses):
            facts = verify(extract_claims(sources), sources)
        self.assertEqual(facts[0]["status"], "unverified")

    def test_research_passages_become_linked_claim_and_sentence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            captures = root / "captures"
            captures.mkdir()
            for index in range(2):
                url = f"https://example.org/{index}"
                html = f"<article>截至十点，安置点已经开放。来源{index}</article>"
                snapshot_id = hashlib.sha256((url + html).encode("utf-8")).hexdigest()[:16]
                snapshot = {"id": snapshot_id, "url": url, "title": "安置进展",
                            "publisher": f"媒体{index}", "paragraphs": [{"id": "P1", "text": "截至十点，安置点已经开放。"}]}
                (captures / f"{snapshot_id}.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
                (captures / f"{snapshot_id}.html").write_text(html, encoding="utf-8")
            claim = {"fact": "安置点已经开放", "key": True, "evidence": [
                {"source_id": "S1", "quote": "安置点已经开放", "stance": "supports", "origin": "媒体一采访"},
                {"source_id": "S2", "quote": "安置点已经开放", "stance": "supports", "origin": "媒体二采访"}]}
            claim["evidence"].insert(1, {**claim["evidence"][0]})
            store = EpisodeStore(root / "runs")
            try:
                with patch("news_agent.prepare.extract_claims", return_value=[claim]):
                    with patch("news_agent.prepare.draft", return_value=[
                        {"text": "安置点已经开放。", "fact_id": "F1", "source_ids": ["S1", "S2"]}]):
                        with patch("news_agent.prepare.check_script", side_effect=lambda sentences, _facts, _target: sentences) as checker:
                            episode_id, revision_id = prepare_episode("安置进展", captures, store, writing_mode="legacy")
                            same_episode, next_revision = prepare_episode(
                                "安置进展", captures, store, episode_id=episode_id, writing_mode="legacy")
                self.assertEqual([call.args[2] for call in checker.call_args_list], [342, 342])
                manifest = store.manifest(revision_id)
                self.assertEqual(same_episode, episode_id)
                self.assertNotEqual(next_revision, revision_id)
                self.assertEqual(store.manifest(next_revision)["revision"]["episode_id"], episode_id)
                self.assertEqual(len(manifest["sentences"]), 1)
                self.assertEqual(manifest["sentences"][0]["claims"][0]["status"], "verified")
                self.assertEqual(len(manifest["sentences"][0]["claims"][0]["evidence"]), 2)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

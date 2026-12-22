import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.app import verify, check_script


class VerificationTests(unittest.TestCase):
    def test_tennis_service_games_do_not_support_undropped_set(self):
        from news_agent.app import tennis_set_scope_supported

        self.assertFalse(tennis_set_scope_supported(
            "萨巴伦卡在澳网决赛中未失一盘",
            "Sabalenka secured the title without dropping serve. She won 28 of 29 sets."))
        self.assertTrue(tennis_set_scope_supported(
            "萨巴伦卡在澳网决赛中未失一盘",
            "Sabalenka didn’t drop a set in her 6-3, 6-2 final win."))
        self.assertFalse(tennis_set_scope_supported(
            "萨巴伦卡在本次澳网中未失一盘",
            "Sabalenka won the final in straight sets."))
        self.assertFalse(tennis_set_scope_supported(
            "萨巴伦卡在决赛中未失一盘", "Final score: 6-3, 6-2."))

    def test_syndicated_wire_byline_corrects_publisher_origin(self):
        from news_agent.app import validated_finding

        passage = "Aryna Sabalenka beat Zheng Qinwen in the final."
        source = {"id": "S1", "text": passage, "publisher": "www.nbcsports.com",
                  "author": "Associated Press"}
        claim = {"fact": "萨巴伦卡在决赛击败郑钦文"}
        result = validated_finding(claim, source, {"quote": passage,
                                   "stance": "supports", "origin": "NBC Sports"})
        self.assertEqual(result["origin"], "Associated Press")
        observer = validated_finding(claim, source, {"quote": passage,
                                     "stance": "supports", "origin": "JMA"})
        self.assertEqual(observer["origin"], "JMA")

    def test_missing_second_source_retry_requires_saved_exact_quote(self):
        from news_agent.app import retry_missing_second_source

        anchor = "Sabalenka broke Zheng in the second game with a powerful backhand return."
        corroboration = "The No. 2-seeded Sabalenka broke Zheng's serve in the second game."
        sources = [
            {"id": "S1", "url": "https://wta.example/report", "publisher": "WTA",
             "text": anchor, "passages": [{"text": anchor}]},
            {"id": "S2", "url": "https://ap.example/report", "publisher": "AP",
             "text": "Unrelated lead.",
             "passages": [{"text": "Unrelated lead."}, {"text": corroboration}]},
        ]
        claim = {"fact": "萨巴伦卡在第二局破发郑钦文", "evidence": [
            {"source_id": "S1", "quote": anchor, "stance": "supports", "origin": "WTA"}]}
        with patch("news_agent.app.model_json", return_value={"evidence": [
                {"quote": corroboration, "stance": "supports", "origin": "AP"}]}) as model:
            retry_missing_second_source([claim], sources)
        self.assertEqual([item["source_id"] for item in claim["evidence"]], ["S1", "S2"])
        self.assertEqual(model.call_count, 1)
        self.assertEqual(model.call_args.args[1]["source"]["passages"], [corroboration])
        checked = verify([{"fact": claim["fact"], "evidence": claim["evidence"]}], sources)
        self.assertEqual(checked[0]["status"], "verified")

        claim["evidence"] = claim["evidence"][:1]
        with patch("news_agent.app.model_json", return_value={"evidence": [
                {"quote": "invented quote", "stance": "supports", "origin": "AP"}]}):
            retry_missing_second_source([claim], sources)
        self.assertEqual(len(claim["evidence"]), 1)
        with patch("news_agent.app.model_json", side_effect=ValueError("invalid JSON")):
            retry_missing_second_source([claim], sources)
        self.assertEqual(len(claim["evidence"]), 1)

    def test_retry_prioritizes_shared_outcome_and_metric_passage(self):
        from news_agent.app import retry_missing_second_source

        ocean = "On the ocean surface, 2024 was the warmest year directly observed."
        noaa = "In 2024, it was the warmest year on record for the ocean surface."
        decoys = [f"The 2024 annual climate report compares warmest regions in {year}."
                  for year in range(2018, 2024)]
        sources = [
            {"id": "S1", "url": "https://berkeleyearth.org/report", "publisher": "Berkeley Earth",
             "text": ocean, "passages": [{"text": ocean}]},
            {"id": "S2", "url": "https://noaa.gov/report", "publisher": "NOAA",
             "text": "\n".join([*decoys, noaa]),
             "passages": [{"text": text} for text in [*decoys, noaa]]},
        ]
        measurement = {"fact": "2024年海洋表面温度高出1.15°C", "evidence": [
            {"source_id": "S1", "quote": ocean, "stance": "supports", "origin": "Berkeley Earth"}]}
        record = {"fact": "2024年全球海洋表面温度为有记录以来最高", "evidence": [
            {"source_id": "S1", "quote": ocean, "stance": "supports", "origin": "Berkeley Earth"}]}

        def answer(_system, payload):
            self.assertEqual(payload["claim"], record["fact"])
            self.assertIn(noaa, payload["source"]["passages"])
            return {"evidence": [{"quote": noaa, "stance": "supports", "origin": "NOAA"}]}

        with patch("news_agent.app.model_json", side_effect=answer) as model:
            retry_missing_second_source([measurement, record], sources, limit=1)
        self.assertEqual(model.call_count, 1)
        self.assertEqual([item["source_id"] for item in record["evidence"]], ["S1", "S2"])
        self.assertEqual(len(measurement["evidence"]), 1)

    def test_retry_restores_year_from_same_saved_paragraph(self):
        from news_agent.app import retry_missing_second_source

        anchor = "On land, 2024 was the warmest year directly observed."
        paragraph = ("Temperatures over the land surface were high in 2024. "
                     "Overall, it was the warmest year on record for land as a whole.")
        conclusion = "Overall, it was the warmest year on record for land as a whole."
        sources = [
            {"id": "S1", "url": "https://a.example/report", "text": anchor,
             "passages": [{"text": anchor}]},
            {"id": "S2", "url": "https://b.example/report", "text": paragraph,
             "passages": [{"text": paragraph}]},
        ]
        claim = {"fact": "2024年全球陆地表面温度为有记录以来最高", "evidence": [
            {"source_id": "S1", "quote": anchor, "stance": "supports", "origin": "Source A"}]}
        with patch("news_agent.app.model_json", return_value={"evidence": [
                {"quote": conclusion, "stance": "supports", "origin": "Source B"}]}):
            retry_missing_second_source([claim], sources)
        self.assertEqual(claim["evidence"][-1]["quote"], paragraph)
        self.assertEqual(verify([claim], sources)[0]["status"], "verified")

    def test_official_record_paragraph_can_survive_empty_matcher_response(self):
        from news_agent.app import retry_missing_second_source

        anchor = "On the ocean surface, 2024 was the warmest year directly observed."
        official = ("The ocean surface was warmer than average in 2024. "
                    "Overall, it was the warmest year on record for the ocean surface.")
        sources = [
            {"id": "S1", "url": "https://earth.example/report", "text": anchor,
             "passages": [{"text": anchor}]},
            {"id": "S2", "url": "https://www.agency.gov/report", "publisher": "www.agency.gov",
             "text": official, "passages": [{"text": official}]},
        ]
        claim = {"fact": "2024年全球海洋表面温度为有记录以来最高", "evidence": [
            {"source_id": "S1", "quote": anchor, "stance": "supports", "origin": "Earth"}]}
        with patch("news_agent.app.model_json", return_value={"evidence": []}):
            retry_missing_second_source([claim], sources)
        self.assertEqual(claim["evidence"][-1]["quote"], official)
        self.assertEqual(verify([claim], sources)[0]["status"], "verified")

        claim["evidence"] = claim["evidence"][:1]
        sources[1]["text"] = official.replace("ocean surface.", "land surface.")
        sources[1]["passages"] = [{"text": sources[1]["text"]}]
        with patch("news_agent.app.model_json", return_value={"evidence": []}):
            retry_missing_second_source([claim], sources)
        self.assertEqual(len(claim["evidence"]), 1)

    def test_targeted_second_source_requires_model_origin_and_exact_paragraph(self):
        from news_agent.app import retry_missing_second_source

        anchor = "On the ocean surface, 2024 was the warmest year directly observed."
        passage = "On the ocean surface, 2024 was also the warmest year directly observed."
        sources = [
            {"id": "S1", "url": "https://agency.gov/report", "text": anchor,
             "passages": [{"text": anchor}]},
            {"id": "S2", "url": "https://earth.example/report", "publisher": "Earth Institute",
             "text": passage, "passages": [{"text": passage}]},
        ]
        claim = {"fact": "2024年全球海洋表面温度为有记录以来最高", "evidence": [
            {"source_id": "S1", "quote": anchor, "stance": "supports", "origin": "Agency"}]}

        def answer(system, payload):
            if "one saved paragraph" in system:
                self.assertEqual(payload["paragraph"], passage)
                return {"supported": True, "origin": "Earth Institute"}
            return {"evidence": []}

        with patch("news_agent.app.model_json", side_effect=answer) as model:
            retry_missing_second_source([claim], sources)
        self.assertEqual(model.call_count, 2)
        self.assertEqual([item["source_id"] for item in claim["evidence"]], ["S1", "S2"])
        self.assertEqual(verify([claim], sources)[0]["status"], "verified")

        claim["evidence"] = claim["evidence"][:1]
        with patch("news_agent.app.model_json", side_effect=lambda system, payload: (
                {"supported": True, "origin": ""} if "one saved paragraph" in system
                else {"evidence": []})):
            retry_missing_second_source([claim], sources)
        self.assertEqual(len(claim["evidence"]), 1)

    def test_partial_quote_cannot_support_event_year_or_worker_role(self):
        from news_agent.app import explicit_detail_supported

        self.assertFalse(explicit_detail_supported(
            "事故发生在2024年3月26日凌晨", "the early morning of March 26"))
        self.assertFalse(explicit_detail_supported(
            "六名道路维护人员在桥梁坍塌中丧生",
            "recovered all six individuals who lost their lives"))
        self.assertTrue(explicit_detail_supported(
            "六名道路维护人员在桥梁坍塌中丧生",
            "Six of the highway workers died as a result of the bridge collapse."))

    def test_empty_model_json_gets_one_bounded_retry(self):
        from news_agent.app import model_json

        settings = {"OPENAI_API_KEY": "local", "OPENAI_MODEL": "news-qwen14"}
        with patch.dict("os.environ", settings), patch("news_agent.app.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.side_effect = [
                {"choices": [{"message": {"content": ""}}]},
                {"choices": [{"message": {"content": "{\"facts\":[]}"}}]},
            ]
            self.assertEqual(model_json("check", {}), {"facts": []})
            self.assertEqual(post.call_count, 2)
        with patch.dict("os.environ", settings), patch("news_agent.app.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"choices": [{"message": {"content": ""}}]}
            with self.assertRaisesRegex(ValueError, "twice \\(empty_content:unknown\\)"):
                model_json("check", {})
            self.assertEqual(post.call_count, 2)

    def test_writer_uses_separate_gpt_profile_and_never_falls_back(self):
        from news_agent.app import model_json, writer_model_json

        local = {"OPENAI_API_KEY": "local-placeholder", "OPENAI_MODEL": "news-qwen14",
                 "OPENAI_BASE_URL": "http://127.0.0.1:28744/v1",
                 "NEWS_AGENT_DISABLE_MODEL_THINKING": "1",
                 "NEWS_AGENT_WRITER_CONFIG_FILE": str(Path(__file__).parent / "__missing_writer_config__.json")}
        with patch.dict("os.environ", local, clear=True):
            with self.assertRaisesRegex(RuntimeError, "NEWS_AGENT_WRITER_API_KEY"):
                writer_model_json("Return JSON", {})
            with patch("news_agent.app.requests.post") as post:
                post.return_value.status_code = 200
                post.return_value.json.return_value = {"choices": [{
                    "message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}
                self.assertEqual(model_json("Return JSON", {}), {"ok": True})
                self.assertEqual(post.call_args.args[0], "http://127.0.0.1:28744/v1/chat/completions")

        writer = {**local, "NEWS_AGENT_WRITER_API_KEY": "gpt-test-key",
                  "NEWS_AGENT_WRITER_MODEL": "gpt-test-writer"}
        with patch.dict("os.environ", writer, clear=True), patch("news_agent.app.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"choices": [{
                "message": {"content": '{"sentences":[]}'}, "finish_reason": "stop"}]}
            self.assertEqual(writer_model_json("Return JSON", {}), {"sentences": []})
            self.assertEqual(post.call_args.args[0], "https://api.openai.com/v1/chat/completions")
            self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer gpt-test-key")
            body = post.call_args.kwargs["json"]
            self.assertEqual(body["model"], "gpt-test-writer")
            self.assertNotIn("temperature", body)
            self.assertNotIn("chat_template_kwargs", body)
        with patch.dict("os.environ", {**writer, "NEWS_AGENT_WRITER_MODEL": "news-qwen14"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "不能与本地核查模型相同"):
                writer_model_json("Return JSON", {})

    def test_local_model_can_disable_thinking_and_bound_output(self):
        from news_agent.app import model_json

        settings = {"OPENAI_API_KEY": "local", "OPENAI_MODEL": "news-qwen14",
                    "NEWS_AGENT_DISABLE_MODEL_THINKING": "1",
                    "NEWS_AGENT_MODEL_MAX_TOKENS": "2048"}
        with patch.dict("os.environ", settings), patch("news_agent.app.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
            self.assertEqual(model_json("check", {}), {})
            body = post.call_args.kwargs["json"]
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
            self.assertEqual(body["max_tokens"], 2048)
        with patch.dict("os.environ", {**settings, "NEWS_AGENT_MODEL_MAX_TOKENS": "8193"}):
            with self.assertRaises(ValueError):
                model_json("check", {})
    def test_model_timeout_can_cover_slow_local_inference(self):
        from news_agent.app import model_json

        settings = {"OPENAI_API_KEY": "local", "OPENAI_MODEL": "news-qwen14",
                    "NEWS_AGENT_MODEL_TIMEOUT_SECONDS": "300"}
        with patch.dict("os.environ", settings), patch("news_agent.app.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"choices": [{"message": {"content": "{}"}}]}
            self.assertEqual(model_json("check", {}), {})
        self.assertEqual(post.call_args.kwargs["timeout"], 300)
        with patch.dict("os.environ", {**settings, "NEWS_AGENT_MODEL_TIMEOUT_SECONDS": "901"}):
            with self.assertRaises(ValueError):
                model_json("check", {})

    def test_champion_result_is_checked_separately_from_record(self):
        from news_agent.app import atomic_champion_result

        combined = "特博戈在巴黎奥运会男子200米决赛中以19.46秒的成绩夺冠，并创造了非洲纪录。"
        self.assertEqual(atomic_champion_result(combined),
                         "特博戈在巴黎奥运会男子200米决赛中以19.46秒的成绩夺冠")
        self.assertEqual(atomic_champion_result("特博戈以19.46秒夺冠。"),
                         "特博戈以19.46秒夺冠。")

    def test_missed_champion_quote_retry_uses_matching_original_passages(self):
        from news_agent.app import focused_claim_passages

        narrative = "Tebogo took the gold medal in an African record time of 19.46."
        source = {"passages": [{"text": "Unrelated heat result: 20.84"},
                               {"text": "| 1 | Letsile Tebogo | BOT | 19.46 |"},
                               {"text": narrative}]}
        self.assertEqual(focused_claim_passages(
            source, "特博戈在决赛以19.46秒夺冠"), [narrative, "| 1 | Letsile Tebogo | BOT | 19.46 |"])

    def test_african_record_quote_cannot_verify_world_record(self):
        from news_agent.app import record_scope_supported

        african = "Tebogo took the gold medal in an African record time of 19.46."
        result_row = "| 1 | Letsile TEBOGO | BOT | 19.46 AR | 0.162 |"
        world_claim = "特博戈以19.46秒打破世界纪录"
        self.assertFalse(record_scope_supported(world_claim, african))
        self.assertFalse(record_scope_supported(world_claim, result_row))
        self.assertTrue(record_scope_supported("特博戈以19.46秒打破非洲纪录", african))
        self.assertTrue(record_scope_supported("特博戈以19.46秒打破非洲纪录", result_row))
        self.assertTrue(record_scope_supported("悉尼打破世界纪录", "Sydney broke the world record."))
        sources = [{"id": "S1", "publisher": "athletics.example", "url": "https://athletics.example/result",
                    "text": result_row},
                   {"id": "S2", "publisher": "archive.example", "url": "https://archive.example/story",
                    "text": african}]
        candidate = {"fact": world_claim, "evidence": [
            {"source_id": "S1", "quote": result_row, "stance": "supports", "origin": "athletics.example"},
            {"source_id": "S2", "quote": african, "stance": "supports", "origin": "archive.example"}]}
        self.assertEqual(verify([candidate], sources)[0]["status"], "unverified")

    def test_final_claim_rejects_matching_rows_from_other_rounds(self):
        from news_agent.app import final_table_row_supported

        heat_row = "| 5 | Tomáš NĚMEJC | CZE | 20.84 | 0.160 |"
        watch = {"passages": [{"text": text} for text in [
            "FINAL Wind +0.4", "| 1 | Letsile TEBOGO | BOT | 19.46 | 0.162 |",
            "SEMI FINAL", "Repechage Round", "Heat 4 Wind +0.3", heat_row]]}
        claim = "汤马斯·内梅茨在男子200米决赛中以20.84秒获得第5名"
        self.assertFalse(final_table_row_supported(claim, heat_row, watch))
        self.assertTrue(final_table_row_supported(
            "特博戈在男子200米决赛中以19.46秒夺冠",
            "| 1 | Letsile TEBOGO | BOT | 19.46 | 0.162 |", watch))

        olympedia = {"passages": [{"text": text} for text in [
            "| Date | 5 August 2024 |", "| 5 | Tomáš Němejc | CZE | 20.84 | 0.160 |",
            "| Date | 8 August 2024 — 20:30 |", "| Pos | Lane | Competitor |",
            "| 1 | Letsile Tebogo | BOT | 19.46 | 0.162 |"]]}
        self.assertFalse(final_table_row_supported(
            claim, "| 5 | Tomáš Němejc | CZE | 20.84 | 0.160 |", olympedia))
        self.assertTrue(final_table_row_supported(
            "特博戈在男子200米决赛中以19.46秒夺冠",
            "| 1 | Letsile Tebogo | BOT | 19.46 | 0.162 |", olympedia))

    def test_recap_orders_date_and_game_process_before_result(self):
        from news_agent.app import lead_with_result

        lines = [{"text": text} for text in [
            "甲在第三局以11比9取胜。", "2024年8月4日甲与乙交手。",
            "甲在第三局7比3领先后被追至6比7。", "甲以4比1战胜乙夺冠。",
            "甲在第三局暂停后以11比9反超。", "甲获得职业生涯首个冠军。"]]
        self.assertEqual([line["text"] for line in lead_with_result(lines)], [
            lines[3]["text"], lines[1]["text"], lines[5]["text"],
            lines[2]["text"], lines[4]["text"], lines[0]["text"]])

    def test_verified_date_and_first_title_survive_script_shortening(self):
        from news_agent.app import retain_key_context

        facts = [
            {"id": "F1", "fact": "甲获胜", "evidence": [{"source_id": "S1", "stance": "supports"}]},
            {"id": "F2", "fact": "2024年8月4日甲与乙交手", "evidence": [
                {"source_id": "S1", "stance": "supports"}, {"source_id": "S2", "stance": "supports"}]},
            {"id": "F3", "fact": "这是甲职业生涯首个单打冠军", "evidence": [
                {"source_id": "S1", "stance": "supports"}, {"source_id": "S2", "stance": "supports"}]},
        ]
        script = [{"text": "甲获胜。", "fact_id": "F1", "source_ids": ["S1"]}]
        result = retain_key_context(script, facts)
        self.assertEqual([line["fact_id"] for line in result], ["F1", "F2", "F3"])
        self.assertEqual(retain_key_context(result, facts), result)

    def setUp(self):
        self.sources = [
            {"id": "S1", "publisher": "official.example", "text": "截至今日，共有十人获救。"},
            {"id": "S2", "publisher": "reporter.example", "text": "记者核实，截至今日，共有十人获救。"},
            {"id": "S3", "publisher": "copy.example", "text": "转发通报：截至今日，共有十人获救。另一报道说共有九人获救。"},
        ]

    def test_two_independent_origins_required(self):
        claim = {"fact": "十人获救", "evidence": [
            {"source_id": "S1", "quote": "共有十人获救", "stance": "supports", "origin": "official"},
            {"source_id": "S3", "quote": "共有十人获救", "stance": "supports", "origin": "official"}]}
        self.assertEqual(verify([claim], self.sources)[0]["status"], "unverified")
        claim["evidence"].append({"source_id": "S2", "quote": "共有十人获救", "stance": "supports", "origin": "reporter"})
        self.assertEqual(verify([claim], self.sources)[0]["status"], "verified")

    def test_capture_ids_are_not_independent_origins(self):
        claim = {"fact": "十人获救", "evidence": [
            {"source_id": sid, "origin": sid, "quote": "共有十人获救", "stance": "supports"}
            for sid in ["S1", "S2"]]}
        self.assertEqual(verify([claim], self.sources)[0]["status"], "unverified")

    def test_single_page_with_two_origins(self):
        sources = [{"id": "S1", "publisher": "example.org", "text": "A report says ten people were rescued."}]
        claim = {"fact": "Ten people were rescued", "evidence": [
            {"source_id": "S1", "quote": "ten people were rescued", "stance": "supports", "origin": "agency-a"},
            {"source_id": "S1", "quote": "ten people were rescued", "stance": "supports", "origin": "agency-b"},
        ]}
        self.assertEqual(verify([claim], sources)[0]["status"], "unverified")

    def test_identical_long_quote_is_one_origin(self):
        quote = ("记者从赛事组委会了解到，比赛自上午九点开始，来自十二个代表队的选手依次出场，"
                 "现场约有三千名观众观赛，下一站比赛仍在同一座场馆举行，门票将从明天起公开发售。")
        sources = [{"id": "S1", "publisher": "example.org", "text": quote},
                   {"id": "S2", "publisher": "example.net", "text": quote}]
        claim = {"fact": "约三千名观众到场观赛", "evidence": [
            {"source_id": "S1", "quote": quote, "stance": "supports", "origin": "origin-a"},
            {"source_id": "S2", "quote": quote, "stance": "supports", "origin": "origin-b"}]}
        self.assertEqual(verify([claim], sources)[0]["status"], "unverified")
        independent = ("本报记者在现场看到，上午开赛时看台上基本坐满，据主办方给出的数字，"
                       "当天入场观众约为三千人，这个数字与售出的门票数量大致相当，赛后仍有观众在场外停留。")
        sources[1]["text"] = independent
        self.assertGreaterEqual(len(independent), 60)
        claim["evidence"][1]["quote"] = sources[1]["text"]
        self.assertEqual(verify([claim], sources)[0]["status"], "verified")

    def test_duplicate_url_cannot_count_as_two_sources(self):
        sources = [{"id": "S1", "publisher": "example.org", "url": "https://example.org/report",
                    "text": "Ten people were rescued."},
                   {"id": "S2", "publisher": "example.org", "url": "https://example.org/report",
                    "text": "Ten people were rescued."}]
        claim = {"fact": "Ten people were rescued", "evidence": [
            {"source_id": "S1", "quote": "Ten people were rescued.", "stance": "supports", "origin": "a"},
            {"source_id": "S2", "quote": "Ten people were rescued.", "stance": "supports", "origin": "b"},
        ]}
        self.assertEqual(verify([claim], sources)[0]["status"], "unverified")

    def test_two_noaa_subagencies_do_not_count_as_independent_origins(self):
        sources = [
            {"id": "S1", "url": "https://www.ncei.noaa.gov/report",
             "text": "Helene made landfall in Florida."},
            {"id": "S2", "url": "https://www.weather.gov/report",
             "text": "Helene made landfall in Florida."},
            {"id": "S3", "url": "https://science.nasa.gov/report",
             "text": "Helene reached Florida after crossing the Gulf."},
        ]
        claim = {"fact": "Helene reached Florida", "evidence": [
            {"source_id": "S1", "quote": sources[0]["text"], "stance": "supports", "origin": "NCEI"},
            {"source_id": "S2", "quote": sources[1]["text"], "stance": "supports", "origin": "NWS"},
        ]}
        self.assertEqual(verify([claim], sources)[0]["status"], "unverified")
        claim["evidence"].append({"source_id": "S3", "quote": sources[2]["text"],
                                  "stance": "supports", "origin": "NASA"})
        self.assertEqual(verify([claim], sources)[0]["status"], "verified")

    def test_rejects_fabricated_quote_and_conflict(self):
        claim = {"fact": "十人获救", "evidence": [
            {"source_id": "S1", "quote": "实际上有二十人获救", "stance": "supports", "origin": "official"},
            {"source_id": "S2", "quote": "共有十人获救", "stance": "supports", "origin": "reporter"}]}
        self.assertEqual(verify([claim], self.sources)[0]["status"], "unverified")
        claim["evidence"][0]["quote"] = "共有十人获救"
        claim["evidence"].append({"source_id": "S3", "quote": "共有九人获救", "stance": "contradicts", "origin": "other"})
        self.assertEqual(verify([claim], self.sources)[0]["status"], "conflict")

    def test_different_temperature_measure_is_not_a_contradiction(self):
        from news_agent.app import contradiction_scope_compatible

        self.assertFalse(contradiction_scope_compatible(
            "2024年全球陆地气温比1850至1900年高出2.28摄氏度",
            "Global temperature exceeded the pre-industrial average by 1.46 C."))
        self.assertFalse(contradiction_scope_compatible(
            "2024年全球平均气温比20世纪平均值高出1.29摄氏度",
            "Global temperature exceeded the 1850-1900 average by 1.46 C."))
        self.assertTrue(contradiction_scope_compatible(
            "2024年全球陆地气温比1850至1900年高出2.28摄氏度",
            "Land temperature was 2.10 C above the 1850-1900 average."))

    def test_different_temperature_record_start_is_not_a_contradiction(self):
        from news_agent.app import contradiction_scope_compatible

        self.assertFalse(contradiction_scope_compatible(
            "2023年是自1850年以来最热的一年",
            "2023 was Earth's warmest year since 1880"))
        self.assertTrue(contradiction_scope_compatible(
            "2023年是自1850年以来最热的一年",
            "2023 was Earth's second warmest year since 1850"))

    def test_different_earthquake_times_are_not_a_contradiction(self):
        from news_agent.app import contradiction_scope_compatible

        self.assertFalse(contradiction_scope_compatible(
            "USGS在2025-03-28T06:20:52 UTC报告7.7级主震",
            "USGS reports magnitude 6.7 at 2025-03-28T06:32:04.777000+00:00 UTC, at Burma (Myanmar)."))
        self.assertFalse(contradiction_scope_compatible(
            "2025年3月28日，缅甸中部曼德勒附近发生了7.7级地震。",
            "USGS reports magnitude 6.7 at 2025-03-28T06:32:04.777000+00:00 UTC, at Burma (Myanmar)."))
        self.assertFalse(contradiction_scope_compatible(
            "缅甸地震的震级为6.7级。", "Friday's 7.7 magnitude quake")
        )
        self.assertTrue(contradiction_scope_compatible(
            "2025年3月28日，缅甸发生的第二次地震为6.4级。",
            "USGS reports magnitude 6.7 at 2025-03-28T06:32:04.777000+00:00 UTC, at Burma (Myanmar)."))
        self.assertFalse(contradiction_scope_compatible(
            "缅甸地震于2025年3月28日12:50当地时间发生。",
            "USGS reports magnitude 7.7 at 2025-03-28T06:20:52.715000+00:00 UTC, at Mandalay."))
        self.assertFalse(contradiction_scope_compatible(
            "缅甸地震震级为7.7级，发生于2025年3月28日12:50当地时间。",
            "USGS reports magnitude 7.7 at 2025-03-28T06:20:52.715000+00:00 UTC, at Mandalay."))
        self.assertTrue(contradiction_scope_compatible(
            "缅甸地震震级为7.7级，发生于2025年3月28日12:50当地时间。",
            "USGS reports magnitude 7.6 at 2025-03-28T06:20:52.715000+00:00 UTC, at Mandalay."))
        aftershock_claim = "缅甸地震后，2025年3月28日下午1:02发生了一次6.4级余震。"
        self.assertTrue(contradiction_scope_compatible(
            aftershock_claim,
            "USGS reports magnitude 6.7 at 2025-03-28T06:32:04.777000+00:00 UTC, at Burma (Myanmar)."))
        self.assertFalse(contradiction_scope_compatible(
            aftershock_claim,
            "USGS reports magnitude 7.7 at 2025-03-28T06:20:52.715000+00:00 UTC, at Mandalay."))
        self.assertFalse(contradiction_scope_compatible(
            "缅甸地震于2025年3月28日12:50当地时间发生。",
            "USGS reports magnitude 6.7 at 2025-03-28T06:32:04.777000+00:00 UTC, at Burma (Myanmar)."))
        self.assertTrue(contradiction_scope_compatible(
            "USGS在2025-03-28T06:20:52 UTC报告7.7级主震",
            "USGS reports magnitude 7.6 at 2025-03-28T06:20:52.000000+00:00 UTC, at Mandalay."))
        self.assertFalse(contradiction_scope_compatible(
            "2024年1月1日16时10分日本能登半岛发生地震",
            "USGS reports magnitude 7.5 at 2024-01-01T07:10:09+00:00 UTC, at Noto, Japan."))
        self.assertTrue(contradiction_scope_compatible(
            "2024年1月1日16时10分日本能登半岛发生7.6级地震",
            "USGS reports magnitude 7.5 at 2024-01-01T07:10:09+00:00 UTC, at Noto, Japan."))
        self.assertFalse(contradiction_scope_compatible(
            "日本气象厅报告2024年1月1日16时10分能登地震震级为7.6",
            "USGS reports magnitude 7.5 at 2024-01-01T07:10:09+00:00 UTC, at Noto, Japan."))

    def test_japanese_era_year_in_official_report_supports_gregorian_year(self):
        from news_agent.app import explicit_detail_supported
        self.assertTrue(explicit_detail_supported(
            "2024年1月1日能登半岛发生地震",
            "「令和６年能登半島地震」について １月１日16時10分発生"))
        self.assertFalse(explicit_detail_supported(
            "2023年1月1日能登半岛发生地震",
            "「令和６年能登半島地震」について １月１日16時10分発生"))

    def test_repeated_global_record_keeps_specific_yearly_fact(self):
        from news_agent.app import collapse_global_year_restatements

        lines = [{"text": "2024年地球经历了有记录以来最热的一年。"},
                 {"text": "2024年全球气温是自1850年以来最热的一年。"},
                 {"text": "2024年全球陆地气温是有记录以来最热的一年。"},
                 {"text": "2024年是自1850年以来最热的一年。"}]
        self.assertEqual(collapse_global_year_restatements(lines), lines[1:3])

    def test_precursor_rain_cannot_be_attributed_to_later_storm(self):
        from news_agent.app import causal_attribution_supported

        claim = "飓风海伦妮在9月25日开始向南部阿巴拉契亚地区带来强降雨"
        self.assertFalse(causal_attribution_supported(
            claim, "Heavy rainfall began on September 25, associated with a slow-moving front."))
        self.assertFalse(causal_attribution_supported(
            claim, "A predecessor rain event and then the main storm system brought heavy precipitation."))
        self.assertTrue(causal_attribution_supported(
            "飓风海伦妮在佛罗里达州登陆", "Helene made landfall in Florida."))
        quotes = ["Heavy rainfall began on September 25, associated with a slow-moving front.",
                  "A predecessor rain event and then the main storm system brought heavy precipitation."]
        sources = [{"id": f"S{index}", "url": url, "text": quote}
                   for index, (url, quote) in enumerate(zip(
                       ["https://www.weather.gov/report", "https://science.nasa.gov/report"],
                       quotes), 1)]
        fact = {"fact": claim, "evidence": [
            {"source_id": f"S{index}", "quote": quote, "stance": "supports", "origin": origin}
            for index, (quote, origin) in enumerate(zip(quotes, ["NWS", "NASA"]), 1)]}
        self.assertEqual(verify([fact], sources)[0]["status"], "unverified")

    @patch("news_agent.app.model_json", return_value={"decisions": [{"index": 0, "supported": False}]})
    def test_unsupported_script_sentence_removed(self, _model):
        sentence = {"text": "新增的事实。", "fact_id": "F1"}
        self.assertEqual(check_script([sentence], [{"id": "F1", "fact": "原事实"}]), [])

    def test_editor_reorders_checked_sentences_without_rewriting_evidence_links(self):
        lines = [{"text": text, "fact_id": f"F{i}"} for i, text in enumerate(["甲获胜。", "首局打平。", "甲夺冠。"])]
        facts = [{"id": s["fact_id"], "fact": s["text"]} for s in lines]
        with patch("news_agent.app.model_json", side_effect=[
            {"decisions": [{"index": i, "supported": True} for i in range(3)]},
            {"order": ["S3", "S2", "S2"]},
            {"pairs": [{"id": "P1", "relation": "different"}]},
        ]):
            self.assertEqual(check_script(lines, facts), [lines[2], lines[1], lines[0]])

    def test_restated_outcome_is_narrated_once_and_unreadable_verdicts_keep_sentences(self):
        lines = [{"text": text, "fact_id": f"F{i}"} for i, text in enumerate(
            ["甲以4比1夺冠。", "甲首局以7比11落败。", "甲在决赛中4比1战胜乙，赢得金牌。", "甲第二局以11比9取胜。"])]
        facts = [{"id": s["fact_id"], "fact": s["text"]} for s in lines]
        with patch("news_agent.app.model_json", side_effect=[
            {"decisions": [{"index": i, "supported": True} for i in range(4)]},
            {"order": ["S1", "S2", "S3", "S4"]},
            # Pairs in order: (1,2) (1,3) (1,4) (2,3) (2,4) (3,4). The unreadable P3 and P5 keep both sentences.
            {"pairs": [{"id": "P1", "relation": "different"}, {"id": "P2", "relation": "same"}, {"id": "P3"},
                       {"id": "P4", "relation": "different"}, {"relation": "same"}, {"id": "P6", "relation": "different"}]},
        ]):
            self.assertEqual(check_script(lines, facts), [lines[0], lines[1], lines[3]])

    def test_same_result_keeps_the_more_complete_verified_sentence(self):
        lines = [
            {"text": "樊振东在巴黎奥运会男单决赛中以4比1战胜莫雷加德", "fact_id": "F1"},
            {"text": "樊振东在2024年8月4日击败莫雷加德，赢得男单金牌", "fact_id": "F2"},
            {"text": "樊振东首局以7比11落败", "fact_id": "F3"},
        ]
        facts = [{"id": sentence["fact_id"], "fact": sentence["text"]} for sentence in lines]
        with patch("news_agent.app.model_json", side_effect=[
            {"decisions": [{"index": index, "supported": True} for index in range(3)]},
            {"order": ["S1", "S2", "S3"]},
            {"pairs": [
                {"id": "P1", "relation": "same", "keep": "second"},
                {"id": "P2", "relation": "different"},
                {"id": "P3", "relation": "different"},
            ]},
        ]):
            self.assertEqual(check_script(lines, facts), lines[1:])

    def test_short_model_draft_uses_remaining_verified_facts(self):
        from news_agent.app import draft

        facts = [
            {"id": "F1", "fact": "甲以四比一夺冠", "evidence": [{"source_id": "S1", "stance": "supports"}]},
            {"id": "F2", "fact": "甲首局以七比十一落败", "evidence": [{"source_id": "S2", "stance": "supports"}]},
        ]
        with patch("news_agent.app.model_json", return_value={"sentences": [
            {"text": "甲以四比一夺冠。", "fact_ids": ["F1"]},
        ]}):
            self.assertEqual(draft("决赛", "flash", 60, facts), [
                {"text": "甲以四比一夺冠。", "fact_id": "F1", "source_ids": ["S1"]},
                {"text": "甲首局以七比十一落败", "fact_id": "F2", "source_ids": ["S2"]},
            ])

    def test_unsupported_host_rewrite_falls_back_to_verified_fact(self):
        from news_agent.app import draft

        fact = "甲以四比一战胜乙。"
        with patch("news_agent.app.model_json", side_effect=[
            {"sentences": [{"text": fact, "fact_ids": ["F1"]}]},
            {"sentences": [{"fact_id": "F1", "text": "比赛现场，甲以四比一战胜乙，并创造了新的世界纪录。"}]},
            {"decisions": [{"index": 0, "supported": False}]},
        ]):
            lines = draft("决赛", "flash", 60, [{"id": "F1", "fact": fact, "evidence": []}])
            self.assertEqual(check_script(lines, [{"id": "F1", "fact": fact}])[0]["text"], fact)

    def test_exact_verified_fact_survives_model_omission(self):
        lines = [
            {"text": "甲以四比一夺冠", "fact_id": "F1"},
            {"text": "甲首局以七比十一落败", "fact_id": "F2"},
        ]
        facts = [{"id": line["fact_id"], "fact": line["text"]} for line in lines]
        with patch("news_agent.app.model_json", side_effect=[
            {"decisions": [{"index": 0, "supported": True}]},
            {"order": ["S1"]},
            {"pairs": [{"id": "P1", "relation": "different"}]},
        ]):
            self.assertEqual(check_script(lines, facts), lines)

    def test_narration_rewrite_cannot_add_match_turning_points(self):
        from news_agent.app import rewrite_supported_by_fact

        fact = "樊振东在第三局以11比9获胜。"
        self.assertFalse(rewrite_supported_by_fact(
            "第三局樊振东以11比9取胜，将比分扳平。", fact))
        fact = "樊振东在第四局以11比8获胜。"
        self.assertFalse(rewrite_supported_by_fact(
            "第四局樊振东以11比8获胜，率先取得赛点。", fact))
        self.assertFalse(rewrite_supported_by_fact(
            "第四局樊振东以11比8获胜，逐渐掌控比赛节奏。", fact))
        self.assertFalse(rewrite_supported_by_fact(
            "第四局樊振东以11比8获胜，锁定胜局。", fact))
        self.assertFalse(rewrite_supported_by_fact(
            "第四局樊振东以11比8获胜，体现出强大的心理素质。", fact))
        self.assertFalse(rewrite_supported_by_fact(
            "最终，樊振东在第四局以11比8获胜。", fact))
        self.assertTrue(rewrite_supported_by_fact(
            "甲赢得决赛，并获得金牌。", "甲赢得决赛；甲获得金牌"))

    def test_two_fact_narration_keeps_both_evidence_links(self):
        from news_agent.app import draft

        facts = [{"id": "F1", "fact": "甲以四比一赢得决赛", "evidence": [
                    {"source_id": "S1", "stance": "supports"}]},
                 {"id": "F2", "fact": "甲因此获得金牌", "evidence": [
                    {"source_id": "S2", "stance": "supports"}]}]
        with patch("news_agent.app.model_json", side_effect=[
            {"sentences": [{"text": "甲以四比一赢得决赛，并因此获得金牌。", "fact_ids": ["F1", "F2"]}]},
            {"sentences": []},
        ]):
            lines = draft("决赛", "flash", 60, facts)
        self.assertEqual(lines[0]["fact_ids"], ["F1", "F2"])
        self.assertEqual(lines[0]["source_ids"], ["S1", "S2"])

    def test_draft_reduces_two_wordings_of_same_final_result(self):
        from news_agent.app import draft

        facts = [{"id": "F1", "fact": "樊振东在巴黎奥运会男单决赛击败莫雷加德并实现大满贯",
                  "evidence": [{"source_id": "S1", "stance": "supports"}]},
                 {"id": "F2", "fact": "樊振东在巴黎奥运会男单决赛以4比1战胜莫雷加德",
                  "evidence": [{"source_id": "S2", "stance": "supports"}]}]
        with patch("news_agent.app.model_json", side_effect=[
            {"sentences": [{"text": "樊振东赢得比赛并完成大满贯。", "fact_ids": ["F1", "F2"]}]},
            {"sentences": []},
        ]):
            lines = draft("决赛", "flash", 60, facts)
        self.assertEqual(lines[0]["text"], facts[0]["fact"])
        self.assertNotIn("fact_ids", lines[0])

    def test_reverse_descriptions_of_one_game_are_not_combined(self):
        from news_agent.app import same_game_result

        self.assertTrue(same_game_result("甲在第一局以7比11输给乙", "乙在首局以11比7战胜甲"))
        self.assertFalse(same_game_result("甲在第三局以11比9获胜", "甲在第四局以11比9获胜"))
        self.assertTrue(same_game_result(
            "甲在首局7比11告负；第二局以11比9扳平大比分", "甲在第二局以11比9获胜"))

    def test_plain_score_restatement_drops_but_process_detail_remains(self):
        from news_agent.app import collapse_repeated_games

        lines = [{"text": "甲在首局7比11告负；第二局以11比9扳平大比分"},
                 {"text": "甲在第二局以11比9获胜"},
                 {"text": "第二局9比9平后甲连得2分"}]
        self.assertEqual(collapse_repeated_games(lines), [lines[0], lines[2]])

    def test_track_timing_precision_does_not_create_false_conflict(self):
        from news_agent.app import contradiction_scope_compatible

        self.assertFalse(contradiction_scope_compatible(
            "女子100米栏决赛中，Nadine Visser以12.43秒的成绩获得第四名。",
            "4 | 3 | Nadine Visser | NED | 12.425 | 0.134 |"))
        self.assertFalse(contradiction_scope_compatible(
            "Grace Stark在女子100米栏决赛中以12.43秒获得第五名。",
            "5 | 4 | Grace Stark | USA | 12.428 | 0.161 |"))
        self.assertFalse(contradiction_scope_compatible(
            "荷兰选手Nadine Visser在决赛中以12.43秒获得第四名。",
            "4 | 3 | Nadine Visser | NED | 12.425 | 0.134 |"))
        self.assertTrue(contradiction_scope_compatible(
            "Nadine Visser在女子100米栏决赛中以12.53秒获得第九名。",
            "4 | 3 | Nadine Visser | NED | 12.425 | 0.134 |"))

    def test_fuller_medal_sentence_replaces_contained_restatement(self):
        from news_agent.app import collapse_contained_sentences

        lines = [{"text": "Jasmine Camacho-Quinn以12.36秒获得铜牌。"},
                 {"text": "波多黎各选手Jasmine Camacho-Quinn以12.36秒获得铜牌。"},
                 {"text": "法国选手Cyréna Samba-Mayela以12.34秒获得银牌。"}]
        self.assertEqual(collapse_contained_sentences(lines), lines[1:])

    def test_repeated_world_record_mark_drops_without_losing_new_milestone(self):
        from news_agent.app import collapse_duplicate_world_records

        lines = [{"text": "悉尼以50.37秒刷新女子400米栏世界纪录。"},
                 {"text": "这是悉尼第六次打破女子400米栏世界纪录。"},
                 {"text": "悉尼以50.37秒夺金并打破世界纪录。"},
                 {"text": "悉尼在决赛以50.37秒打破自己的世界纪录。"}]
        self.assertEqual(collapse_duplicate_world_records(lines), [lines[1], lines[2]])

    def test_composite_line_drops_repeated_fact_not_new_process(self):
        from news_agent.app import trim_redundant_claims

        facts = [{"id": "F1", "fact": "甲在第二局以11比9获胜", "evidence": [
                     {"source_id": "S1", "stance": "supports"}]},
                 {"id": "F2", "fact": "第二局9比9平后甲连得2分", "evidence": [
                     {"source_id": "S2", "stance": "supports"}]},
                 {"id": "F3", "fact": "甲在2024年巴黎奥运会男单决赛中以11比9赢下第二局", "evidence": [
                     {"source_id": "S3", "stance": "supports"}]}]
        lines = [{"text": facts[0]["fact"], "fact_id": "F1", "source_ids": ["S1"]},
                 {"text": "第二局9比9后连得2分；甲11比9赢下该局", "fact_id": "F2",
                  "fact_ids": ["F2", "F3"], "source_ids": ["S2", "S3"]}]
        result = trim_redundant_claims(lines, facts)
        self.assertEqual([line["fact_id"] for line in result], ["F1", "F2"])
        self.assertEqual(result[1]["source_ids"], ["S2"])

    def test_composite_line_keeps_complete_verified_result(self):
        from news_agent.app import trim_redundant_claims

        facts = [
            {"id": "F1", "fact": "樊振东在男单决赛中以4比1战胜莫雷加德", "evidence": [
                {"source_id": "S1", "stance": "supports"}]},
            {"id": "F2", "fact": "樊振东在男单决赛中以4比1战胜莫雷加德，赢得金牌", "evidence": [
                {"source_id": "S2", "stance": "supports"}]},
        ]
        line = {"text": "樊振东在男单决赛中以4比1战胜莫雷加德，赢得金牌。",
                "fact_id": "F1", "fact_ids": ["F1", "F2"], "source_ids": ["S1", "S2"]}
        result = trim_redundant_claims([line], facts)
        self.assertEqual([item["fact_id"] for item in result], ["F2"])
        self.assertIn("赢得金牌", result[0]["text"])
        self.assertEqual(result[0]["source_ids"], ["S2"])

    def test_final_match_result_leads_round_recap(self):
        from news_agent.app import lead_with_result

        lines = [{"text": "甲在1/4决赛以4比3战胜乙。"},
                 {"text": "甲在决赛以4比1击败丙。"},
                 {"text": "甲在决赛第五局以11比8战胜丙。"},
                 {"text": "甲在决赛第一局以11比7战胜丙。"}]
        self.assertEqual(lead_with_result(lines)[0], lines[1])
        self.assertEqual(lead_with_result(lines), [lines[1], lines[0], lines[3], lines[2]])
        alternate = {"text": "甲在四分之一决赛战胜乙。"}
        self.assertEqual(lead_with_result([lines[3], alternate, lines[1], lines[2]]),
                         [lines[1], alternate, lines[3], lines[2]])

    def test_verified_final_score_survives_model_deduplication(self):
        from news_agent.app import retain_key_outcome

        lines = [{"text": "甲在决赛完成大满贯。", "fact_id": "F2", "source_ids": ["S2"]}]
        facts = [{"id": "F1", "fact": "甲以4比1击败乙", "evidence": [
            {"source_id": "S1", "stance": "supports"}]},
            {"id": "F2", "fact": "甲在决赛完成大满贯", "evidence": []}]
        self.assertEqual(retain_key_outcome(lines, facts)[0]["fact_id"], "F1")
        facts.append({"id": "F3", "fact": "甲以4比1击败乙，赢得金牌", "evidence": [
            {"source_id": "S3", "stance": "supports"}]})
        self.assertEqual(retain_key_outcome(lines, facts)[0]["fact_id"], "F3")

    def test_short_script_adds_only_new_verified_detail(self):
        from news_agent.app import add_uncovered_facts

        lines = [{"text": "甲以4比1战胜乙", "fact_id": "F1", "source_ids": ["S1"]}]
        facts = [{"id": "F1", "fact": lines[0]["text"], "evidence": []},
                 {"id": "F2", "fact": "甲在第五局反手直线得分", "evidence": [
                     {"source_id": "S2", "stance": "supports"}]},
                 {"id": "F3", "fact": "甲以4比1击败乙", "evidence": [
                     {"source_id": "S3", "stance": "supports"}]}]
        with patch("news_agent.app.model_json", return_value={"new_ids": ["F2"]}):
            result = add_uncovered_facts(lines, facts, 80)
        self.assertEqual([s["fact_id"] for s in result], ["F1", "F2"])

    def test_new_fact_selector_cannot_repeat_same_game_score(self):
        from news_agent.app import add_uncovered_facts

        lines = [{"text": "甲在首局以11比7战胜乙", "fact_id": "F1", "source_ids": ["S1"]}]
        facts = [{"id": "F2", "fact": "乙在第一局以7比11输给甲", "evidence": [
            {"source_id": "S2", "stance": "supports"}]}]
        with patch("news_agent.app.model_json", return_value={"new_ids": ["F2"]}):
            self.assertEqual(add_uncovered_facts(lines, facts, 80), lines)

    def test_new_fact_selector_cannot_repeat_final_win(self):
        from news_agent.app import same_match_result

        self.assertTrue(same_match_result(
            "樊振东在巴黎奥运会男单决赛以4比1击败莫雷加德",
            "樊振东在巴黎奥运会男单决赛中战胜莫雷加德"))
        self.assertFalse(same_match_result(
            "樊振东在1/4决赛击败张本智和", "樊振东在决赛以4比1击败莫雷加德"))
        self.assertTrue(same_match_result(
            "樊振东在巴黎奥运会男单决赛中击败莫雷加德，实现大满贯",
            "樊振东在巴黎奥运会男单决赛中以4比1战胜莫雷加德"))

    def test_repeated_medal_and_milestone_keep_more_complete_sentence(self):
        from news_agent.app import collapse_repeated_awards

        lines = [{"text": "樊振东以4比1击败莫雷加德，赢得男单金牌。"},
                 {"text": "樊振东赢得男单金牌。"},
                 {"text": "樊振东完成大满贯。"},
                 {"text": "樊振东完成大满贯，成为第11位达成该成就的选手。"}]
        self.assertEqual(collapse_repeated_awards(lines), [lines[0], lines[3]])

    def test_verified_quarterfinal_context_survives_final_recap(self):
        from news_agent.app import retain_earlier_round

        lines = [{"text": "甲在第一局失利", "fact_id": "F1"},
                 {"text": "甲在第二局获胜", "fact_id": "F2"}]
        facts = [{"id": "F3", "fact": "甲在四分之一决赛战胜丙", "evidence": [
            {"source_id": "S1", "stance": "supports"}]}]
        self.assertEqual(retain_earlier_round(lines, facts)[-1]["fact_id"], "F3")

    def test_career_milestone_does_not_replace_match_result(self):
        from news_agent.app import without_restatements

        lines = [{"text": "甲完成职业生涯大满贯。"}, {"text": "甲以四比一赢得决赛金牌。"}]
        with patch("news_agent.app.model_json", return_value={"pairs": [
            {"id": "P1", "relation": "same", "keep": "first"},
        ]}):
            self.assertEqual(without_restatements(lines), lines)


if __name__ == "__main__":
    unittest.main()

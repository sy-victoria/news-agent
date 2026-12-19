import contextlib
import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from news_agent.cli import main
from news_agent.episode import EpisodeStore
from news_agent.research import run


class CliTests(unittest.TestCase):
    def test_short_draft_triggers_context_recovery_without_new_urls(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "attempt"
            calls = []

            async def graph(_builder, _database, _thread, _state, _config, **_kwargs):
                captures = output / "evidence"
                captures.mkdir(exist_ok=True)
                (captures / "source.json").write_text(json.dumps({"url": "https://source.example"}))
                return {}

            def prepare(topic, _captures, store, **options):
                calls.append(options)
                return (options["episode_id"], store.new_revision(options["episode_id"])) if options.get(
                    "episode_id") else store.new_episode(topic)

            drafts = [
                {"sentences": [{"text": "已核实。" * 35,
                                "claims": [{"id": "C1", "statement": "背景事实", "status": "verified"}]}],
                 "claims": [{"id": "C1", "statement": "背景事实", "status": "verified"}]},
                {"sentences": [{"text": "已核实。" * 60,
                                "claims": [{"id": f"C{i}", "statement": item, "status": "verified"}
                                           for i, item in enumerate(("背景事实", "新增事实", "后续进展"), 1)]}],
                 "claims": [{"id": f"C{i}", "statement": item, "status": "verified"}
                            for i, item in enumerate(("背景事实", "新增事实", "后续进展"), 1)]},
            ]
            with patch("news_agent.research.invoke_checkpointed_graph", side_effect=graph):
                with patch("news_agent.research.prepare_episode", side_effect=prepare):
                    with patch("news_agent.research.EpisodeStore.manifest",
                               side_effect=[drafts[0], drafts[0], drafts[1], drafts[1]]):
                        with patch("news_agent.research.script_markdown", return_value="script"):
                            with patch("news_agent.research.verification_markdown", return_value="report"):
                                asyncio.run(run("event", output, duration=60))
            summary = json.loads((output / "research.json").read_text())
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1]["already_covered"], ["背景事实"])
            self.assertEqual(summary["status"], "awaiting_review")
            self.assertEqual(summary["script_chars"], 240)
            self.assertEqual(summary["followup"]["new_urls"], [])
            self.assertEqual(summary["revision_id"], summary["followup"]["attempted_revision"])
            trace = [json.loads(line) for line in (output / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(trace[0]["phase"], "run")
            self.assertEqual(summary["run_id"], trace[0]["run_id"])
            self.assertEqual(trace[-1]["event"], "finish")
            self.assertTrue(any(item["phase"] == "followup_graph" and item["event"] == "finish"
                                for item in trace))
            self.assertTrue(any(item["phase"] == "draft" and item["status"] == "awaiting_review"
                                for item in trace))

    def test_short_research_rechecks_saved_sources_even_without_new_urls(self):
        for found_new in [False, True]:
            with self.subTest(found_new=found_new), tempfile.TemporaryDirectory() as folder:
                output = Path(folder) / "attempt"
                seen = []
                async def graph(_builder, _database, _thread, state, _config, **_kwargs):
                    seen.append(state["messages"][0].content)
                    captures = output / "evidence"
                    captures.mkdir(exist_ok=True)
                    url = "new" if found_new and len(seen) == 2 else "original"
                    (captures / f"{url}.json").write_text(json.dumps({"url": f"https://{url}.example"}))
                    return {}
                def prepare(topic, _captures, store, *, episode_id=None, **_opts):
                    return (episode_id, store.new_revision(episode_id)) if episode_id else store.new_episode(topic)
                with patch("news_agent.research.invoke_checkpointed_graph", side_effect=graph):
                    with patch("news_agent.research.prepare_episode", side_effect=prepare) as checked:
                        asyncio.run(run("event", output))
                summary = json.loads((output / "research.json").read_text())
                self.assertEqual(len(seen), 2)
                self.assertIn("https://original.example", seen[1])
                self.assertEqual(checked.call_count, 2)
                self.assertEqual(summary["status"], "insufficient_evidence")
                self.assertEqual(summary["target_chars"], round(90 * 3.8))

    def test_unreachable_supplied_url_leaves_other_captures_available_to_research(self):
        urls = ["https://one.example/report", "https://two.example/report"]
        capture = {"id": "saved", "url": urls[1], "paragraphs": [{"id": "P1"}]}
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "attempt"
            with patch("news_agent.research.extract_article", side_effect=[TimeoutError("timeout"), capture]):
                with patch("news_agent.research.invoke_checkpointed_graph", side_effect=RuntimeError("stop at graph")) as graph:
                    with self.assertRaisesRegex(RuntimeError, "stop at graph"):
                        asyncio.run(run("event", output, source_urls=urls))
            self.assertEqual(json.loads((output / "capture_failures.json").read_text())[0]["url"], urls[0])
            prompt = graph.call_args.args[3]["messages"][0].content
            self.assertIn("saved", prompt)
            self.assertIn(urls[0], prompt)
            trace_text = (output / "trace.jsonl").read_text(encoding="utf-8")
            self.assertNotIn(urls[0], trace_text)
            self.assertNotIn("stop at graph", trace_text)
            self.assertIn('"phase":"research_graph","event":"error"', trace_text)

    def test_no_key_search_command_returns_candidates(self):
        with patch("news_agent.cli.news_search") as search:
            search.invoke.return_value = '{"candidates_only":true}'
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(["search", "weather warning", "--limit", "3"]), 0)
        self.assertIn("candidates_only", output.getvalue())

    def test_no_model_collect_command_uses_dedicated_evidence_dir(self):
        with tempfile.TemporaryDirectory() as folder:
            output_dir = Path(folder) / "captures"
            with patch("news_agent.cli.extract_article", return_value={
                "id": "saved", "url": "https://example.org/report", "paragraphs": [{}], "method": "http",
            }) as capture:
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["collect", "--url", "https://example.org/report",
                                           "--output", str(output_dir)]), 0)
            self.assertEqual(capture.call_args.args[0], "https://example.org/report")
            self.assertIn("saved", output.getvalue())
            self.assertTrue(output_dir.is_dir())

    def test_collect_records_each_source_and_continues_after_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            output_dir = Path(folder) / "captures"
            def capture(url):
                if url.endswith("blocked"):
                    raise ValueError("access challenge")
                return {"id": "saved", "url": url, "paragraphs": [{"id": "P1"}], "method": "http"}
            with patch("news_agent.cli.extract_article", side_effect=capture) as source:
                with contextlib.redirect_stdout(io.StringIO()):
                    result = main(["collect", "--url", "https://example.org/blocked",
                                   "--url", "https://other.example/report",
                                   "--url", "https://other.example/report",
                                   "--output", str(output_dir)])
            self.assertEqual(result, 1)
            self.assertEqual(source.call_count, 2)
            journal = json.loads((output_dir / "_collection" / "results.json").read_text(encoding="utf-8"))
            self.assertEqual([item["status"] for item in journal], ["failed", "captured"])
            self.assertEqual(journal[0]["detail"], "access challenge")
            self.assertEqual(journal[1]["id"], "saved")

    def test_research_uses_versioned_workflow_and_keeps_topic_separate(self):
        async def fake_research(topic, output, **options):
            self.assertEqual(topic, "Test event")
            self.assertIn("https://example.org/report", options["research_prompt"])
            self.assertEqual(options["source_urls"], ["https://example.org/report"])
            self.assertEqual(options["search_api"], "none")
            output.mkdir(parents=True)
            (output / "research.json").write_text(json.dumps({"revision_id": "fixture"}))

        with tempfile.TemporaryDirectory() as folder:
            with patch("news_agent.cli.run_research", side_effect=fake_research):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    result = main(["--runs-dir", folder, "research", "Test event", "--url",
                                   "https://example.org/report", "--search-api", "none"])
            self.assertEqual(result, 0)
            self.assertIn("fixture", output.getvalue())
            self.assertEqual(len(list((Path(folder) / "attempts").iterdir())), 1)

    def test_research_cli_can_resume_only_an_existing_attempt(self):
        async def fake_research(_topic, output, **options):
            self.assertTrue(options["resume"])
            self.assertEqual(output, attempt.resolve())
            (output / "research.json").write_text(json.dumps({"revision_id": "resumed"}), encoding="utf-8")

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            attempt = root / "attempts" / "saved"
            attempt.mkdir(parents=True)
            with patch("news_agent.cli.run_research", side_effect=fake_research) as research:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["--runs-dir", folder, "research", "Test event",
                                           "--resume-attempt", str(attempt)]), 0)
                self.assertEqual(research.call_count, 1)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    main(["--runs-dir", folder, "research", "Test event",
                          "--resume-attempt", str(root)])
                self.assertEqual(research.call_count, 1)

    def test_mark_checked_command_updates_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            _, revision_id = store.new_episode("Test event")
            store.close()
            self.assertEqual(main(["--runs-dir", folder, "mark-checked", revision_id]), 0)
            store = EpisodeStore(Path(folder))
            try:
                self.assertIsNotNone(store.manifest(revision_id)["revision"]["checked_at"])
            finally:
                store.close()

    def test_research_existing_episode_uses_saved_topic(self):
        async def fake_research(topic, output, **options):
            self.assertEqual(topic, "Flood update")
            self.assertEqual(options["episode_id"], episode_id)
            output.mkdir(parents=True)
            (output / "research.json").write_text("{}")

        with tempfile.TemporaryDirectory() as folder:
            store = EpisodeStore(Path(folder))
            episode_id, _ = store.new_episode("Flood update")
            store.close()
            with patch("news_agent.cli.run_research", side_effect=fake_research):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["--runs-dir", folder, "research", "--episode-id", episode_id]), 0)


if __name__ == "__main__":
    unittest.main()

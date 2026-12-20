import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from news_agent.episode import EpisodeStore
from news_agent.research import evidence_fingerprint, prepare_with_receipt, run
from news_agent.tool_policy import require_source_lead


class ResearchTests(unittest.TestCase):
    def test_incomplete_preparation_reuses_ids_and_removes_only_its_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            evidence = root / "evidence"
            evidence.mkdir()
            html = evidence / "source.html"
            html.write_text("<p>Evidence</p>", encoding="utf-8")
            snapshot = {"url": "https://agency.example/report", "publisher": "Agency",
                        "paragraphs": [{"id": "P1", "text": "Evidence"}]}
            (evidence / "source.json").write_text(json.dumps(snapshot), encoding="utf-8")
            receipt = root / "initial_prepare.json"
            store = EpisodeStore(root)
            calls = []
            try:
                def prepare(_topic, _folder, ledger, *, episode_id=None, **options):
                    revision_id = options["reserved_revision_id"]
                    calls.append((episode_id, revision_id,
                                  ledger.connection.execute("SELECT count(*) FROM source").fetchone()[0],
                                  ledger.connection.execute("SELECT count(*) FROM claim").fetchone()[0]))
                    ledger.add_source(episode_id, snapshot, html, "digest",
                                      preparation_key=options["preparation_key"])
                    ledger.add_claim(revision_id, "Evidence exists", [], "fixture")
                    if len(calls) == 1:
                        raise RuntimeError("interrupted during preparation")
                    return episode_id, revision_id

                with patch("news_agent.research.prepare_episode", side_effect=prepare):
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        prepare_with_receipt("Update", evidence, store, receipt,
                                             config_sha256="config", style="flash", duration=90,
                                             episode_id=None)
                    self.assertFalse(receipt.exists())
                    second = prepare_with_receipt("Update", evidence, store, receipt,
                                                  config_sha256="config", style="flash", duration=90,
                                                  episode_id=None)
                self.assertEqual(calls[0][:2], calls[1][:2])
                self.assertEqual(calls[1][2:], (0, 0))
                self.assertEqual(second, calls[0][:2])
                for table in ("episode", "revision", "source", "claim"):
                    self.assertEqual(store.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)
                self.assertTrue(receipt.is_file())
            finally:
                store.close()

    def test_resume_reuses_prepared_revision_without_duplicate_episode(self):
        class SimulatedCrash(BaseException):
            pass

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output = root / "attempt"
            url = "https://agency.example/report"
            snapshot = {"id": "saved", "url": url,
                        "paragraphs": [{"id": "P1", "text": "Evidence"}]}
            graph_calls = []

            def capture(_url):
                target = output / "evidence" / "saved.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(snapshot), encoding="utf-8")
                return snapshot

            async def graph(_builder, _database, thread, _state, _config, **_options):
                graph_calls.append(thread)
                if thread == "followup" and graph_calls.count("followup") == 1:
                    raise SimulatedCrash()
                return {}

            def prepare(_topic, _folder, _store, *, episode_id=None, **options):
                return episode_id, options["reserved_revision_id"]

            with patch("news_agent.research.extract_article", side_effect=capture) as fetch, \
                    patch("news_agent.research.invoke_checkpointed_graph", side_effect=graph), \
                    patch("news_agent.research.prepare_episode", side_effect=prepare) as prepared:
                with self.assertRaises(SimulatedCrash):
                    asyncio.run(run("Update", output, store_root=root, source_urls=[url]))
                store = EpisodeStore(root)
                try:
                    self.assertEqual(store.connection.execute("SELECT count(*) FROM episode").fetchone()[0], 1)
                    self.assertEqual(store.connection.execute("SELECT count(*) FROM revision").fetchone()[0], 1)
                finally:
                    store.close()
                asyncio.run(run("Update", output, store_root=root, source_urls=[url], resume=True))

            store = EpisodeStore(root)
            try:
                self.assertEqual(store.connection.execute("SELECT count(*) FROM episode").fetchone()[0], 1)
                self.assertEqual(store.connection.execute("SELECT count(*) FROM revision").fetchone()[0], 2)
            finally:
                store.close()
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(prepared.call_count, 2)
            self.assertEqual(graph_calls, ["research", "followup", "research", "followup"])

    def test_evidence_fingerprint_ignores_only_refetch_time(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "source.json"
            snapshot = {"url": "https://agency.example/report", "retrieved": "first",
                        "paragraphs": [{"id": "P1", "text": "Original fact"}]}
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            original = evidence_fingerprint(path)
            path.write_text(json.dumps({**snapshot, "retrieved": "second"}), encoding="utf-8")
            self.assertEqual(evidence_fingerprint(path), original)
            snapshot["paragraphs"][0]["text"] = "Changed fact"
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            self.assertNotEqual(evidence_fingerprint(path), original)

    def test_resume_uses_saved_graph_input_without_recapturing_supplied_source(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "attempt"
            url = "https://agency.example/update"
            captured = {"id": "saved", "url": url, "retrieved": "first",
                        "paragraphs": [{"id": "P1", "text": "Supported fact"}]}
            snapshot_path = output / "evidence" / "saved.json"
            graph_calls = []

            def fetch_snapshot(_url):
                snapshot_path.parent.mkdir(parents=True, exist_ok=True)
                snapshot_path.write_text(json.dumps(captured), encoding="utf-8")
                return captured

            async def graph(_builder, _database, thread, _state, _config, *, resume=False):
                graph_calls.append((thread, resume))
                if len(graph_calls) == 1:
                    snapshot_path.write_text(json.dumps({**captured, "retrieved": "second"}), encoding="utf-8")
                    raise RuntimeError("interrupted")
                return {}

            with patch("news_agent.research.extract_article", side_effect=fetch_snapshot) as fetch:
                with patch("news_agent.research.invoke_checkpointed_graph", side_effect=graph):
                    with patch("news_agent.research.prepare_episode",
                               side_effect=lambda _topic, _folder, _store, **options:
                               (options["episode_id"], options["reserved_revision_id"])):
                        with self.assertRaisesRegex(RuntimeError, "interrupted"):
                            asyncio.run(run("Update", output, source_urls=[url]))
                        asyncio.run(run("Update", output, source_urls=[url], resume=True))
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(graph_calls[:2], [("research", False), ("research", True)])
            self.assertTrue((output / "research.json").is_file())

    def test_native_web_search_cannot_bypass_captured_source_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "Only RSS or Tavily"):
                asyncio.run(run("Flood update", Path(folder) / "attempt", search_api="openai"))

    def test_historical_urls_are_context_not_reused_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = EpisodeStore(root)
            episode_id, _ = store.new_episode("Flood update")
            store.add_source(episode_id, {
                "url": "https://example.org/old", "paragraphs": [{"id": "P1", "text": "Old text"}],
            }, root / "old.html", "hash")
            store.close()
            output = root / "attempts" / "new"
            async def research_with_historical_lead(_builder, _database, _thread, _state, _config, **_kwargs):
                require_source_lead("https://example.org/old")
                return {}
            research_call = AsyncMock(side_effect=research_with_historical_lead)
            def prepare_fixture(_topic, _capture_dir, _episode_store, **options):
                return episode_id, options["reserved_revision_id"]
            with patch("news_agent.research.invoke_checkpointed_graph", research_call):
                with patch("news_agent.research.prepare_episode", side_effect=prepare_fixture):
                    asyncio.run(run("Flood update", output, store_root=root, episode_id=episode_id))
            prompt = research_call.call_args.args[3]["messages"][0].content
            self.assertIn("https://example.org/old", prompt)
            self.assertIn("not current evidence; recapture", prompt)
            self.assertTrue((output / "research.json").is_file())
            saved_result = json.loads((output / "research.json").read_text(encoding="utf-8"))
            saved_config = json.loads((output / "run_config.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_result["config_sha256"], saved_config["config_sha256"])
            self.assertIn("不可发布", (output / "candidate_script.md").read_text(encoding="utf-8"))
            self.assertIn("未核实的信息", (output / "candidate_verification.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

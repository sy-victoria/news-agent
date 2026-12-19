import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from news_agent.episode import EpisodeStore
from news_agent.research import evidence_fingerprint, run
from news_agent.tool_policy import require_source_lead


class ResearchTests(unittest.TestCase):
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
                               side_effect=lambda topic, _folder, store, **options:
                               (options["episode_id"], store.new_revision(options["episode_id"]))
                               if options.get("episode_id") else store.new_episode(topic)):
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
            def prepare_fixture(_topic, _capture_dir, episode_store, **_kwargs):
                return episode_id, episode_store.new_revision(episode_id)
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

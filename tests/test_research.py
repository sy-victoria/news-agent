import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from news_agent.episode import EpisodeStore
from news_agent.research import run


class ResearchTests(unittest.TestCase):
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
            research_call = AsyncMock(return_value={})
            with patch("news_agent.research.deep_researcher.ainvoke", research_call):
                with patch("news_agent.research.prepare_episode", return_value=(episode_id, "new-revision")):
                    asyncio.run(run("Flood update", output, store_root=root, episode_id=episode_id))
            prompt = research_call.call_args.args[0]["messages"][0].content
            self.assertIn("https://example.org/old", prompt)
            self.assertIn("not current evidence; recapture", prompt)
            self.assertTrue((output / "research.json").is_file())


if __name__ == "__main__":
    unittest.main()

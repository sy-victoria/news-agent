"""Run the adapted Open Deep Research supervisor and researcher loop."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from langchain_core.messages import HumanMessage

from open_deep_research.deep_researcher import deep_researcher
from .episode import EpisodeStore
from .prepare import prepare_episode


async def run(topic: str, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    previous_evidence_dir = os.environ.get("NEWS_AGENT_EVIDENCE_DIR")
    os.environ["NEWS_AGENT_EVIDENCE_DIR"] = str(output / "evidence")
    try:
        result = await deep_researcher.ainvoke(
            {"messages": [HumanMessage(content=topic)]},
            {"configurable": {"allow_clarification": False, "search_api": "tavily",
                              "max_researcher_iterations": 3, "max_react_tool_calls": 8}},
        )
        store = EpisodeStore(output.parent)
        try:
            episode_id, revision_id = prepare_episode(topic, output / "evidence", store)
        finally:
            store.close()
    finally:
        if previous_evidence_dir is None:
            os.environ.pop("NEWS_AGENT_EVIDENCE_DIR", None)
        else:
            os.environ["NEWS_AGENT_EVIDENCE_DIR"] = previous_evidence_dir
    (output / "research.json").write_text(
        json.dumps({"topic": topic, "brief": result.get("research_brief"),
                    "notes": result.get("notes", []), "report": result.get("final_report"),
                    "episode_id": episode_id, "revision_id": revision_id},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Open Deep Research news baseline")
    parser.add_argument("topic")
    parser.add_argument("--output", type=Path, default=Path("runs/research"))
    args = parser.parse_args()
    asyncio.run(run(args.topic, args.output))


if __name__ == "__main__":
    main()

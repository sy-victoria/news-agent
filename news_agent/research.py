"""Run the adapted Open Deep Research supervisor and researcher loop."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from langchain_core.messages import HumanMessage

from open_deep_research.deep_researcher import deep_researcher


async def run(topic: str, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    result = await deep_researcher.ainvoke(
        {"messages": [HumanMessage(content=topic)]},
        {"configurable": {"allow_clarification": False, "search_api": "tavily",
                          "max_researcher_iterations": 3, "max_react_tool_calls": 8}},
    )
    (output / "research.json").write_text(
        json.dumps({"topic": topic, "brief": result.get("research_brief"),
                    "notes": result.get("notes", []), "report": result.get("final_report")},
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

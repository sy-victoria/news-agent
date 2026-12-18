import importlib.util
import tempfile
import unittest
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from news_agent.graph_checkpoint import invoke_checkpointed_graph


def sqlite_checkpointer_available() -> bool:
    try:
        return importlib.util.find_spec("langgraph.checkpoint.sqlite") is not None
    except ModuleNotFoundError:
        return False


class GraphState(TypedDict):
    value: int


@unittest.skipUnless(sqlite_checkpointer_available(), "SQLite checkpoint dependency is not installed")
class GraphCheckpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_resume_skips_completed_node_and_finished_graph(self):
        calls = {"first": 0, "second": 0}

        async def first(state: GraphState):
            calls["first"] += 1
            return {"value": state["value"] + 1}

        async def second(state: GraphState):
            calls["second"] += 1
            if calls["second"] == 1:
                raise RuntimeError("simulated worker interruption")
            return {"value": state["value"] * 2}

        builder = StateGraph(GraphState)
        builder.add_node("first", first)
        builder.add_node("second", second)
        builder.add_edge(START, "first")
        builder.add_edge("first", "second")
        builder.add_edge("second", END)
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "graph.sqlite3"
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                await invoke_checkpointed_graph(builder, database, "job-1:research",
                                                {"value": 3}, {})
            self.assertTrue(database.is_file())
            with self.assertRaisesRegex(ValueError, "already exists"):
                await invoke_checkpointed_graph(builder, database, "job-1:research",
                                                {"value": 3}, {})
            result = await invoke_checkpointed_graph(builder, database, "job-1:research",
                                                     {"value": 3}, {}, resume=True)
            self.assertEqual(result["value"], 8)
            self.assertEqual(calls, {"first": 1, "second": 2})
            completed = await invoke_checkpointed_graph(builder, database, "job-1:research",
                                                        {"value": 999}, {}, resume=True)
            self.assertEqual(completed["value"], 8)
            self.assertEqual(calls, {"first": 1, "second": 2})

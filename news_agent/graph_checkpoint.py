"""Persist Open Deep Research graph nodes within one research attempt."""

from __future__ import annotations

import os
from pathlib import Path


async def invoke_checkpointed_graph(builder, database: Path, thread_id: str,
                                    initial_state: dict, configurable: dict,
                                    *, resume: bool = False) -> dict:
    """Start or resume one graph thread using an on-disk SQLite checkpointer.

    A resumed thread supplies ``None`` as input, so completed nodes retain
    their checkpointed output. A finished thread returns its saved final state
    without re-running any model or tool node.
    """
    if not thread_id or not isinstance(thread_id, str):
        raise ValueError("Graph thread_id is required")
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    os.environ["LANGGRAPH_STRICT_MSGPACK"] = "true"
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    config = {"configurable": {**configurable, "thread_id": thread_id}}
    async with AsyncSqliteSaver.from_conn_string(str(database)) as checkpointer:
        graph = builder.compile(checkpointer=checkpointer)
        saved = await checkpointer.aget(config)
        if saved is not None:
            if not resume:
                raise ValueError("Graph checkpoint already exists; resume the same attempt")
            snapshot = await graph.aget_state(config)
            if not snapshot.next:
                return snapshot.values
            return await graph.ainvoke(None, config)
        return await graph.ainvoke(initial_state, config)

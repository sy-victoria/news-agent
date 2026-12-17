"""Small, content-free execution traces for one research attempt."""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


_trace: ContextVar["Trace | None"] = ContextVar("news_agent_trace", default=None)


class Trace:
    def __init__(self, path: Path, run_id: str):
        self.path = path
        self.run_id = run_id
        self.lock = threading.Lock()

    def write(self, phase: str, event: str, **fields: object) -> None:
        # Only explicitly named operational fields may enter this log.
        allowed = {"duration_ms", "error_type", "revision_id", "status", "count"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"Trace fields are not approved: {sorted(unknown)}")
        record = {"run_id": self.run_id, "at": datetime.now(timezone.utc).isoformat(),
                  "phase": phase, "event": event, **fields}
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self.lock:
            with self.path.open("a", encoding="utf-8") as output:
                output.write(line)


@contextmanager
def trace_run(path: Path, *, run_id: str | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    trace = Trace(path, run_id or uuid4().hex)
    token = _trace.set(trace)
    try:
        trace.write("run", "start")
        yield trace
    except Exception as error:
        trace.write("run", "error", error_type=type(error).__name__)
        raise
    else:
        trace.write("run", "finish")
    finally:
        _trace.reset(token)


@contextmanager
def phase(name: str):
    trace = _trace.get()
    started = time.monotonic()
    if trace:
        trace.write(name, "start")
    try:
        yield
    except Exception as error:
        if trace:
            trace.write(name, "error", duration_ms=round((time.monotonic() - started) * 1000),
                        error_type=type(error).__name__)
        raise
    else:
        if trace:
            trace.write(name, "finish", duration_ms=round((time.monotonic() - started) * 1000))


def record(phase_name: str, event: str, **fields: object) -> None:
    trace = _trace.get()
    if trace:
        trace.write(phase_name, event, **fields)


def current_run_id() -> str | None:
    trace = _trace.get()
    return trace.run_id if trace else None

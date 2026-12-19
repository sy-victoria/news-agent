"""Durable local job queue for research and rendering workers."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .episode import EpisodeStore
from .production import render_revision, render_auto_imagery
from .research import run as run_research
from .operations_eval import script_fingerprint
from .app import NARRATION_CHARS_PER_SECOND
from .agent_policy import assess_gaps, draft_gate
from .run_spec import research_run_spec, verify_run_spec


def resumable_research_attempt(path: Path, payload: dict) -> bool:
    """Resume only a checkpoint bound to the current request and policy version."""
    try:
        if any(not (path / name).is_file() for name in
               ("graph_input.json", "graph_checkpoints.sqlite3", "run_config.json", "source_leads.json")):
            return False
        graph_input = json.loads((path / "graph_input.json").read_text(encoding="utf-8"))
        if not isinstance(graph_input, dict) or graph_input.get("schema_version") != 2:
            return False
        saved = json.loads((path / "run_config.json").read_text(encoding="utf-8"))
        search_api = payload.get("search_api") or ("tavily" if os.environ.get("TAVILY_API_KEY") else "none")
        expected = research_run_spec(
            payload["topic"], style=payload.get("style", "flash"),
            duration=payload.get("duration", 90), search_api=search_api,
            source_urls=payload.get("urls", []),
            source_file=Path(payload["file"]) if payload.get("file") else None,
            episode_id=payload.get("episode_id"))
        return verify_run_spec(saved) and saved == expected
    except (OSError, ValueError, TypeError, KeyError):
        return False


def reusable_research_result(root: Path, job: dict, path: Path) -> dict | None:
    """Reuse only a complete result bound to this job and its saved revision."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        payload = job["payload"]
        if (not isinstance(record, dict) or record.get("run_mode") != "autonomous_research"
                or record.get("topic") != payload["topic"]
                or record.get("target_chars") != round(payload.get("duration", 90) * NARRATION_CHARS_PER_SECOND)
                or record.get("status") not in {"awaiting_review", "short_script_needs_research",
                                                "insufficient_evidence", "no_supported_sentences"}
                or not isinstance(record.get("run_id"), str)
                or not record["run_id"]):
            return None
        trace = path.with_name("trace.jsonl")
        with trace.open(encoding="utf-8") as stream:
            events = [json.loads(line) for line in stream if line.strip()]
        segment = [event for event in events if event.get("run_id") == record["run_id"]]
        if (not segment or segment[0].get("phase") != "run" or segment[0].get("event") != "start"
                or events[-1].get("run_id") != record["run_id"]
                or events[-1].get("phase") != "run" or events[-1].get("event") != "finish"):
            return None
        if "config_sha256" in record:
            saved_config = json.loads(path.with_name("run_config.json").read_text(encoding="utf-8"))
            if not verify_run_spec(saved_config) or saved_config["config_sha256"] != record["config_sha256"]:
                return None
        if any(not path.with_name(name).is_file() for name in
               ("candidate_script.md", "candidate_verification.md", "research_policy.json")):
            return None
        store = EpisodeStore(root)
        try:
            manifest = store.manifest(record["revision_id"])
            episode_id = manifest["revision"]["episode_id"]
            topic = store.connection.execute("SELECT topic FROM episode WHERE id=?", (episode_id,)).fetchone()[0]
        finally:
            store.close()
        if (record.get("episode_id") != episode_id or topic != payload["topic"]
                or record.get("script_sha256") != script_fingerprint(manifest)
                or record.get("script_sentences") != len(manifest["sentences"])
                or record.get("script_chars") != sum(len(row["text"]) for row in manifest["sentences"])):
            return None
        if (record["status"] == "awaiting_review"
                and not draft_gate(assess_gaps(topic, manifest, record["target_chars"]))):
            return None
        return record
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """CREATE TABLE IF NOT EXISTS job (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload_json TEXT NOT NULL,
    idempotency_key TEXT UNIQUE, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    started_at TEXT, heartbeat_at TEXT, not_before TEXT, result_json TEXT,
    last_error TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS job_ready ON job(status, not_before, created_at);
"""


class JobStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.root / "jobs.sqlite3", timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(SCHEMA)

    def close(self) -> None:
        self.connection.close()

    def submit(self, kind: str, payload: dict, *, idempotency_key: str | None = None,
               max_attempts: int = 3) -> str:
        if kind not in {"research", "render"} or not isinstance(payload, dict):
            raise ValueError("Unknown job kind or payload")
        required = "topic" if kind == "research" else "revision_id"
        if not isinstance(payload.get(required), str) or not payload[required].strip():
            raise ValueError(f"Job requires {required}")
        duration = payload.get("duration", 90)
        if not isinstance(duration, int) or not 60 <= duration <= 180:
            raise ValueError("Job duration must be between 60 and 180 seconds")
        if not 1 <= max_attempts <= 5:
            raise ValueError("max_attempts must be between 1 and 5")
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            if idempotency_key:
                previous = self.connection.execute("SELECT id, kind, payload_json FROM job WHERE idempotency_key=?",
                                                   (idempotency_key,)).fetchone()
                if previous:
                    if previous["kind"] != kind or previous["payload_json"] != serialized:
                        raise ValueError("Idempotency key already used for a different job")
                    self.connection.commit()
                    return previous["id"]
            job_id = uuid4().hex
            now = utc_now()
            self.connection.execute("""INSERT INTO job
                (id, kind, payload_json, idempotency_key, status, max_attempts, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)""",
                (job_id, kind, serialized, idempotency_key, max_attempts, now, now))
            self.connection.commit()
        except Exception:
            self.connection.rollback()
            raise
        return job_id

    def get(self, job_id: str) -> dict:
        row = self.connection.execute("SELECT * FROM job WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown job")
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        saved_result = result.pop("result_json")
        result["result"] = json.loads(saved_result) if saved_result else None
        result["cancel_requested"] = bool(result["cancel_requested"])
        return result

    def recent(self, limit: int = 30) -> list[dict]:
        rows = self.connection.execute(
            "SELECT id FROM job ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (max(1, min(limit, 100)),),
        ).fetchall()
        return [self.get(row["id"]) for row in rows]

    def claim(self, stale_after: timedelta = timedelta(minutes=5)) -> dict | None:
        now = utc_now()
        stale = (datetime.now(timezone.utc) - stale_after).isoformat(timespec="seconds")
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            self.connection.execute("""UPDATE job SET status='cancelled', updated_at=?
                WHERE status='running' AND cancel_requested=1 AND heartbeat_at<?""", (now, stale))
            self.connection.execute("""UPDATE job SET status='queued', updated_at=?,
                last_error='Worker heartbeat expired; retrying', not_before=NULL
                WHERE status='running' AND cancel_requested=0 AND heartbeat_at<?
                AND attempts<max_attempts""", (now, stale))
            self.connection.execute("""UPDATE job SET status='failed', updated_at=?,
                last_error='Worker heartbeat expired after final attempt'
                WHERE status='running' AND heartbeat_at<? AND attempts>=max_attempts""", (now, stale))
            row = self.connection.execute("""SELECT id FROM job WHERE status='queued'
                AND cancel_requested=0 AND (not_before IS NULL OR not_before<=?)
                ORDER BY created_at, id LIMIT 1""", (now,)).fetchone()
            if row is None:
                self.connection.commit()
                return None
            self.connection.execute("""UPDATE job SET status='running', attempts=attempts+1,
                started_at=?, heartbeat_at=?, updated_at=?, last_error=NULL WHERE id=?""",
                (now, now, now, row["id"]))
            self.connection.commit()
            return self.get(row["id"])
        except Exception:
            self.connection.rollback()
            raise

    def heartbeat(self, job_id: str) -> None:
        with self.connection:
            self.connection.execute("UPDATE job SET heartbeat_at=?, updated_at=? WHERE id=? AND status='running'",
                                    (utc_now(), utc_now(), job_id))

    def finish(self, job_id: str, result: dict) -> None:
        with self.connection:
            self.connection.execute("""UPDATE job SET status='completed', result_json=?,
                updated_at=?, heartbeat_at=? WHERE id=? AND status='running'""",
                (json.dumps(result, ensure_ascii=False), utc_now(), utc_now(), job_id))

    def fail(self, job_id: str, error: Exception) -> None:
        job = self.get(job_id)
        if job["status"] != "running":
            return
        retry = job["attempts"] < job["max_attempts"] and not job["cancel_requested"]
        delay = min(300, 30 * 2 ** (job["attempts"] - 1))
        not_before = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="seconds") if retry else None
        with self.connection:
            self.connection.execute("""UPDATE job SET status=?, updated_at=?, not_before=?,
                last_error=? WHERE id=? AND status='running'""",
                ("queued" if retry else "failed", utc_now(), not_before,
                 f"{type(error).__name__}: {error}"[:2000], job_id))

    def cancel(self, job_id: str) -> dict:
        job = self.get(job_id)
        if job["status"] in {"queued", "running"}:
            with self.connection:
                self.connection.execute("""UPDATE job SET cancel_requested=1,
                    status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,
                    updated_at=? WHERE id=?""", (utc_now(), job_id))
        return self.get(job_id)

    def retry(self, job_id: str) -> dict:
        job = self.get(job_id)
        if job["status"] not in {"failed", "cancelled"}:
            raise ValueError("Only failed or cancelled jobs can be retried")
        with self.connection:
            self.connection.execute("""UPDATE job SET status='queued', attempts=0,
                cancel_requested=0, not_before=NULL, heartbeat_at=NULL, started_at=NULL,
                updated_at=? WHERE id=?""", (utc_now(), job_id))
        return self.get(job_id)


def execute_job(root: Path, job: dict) -> dict:
    payload = job["payload"]
    if job["kind"] == "research":
        resumable = None
        for number in range(1, job["attempts"]):
            previous_dir = root / "attempts" / "jobs" / job["id"] / str(number)
            previous = previous_dir / "research.json"
            if previous.is_file():
                reusable = reusable_research_result(root, job, previous)
                if reusable is not None:
                    return reusable
            if resumable_research_attempt(previous_dir, payload):
                resumable = previous_dir
        attempt = resumable or root / "attempts" / "jobs" / job["id"] / str(job["attempts"])
        timeout = float(os.environ.get("NEWS_AGENT_RESEARCH_TIMEOUT_SECONDS", "1200"))
        if not 0 < timeout <= 7200:
            raise ValueError("Research timeout must be between 0 and 7200 seconds")
        asyncio.run(asyncio.wait_for(
            run_research(payload["topic"], attempt, store_root=root,
                         style=payload.get("style", "flash"),
                         duration=payload.get("duration", 90),
                         source_urls=payload.get("urls", []),
                         source_file=Path(payload["file"]) if payload.get("file") else None,
                         episode_id=payload.get("episode_id"),
                         search_api=payload.get("search_api"),
                         resume=resumable is not None), timeout=timeout))
        completed = reusable_research_result(root, job, attempt / "research.json")
        if completed is None:
            raise ValueError("Research artifact is incomplete or differs from saved evidence")
        return completed
    if job["kind"] == "render":
        store = EpisodeStore(root)
        try:
            revision_id = payload["revision_id"]
            revision = store.manifest(revision_id)["revision"]
            topic = store.connection.execute("SELECT topic FROM episode WHERE id=?",
                                             (revision["episode_id"],)).fetchone()[0]
            if payload.get("auto_image"):
                video_path, n_matched = render_auto_imagery(
                    store, revision_id, topic, payload.get("duration", 90),
                    payload.get("voice", "zh-CN-XiaoxiaoNeural"))
                return {"revision_id": revision_id, "video": str(video_path),
                        "photo_sentences": n_matched}
            render_revision(store, revision_id, topic, payload.get("duration", 90),
                            payload.get("voice", "zh-CN-XiaoxiaoNeural"),
                            {int(key): value for key, value in payload.get("asset_map", {}).items()})
            return {"revision_id": revision_id, "video": str(root / revision["episode_id"] /
                    "revisions" / revision_id / "news.mp4")}
        finally:
            store.close()
    raise ValueError("Unknown job kind")


def run_once(root: Path) -> dict | None:
    queue = JobStore(root)
    try:
        job = queue.claim()
        if job is None:
            return None
        stop = threading.Event()

        def keep_alive():
            other = JobStore(root)
            try:
                while not stop.wait(15):
                    other.heartbeat(job["id"])
            finally:
                other.close()

        heartbeat = threading.Thread(target=keep_alive, daemon=True)
        heartbeat.start()
        try:
            result = execute_job(root, job)
            queue.finish(job["id"], result if isinstance(result, dict) else {"result": result})
        except Exception as exc:
            queue.fail(job["id"], exc)
        finally:
            stop.set()
            heartbeat.join(timeout=2)
        return queue.get(job["id"])
    finally:
        queue.close()

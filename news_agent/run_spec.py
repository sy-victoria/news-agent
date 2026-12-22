"""Content-free, versioned settings recorded with each research attempt."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .writer_config import writer_settings


SCHEMA_VERSION = 2
_ROOT = Path(__file__).resolve().parent.parent
_POLICY_FILES = (
    "news_agent/agent_policy.py",
    "news_agent/tool_policy.py",
    "news_agent/research_tools.py",
    "open_deep_research/prompts.py",
)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def policy_fingerprints() -> dict[str, str]:
    return {name: _digest((_ROOT / name).read_bytes()) for name in _POLICY_FILES}


def research_run_spec(topic: str, *, style: str, duration: int,
                      search_api: str, source_urls: list[str],
                      source_file: Path | None, research_prompt: str | None = None,
                      episode_id: str | None = None) -> dict:
    """Record knobs that affect research without copying prompts or credentials."""
    settings = {
        "schema_version": SCHEMA_VERSION,
        "topic_sha256": _digest(topic.encode("utf-8")),
        "research_prompt_sha256": _digest((research_prompt or topic).encode("utf-8")),
        "episode_id_sha256": _digest(episode_id.encode("utf-8")) if episode_id else None,
        "style": style,
        "target_duration_seconds": duration,
        "search_api": search_api,
        "supplied_source_count": len(source_urls),
        "supplied_source_urls_sha256": _digest(json.dumps(source_urls, ensure_ascii=False,
                                            separators=(",", ":")).encode("utf-8")),
        "source_file_sha256": _digest(source_file.read_bytes()) if source_file else None,
        "research_model": os.environ.get("NEWS_AGENT_RESEARCH_MODEL") or "open_deep_research_default",
        "editorial_model": os.environ.get("OPENAI_MODEL") or "unset",
        "writer_model": writer_settings().get("model") or "unset",
        "editorial_thinking_disabled": os.environ.get("NEWS_AGENT_DISABLE_MODEL_THINKING") == "1",
        "editorial_max_tokens": os.environ.get("NEWS_AGENT_MODEL_MAX_TOKENS"),
        "evidence_batch_size": os.environ.get("NEWS_AGENT_EVIDENCE_BATCH_SIZE", "4"),
        "max_researcher_iterations": 3,
        "max_react_tool_calls": 8,
        "policy_sha256": policy_fingerprints(),
    }
    settings["config_sha256"] = _digest(json.dumps(settings, ensure_ascii=False,
                                                sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return settings


def verify_run_spec(spec: dict) -> bool:
    if not isinstance(spec, dict) or spec.get("schema_version") != SCHEMA_VERSION:
        return False
    unsigned = {key: value for key, value in spec.items() if key != "config_sha256"}
    expected = _digest(json.dumps(unsigned, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")).encode("utf-8"))
    return spec.get("config_sha256") == expected

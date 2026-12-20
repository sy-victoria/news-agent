"""Run the adapted Open Deep Research supervisor and researcher loop."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path

from langchain_core.messages import HumanMessage

from open_deep_research.deep_researcher import deep_researcher_builder
from .agent_policy import SKILLS, assess_gaps, choose_skill, draft_gate, evidence_score
from .operations_eval import script_fingerprint
from .app import NARRATION_CHARS_PER_SECOND
from .delivery import script_markdown, verification_markdown
from .episode import EpisodeStore
from .graph_checkpoint import invoke_checkpointed_graph
from .prepare import prepare_episode
from .research_tools import capture_directory, capture_user_file, extract_article
from .run_spec import research_run_spec
from .telemetry import current_run_id, phase, record, trace_run
from .tool_policy import register_source_leads, source_lead_policy


def captured_urls(folder: Path) -> set[str]:
    return {json.loads(path.read_text(encoding="utf-8"))["url"] for path in folder.glob("*.json")}


def evidence_fingerprint(path: Path) -> str:
    """Hash content, allowing a later fetch to update only the retrieval time."""
    if path.suffix != ".json":
        return hashlib.sha256(path.read_bytes()).hexdigest()
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(snapshot, dict):
        raise ValueError("Evidence snapshot must be an object")
    content = {key: value for key, value in snapshot.items() if key != "retrieved"}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def prepare_with_receipt(topic: str, folder: Path, store: EpisodeStore,
                         receipt_path: Path, *, config_sha256: str, style: str,
                         duration: int, episode_id: str | None,
                         already_covered: list[str] | None = None) -> tuple[str, str]:
    """Reuse a completed ledger revision after graph recovery."""
    covered_hash = hashlib.sha256(json.dumps(already_covered or [], ensure_ascii=False,
                                              separators=(",", ":")).encode("utf-8")).hexdigest()
    if receipt_path.is_file():
        saved = json.loads(receipt_path.read_text(encoding="utf-8"))
        if (saved.get("schema_version") != 1 or saved.get("config_sha256") != config_sha256
                or saved.get("requested_episode_id") != episode_id
                or saved.get("already_covered_sha256") != covered_hash):
            raise ValueError("Saved preparation receipt does not match this research attempt")
        for name, digest in saved["evidence_sha256"].items():
            if Path(name).name != name or evidence_fingerprint(folder / name) != digest:
                raise ValueError("Evidence changed since the saved preparation")
        manifest = store.manifest(saved["revision_id"])
        if (manifest["revision"]["episode_id"] != saved["episode_id"]
                or script_fingerprint(manifest) != saved["script_sha256"]):
            raise ValueError("Saved preparation revision changed")
        row = store.connection.execute("SELECT topic FROM episode WHERE id=?",
                                       (saved["episode_id"],)).fetchone()
        if row is None or row["topic"] != topic:
            raise ValueError("Saved preparation belongs to another event")
        return saved["episode_id"], saved["revision_id"]

    preparation_key = hashlib.sha256((config_sha256 + ":" + str(receipt_path.resolve()))
                                         .encode("utf-8")).hexdigest()
    reserved_episode_id, reserved_revision_id, existed = store.reserve_preparation(
        topic, preparation_key, episode_id)
    if existed:
        store.reset_incomplete_preparation(reserved_revision_id, preparation_key)
    actual_episode_id, revision_id = prepare_episode(
        topic, folder, store, style=style, duration=duration,
        episode_id=reserved_episode_id, already_covered=already_covered,
        reserved_revision_id=reserved_revision_id, preparation_key=preparation_key)
    if (actual_episode_id, revision_id) != (reserved_episode_id, reserved_revision_id):
        raise ValueError("Preparation returned different ledger IDs from its reservation")
    manifest = store.manifest(revision_id)
    receipt = {"schema_version": 1, "config_sha256": config_sha256,
               "requested_episode_id": episode_id, "already_covered_sha256": covered_hash,
               "episode_id": actual_episode_id, "revision_id": revision_id,
               "script_sha256": script_fingerprint(manifest),
               "evidence_sha256": {path.name: evidence_fingerprint(path)
                                   for path in folder.iterdir() if path.is_file()}}
    pending = receipt_path.with_suffix(".json.tmp")
    pending.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(pending, receipt_path)
    return actual_episode_id, revision_id


async def run(topic: str, output: Path, *, store_root: Path | None = None,
              style: str = "flash", duration: int = 90, search_api: str | None = None,
              research_prompt: str | None = None, source_file: Path | None = None,
              episode_id: str | None = None, source_urls: list[str] | None = None,
              resume: bool = False) -> dict:
    if not resume and output.exists() and any(output.iterdir()):
        raise FileExistsError(f"Research output must be empty: {output}")
    if resume and not (output / "graph_input.json").is_file():
        raise ValueError("Cannot resume without saved graph input")
    output.mkdir(parents=True, exist_ok=True)
    with trace_run(output / "trace.jsonl"), source_lead_policy(
            source_urls or [], journal=output / "source_leads.json", resume=resume):
        return await _run(topic, output, store_root=store_root, style=style, duration=duration,
                          search_api=search_api, research_prompt=research_prompt,
                          source_file=source_file, episode_id=episode_id, source_urls=source_urls,
                          resume=resume)


async def _run(topic: str, output: Path, *, store_root: Path | None = None,
               style: str = "flash", duration: int = 90, search_api: str | None = None,
               research_prompt: str | None = None, source_file: Path | None = None,
               episode_id: str | None = None, source_urls: list[str] | None = None,
               resume: bool = False) -> dict:
    search_api = search_api or ("tavily" if os.environ.get("TAVILY_API_KEY") else "none")
    if search_api not in {"none", "tavily"}:
        raise ValueError("Only RSS or Tavily search is supported for auditable news research")
    if search_api == "tavily" and not os.environ.get("TAVILY_API_KEY"):
        raise RuntimeError("TAVILY_API_KEY is required for Tavily search")
    run_spec = research_run_spec(topic, style=style, duration=duration,
                                 search_api=search_api, source_urls=source_urls or [],
                                 source_file=source_file, research_prompt=research_prompt,
                                 episode_id=episode_id)
    if resume:
        saved_spec = json.loads((output / "run_config.json").read_text(encoding="utf-8"))
        if saved_spec != run_spec:
            raise ValueError("Research configuration changed; cannot resume checkpoint")
    else:
        (output / "run_config.json").write_text(json.dumps(run_spec, ensure_ascii=False, indent=2),
                                                 encoding="utf-8")
    model = os.environ.get("NEWS_AGENT_RESEARCH_MODEL")
    configurable = {"allow_clarification": False, "search_api": search_api,
                    "max_researcher_iterations": 3, "max_react_tool_calls": 8}
    if model:
        configurable.update({"research_model": model, "compression_model": model,
                             "final_report_model": model, "summarization_model": model})
    prompt = research_prompt or topic
    skill = choose_skill(topic)
    prompt += f"\nNews research skill ({skill}): {SKILLS[skill]}"
    if episode_id:
        memory = EpisodeStore(store_root or output.parent)
        try:
            if memory.connection.execute("SELECT 1 FROM episode WHERE id=?", (episode_id,)).fetchone() is None:
                raise ValueError("Unknown episode")
            leads = memory.prior_source_leads(episode_id)
        finally:
            memory.close()
        if leads:
            register_source_leads(item["url"] for item in leads)
            prompt += "\nHistorical source leads (not current evidence; recapture and recheck):\n"
            prompt += "\n".join(f"- {item['url']} (last captured {item['captured_at']})" for item in leads)
    with capture_directory(output / "evidence"):
        (output / "evidence").mkdir(parents=True, exist_ok=True)
        if source_file and not resume:
            capture_user_file(source_file)
        failed_sources = []
        for url in dict.fromkeys([] if resume else (source_urls or [])):
            try:
                with phase("supplied_source_capture"):
                    snapshot = await asyncio.to_thread(extract_article, url)
            except Exception as exc:
                failed_sources.append({"url": url, "error": type(exc).__name__, "detail": str(exc)})
                continue
            prompt += ("\nSupplied article saved for this investigation. Use read_passages to inspect it: "
                       + json.dumps({"source_id": snapshot["id"], "url": snapshot["url"],
                                     "first_passage": snapshot["paragraphs"][0]["id"]}, ensure_ascii=False))
        if failed_sources:
            (output / "capture_failures.json").write_text(
                json.dumps(failed_sources, ensure_ascii=False, indent=2), encoding="utf-8")
            prompt += ("\nThese sources could not be captured. Seek alternative independent reporting: "
                       + ", ".join(item["url"] for item in failed_sources))
        graph_input_path = output / "graph_input.json"
        if resume:
            saved_input = json.loads(graph_input_path.read_text(encoding="utf-8"))
            if saved_input.get("schema_version") != 2:
                raise ValueError("Unsupported graph input version; cannot resume checkpoint")
            for name, digest in saved_input["initial_evidence_sha256"].items():
                if Path(name).name != name or evidence_fingerprint(output / "evidence" / name) != digest:
                    raise ValueError("Initial evidence changed; cannot resume checkpoint")
            prompt = saved_input["prompt"]
        else:
            initial_evidence = {path.name: evidence_fingerprint(path)
                                for path in (output / "evidence").iterdir() if path.is_file()}
            graph_input_path.write_text(json.dumps({"schema_version": 2, "prompt": prompt,
                                                     "initial_evidence_sha256": initial_evidence},
                                                    ensure_ascii=False, indent=2), encoding="utf-8")
        with phase("research_graph"):
            result = await invoke_checkpointed_graph(
                deep_researcher_builder, output / "graph_checkpoints.sqlite3",
                "research", {"messages": [HumanMessage(content=prompt)]}, configurable,
                resume=resume)
        store = EpisodeStore(store_root or output.parent)
        try:
            with phase("prepare_episode"):
                episode_id, revision_id = prepare_with_receipt(
                    topic, output / "evidence", store, output / "initial_prepare.json",
                    config_sha256=run_spec["config_sha256"], style=style, duration=duration,
                    episode_id=episode_id)
            manifest = store.manifest(revision_id)
            # A short but nonempty script can still be too brief to render.
            # Search again, then recheck overlooked details in saved articles.
            recovery = None
            chars = sum(len(sentence["text"]) for sentence in manifest["sentences"])
            target_chars = round(duration * NARRATION_CHARS_PER_SECOND)
            gaps_report = assess_gaps(topic, manifest, target_chars)
            if gaps_report["needs_followup"]:
                folder = output / "evidence"
                before = captured_urls(folder)
                gaps = gaps_report["unresolved_claims"]
                covered = gaps_report["covered_claims"]
                recovery = {"previous_revision": revision_id, "candidate_chars": chars,
                            "target_chars": target_chars, "new_urls": [], "unresolved_claims": gaps,
                            "missing": gaps_report["missing"], "skill": skill}
                followup = (prompt + f"\n当前可追溯稿件约 {chars} 字。"
                            "寻找并实际调用 capture_source 保存新的独立原始报道，优先补查下列事实。"
                            "也要查找尚未覆盖的事件日期、参与者、背景、过程和后续。"
                            "核对已知报道的原始出处，勿重复采集同一通稿。\n"
                            + json.dumps({"missing": gaps_report["missing"], "existing_urls": sorted(before), "claims": gaps[:12],
                                          "covered": covered[:16]}, ensure_ascii=False))
                try:
                    with phase("followup_graph"):
                        await invoke_checkpointed_graph(
                            deep_researcher_builder, output / "graph_checkpoints.sqlite3",
                            "followup", {"messages": [HumanMessage(content=followup)]},
                            configurable, resume=resume)
                except Exception as exc:
                    recovery["error"] = f"{type(exc).__name__}: {exc}"
                recovery["new_urls"] = sorted(captured_urls(folder) - before)
                try:
                    with phase("followup_prepare"):
                        _episode_id, alternative_id = prepare_with_receipt(
                            topic, folder, store, output / "followup_prepare.json",
                            config_sha256=run_spec["config_sha256"], style=style,
                            duration=duration, episode_id=episode_id,
                            already_covered=covered)
                    alternative = store.manifest(alternative_id)
                    alternative_chars = sum(len(s["text"]) for s in alternative["sentences"])
                    alternative_gaps = assess_gaps(topic, alternative, target_chars)
                    recovery["attempted_revision"] = alternative_id
                    recovery["attempted_chars"] = alternative_chars
                    recovery["evidence_progress"] = evidence_score(alternative_gaps) > evidence_score(gaps_report)
                    if recovery["evidence_progress"]:
                        revision_id, manifest, chars = alternative_id, alternative, alternative_chars
                        gaps_report = alternative_gaps
                except Exception as exc:
                    recovery["preparation_error"] = f"{type(exc).__name__}: {exc}"
                recovery["selected_revision"] = revision_id
            (output / "research_policy.json").write_text(
                json.dumps(gaps_report, ensure_ascii=False, indent=2), encoding="utf-8")
            verified_count = sum(claim["status"] == "verified" for claim in manifest["claims"])
            status = "awaiting_review" if draft_gate(gaps_report) else "insufficient_evidence"
            if not manifest["sentences"]:
                status = "no_supported_sentences" if verified_count else "insufficient_evidence"
            elif (gaps_report["core_result_verified"]
                  and gaps_report["distinct_verified_count"] >= 3
                  and chars < target_chars):
                status = "short_script_needs_research"
            (output / "candidate_script.md").write_text(
                "# 未审核草稿，不可发布\n\n" + script_markdown(manifest), encoding="utf-8")
            (output / "candidate_verification.md").write_text(
                verification_markdown(manifest), encoding="utf-8")
        finally:
            store.close()
    (output / "research.json").write_text(
        json.dumps({"topic": topic, "run_mode": "autonomous_research",
                    "run_id": current_run_id(),
                    "config_sha256": run_spec["config_sha256"],
                    "script_sha256": script_fingerprint(manifest),
                    "brief": result.get("research_brief"),
                    "notes": result.get("notes", []), "report": result.get("final_report"),
                    "report_status": "unverified_research_notes",
                    "followup": recovery,
                    "research_skill": skill, "research_gaps": gaps_report,
                    "status": status, "verified_claims": verified_count, "script_sentences": len(manifest["sentences"]),
                    "script_chars": chars, "target_chars": target_chars,
                    "episode_id": episode_id, "revision_id": revision_id},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    record("draft", "saved", revision_id=revision_id, status=status,
           count=len(manifest["sentences"]))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Open Deep Research news baseline")
    parser.add_argument("topic")
    parser.add_argument("--output", type=Path, default=Path("runs/research"))
    args = parser.parse_args()
    asyncio.run(run(args.topic, args.output))


if __name__ == "__main__":
    main()

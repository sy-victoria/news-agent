"""Public workflow commands; draft media stays private until editorial approval."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from uuid import uuid4

from .delivery import export_revision
from .comparison import compare_drafts
from .evaluation import evaluate_set
from .operations_eval import evaluate_unattended
from .corpus import validate_corpus, write_inventory
from .jobs import JobStore, run_once
from .episode import EpisodeStore
from .production import render_revision, render_auto_imagery
from .antigravity_visual import generate_candidate, review_candidate
from .replay import replay_captures
from .research import run as run_research
from .research_tools import capture_directory, extract_article, news_search


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="news-agent", description="Evidence-linked news video workflow")
    root.add_argument("--runs-dir", type=Path, default=Path("runs"))
    commands = root.add_subparsers(dest="command", required=True)

    search = commands.add_parser("search", help="Find candidate news links without an API key")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=10)

    collect = commands.add_parser("collect", help="Capture article HTML, passages and screenshots without a model")
    collect.add_argument("--url", action="append", required=True)
    collect.add_argument("--output", type=Path, required=True)

    research = commands.add_parser("research", help="Investigate a topic or supplied sources")
    research.add_argument("topic", nargs="?", default="")
    research.add_argument("--url", action="append", default=[])
    research.add_argument("--file", type=Path)
    research.add_argument("--episode-id", help="Create a new revision of an existing event")
    research.add_argument("--style", choices=["flash", "analysis"], default="flash")
    research.add_argument("--duration", type=int, default=90)
    research.add_argument("--search-api", choices=["none", "tavily"], default=None)
    research.add_argument("--resume-attempt", type=Path,
                          help="Resume a saved research attempt with matching topic and options")

    replay = commands.add_parser("replay-captures", help="Recheck saved article snapshots without refetching")
    replay.add_argument("topic")
    replay.add_argument("--capture-dir", action="append", type=Path, required=True)
    replay.add_argument("--style", choices=["flash", "analysis"], default="flash")
    replay.add_argument("--duration", type=int, default=90)

    render = commands.add_parser("render", help="Render a checked draft revision")
    render.add_argument("revision_id")
    render.add_argument("--duration", type=int, default=90)
    render.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    render.add_argument("--asset-map", type=Path, help="JSON object mapping 1-based sentence positions to approved asset IDs")
    render.add_argument("--visual-map", type=Path, help="JSON object mapping sentence positions to approved AI candidate IDs")

    auto_img = commands.add_parser("render-auto-image", help="Collect photo leads and render using approved images only")
    auto_img.add_argument("revision_id")
    auto_img.add_argument("--duration", type=int, default=90)
    auto_img.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")

    visual = commands.add_parser("visual-candidate", help="Generate a review-only Antigravity illustration")
    visual.add_argument("revision_id")
    visual.add_argument("--position", type=int, required=True, help="1-based checked script sentence")
    visual.add_argument("--agy-cli", type=Path, required=True, help="Path to authenticated Antigravity CLI")
    visual.add_argument("--asset-id", help="Optional approved and licensed reference image ID")

    visual_review = commands.add_parser("visual-review", help="Approve or reject a generated illustration after inspection")
    visual_review.add_argument("revision_id")
    visual_review.add_argument("candidate_id")
    visual_review.add_argument("--decision", choices=["approve", "reject"], required=True)
    visual_review.add_argument("--reviewer", required=True)

    asset_add = commands.add_parser("asset-add", help="Register a licensed still image for an episode")
    asset_add.add_argument("episode_id")
    asset_add.add_argument("--path", type=Path, required=True)
    asset_add.add_argument("--origin-url", required=True)
    asset_add.add_argument("--license", required=True)
    asset_add.add_argument("--attribution", required=True)
    asset_review = commands.add_parser("asset-review", help="Approve or reject a registered visual asset")
    asset_review.add_argument("asset_id")
    asset_review.add_argument("--decision", choices=["approve", "reject"], required=True)

    fork = commands.add_parser("fork", help="Create an editable version of a reviewed script")
    fork.add_argument("revision_id")

    refresh = commands.add_parser("refresh-evidence", help="Copy a script onto unchanged fresh article captures")
    refresh.add_argument("revision_id")
    refresh.add_argument("--captures", type=Path, required=True)

    checked = commands.add_parser("mark-checked", help="Set the information cutoff time")
    checked.add_argument("revision_id")

    status = commands.add_parser("status", help="Show one revision's evidence manifest")
    status.add_argument("revision_id")

    export = commands.add_parser("export", help="Export an approved revision")
    export.add_argument("revision_id")
    export.add_argument("--output", type=Path, required=True)

    review = commands.add_parser("review", help="Serve the private editorial review interface")
    review.add_argument("--host", default="127.0.0.1")
    review.add_argument("--port", type=int, default=8000)
    compare = commands.add_parser("compare-drafts", help="Compare old and editorial writing on saved evidence")
    compare.add_argument("revision_id")
    compare.add_argument("--output", type=Path, required=True)
    compare.add_argument("--style", choices=["flash", "analysis"], default="flash")
    compare.add_argument("--duration", type=int, default=90)
    evaluate = commands.add_parser("evaluate-set", help="Run blinded A/B writing evaluation cases")
    evaluate.add_argument("--manifest", type=Path, required=True)
    evaluate.add_argument("--output", type=Path, required=True)
    unattended = commands.add_parser("evaluate-unattended", help="Audit 30 unattended research outcomes")
    unattended.add_argument("--manifest", type=Path, required=True)
    unattended.add_argument("--output", type=Path, required=True)
    audit = commands.add_parser("audit-corpus", help="Inventory saved evidence revisions")
    audit.add_argument("--root", type=Path, required=True)
    audit.add_argument("--output", type=Path, required=True)
    validate = commands.add_parser("validate-corpus", help="Check benchmark split and frozen evidence")
    validate.add_argument("--manifest", type=Path, required=True)
    validate.add_argument("--pilot", action="store_true", help="Allow fewer than 30 cases during development")
    source_review = commands.add_parser("source-review", help="Record a human review of one saved source capture")
    source_review.add_argument("source_id")
    source_review.add_argument("--decision", choices=["approve", "reject"], required=True)
    source_review.add_argument("--note", required=True)

    submit_research = commands.add_parser("job-research", help="Queue a durable research task")
    submit_research.add_argument("topic")
    submit_research.add_argument("--url", action="append", default=[])
    submit_research.add_argument("--file", type=Path)
    submit_research.add_argument("--episode-id")
    submit_research.add_argument("--style", choices=["flash", "analysis"], default="flash")
    submit_research.add_argument("--duration", type=int, default=90)
    submit_research.add_argument("--search-api", choices=["none", "tavily"])
    submit_research.add_argument("--idempotency-key")
    submit_render = commands.add_parser("job-render", help="Queue a durable video rendering task")
    submit_render.add_argument("revision_id")
    submit_render.add_argument("--duration", type=int, default=90)
    submit_render.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    submit_render.add_argument("--asset-map", type=Path)
    submit_render.add_argument("--idempotency-key")
    job_status = commands.add_parser("job-status", help="Inspect a queued or completed task")
    job_status.add_argument("job_id")
    job_cancel = commands.add_parser("job-cancel", help="Cancel a queued task or request running cancellation")
    job_cancel.add_argument("job_id")
    job_retry = commands.add_parser("job-retry", help="Retry a failed or cancelled task")
    job_retry.add_argument("job_id")
    worker = commands.add_parser("job-worker", help="Run durable tasks from the queue")
    worker.add_argument("--once", action="store_true")
    return root


def main(argv: list[str] | None = None) -> int:
    arguments = parser().parse_args(argv)
    if arguments.command == "audit-corpus":
        result = write_inventory(arguments.root, arguments.output)
        print(json.dumps({"databases": result["databases"], "revisions": result["revisions"],
                          "candidate_revisions": result["candidate_revisions"],
                          "freeze_ready_revisions": result["freeze_ready_revisions"],
                          "candidate_topics_proxy": result["candidate_topics_proxy"],
                          "review_artifact_groups": len(result["review_queue"]),
                          "review_gap_reasons": result["review_gap_reasons"],
                          "duplicate_hint_pairs": len(result["duplicate_hints"]),
                          "output": str(arguments.output)}, ensure_ascii=False))
        return 0
    if arguments.command == "validate-corpus":
        cases = json.loads(arguments.manifest.read_text(encoding="utf-8"))
        result = validate_corpus(cases, strict=not arguments.pilot,
                                 base_dir=arguments.manifest.parent)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if arguments.command == "evaluate-set":
        summary = evaluate_set(arguments.manifest, arguments.output)
        print(json.dumps({key: value for key, value in summary.items() if key != "cases"}, ensure_ascii=False))
        return 0
    if arguments.command == "evaluate-unattended":
        summary = evaluate_unattended(arguments.manifest, arguments.output)
        print(json.dumps({key: value for key, value in summary.items() if key != "cases"}, ensure_ascii=False))
        return 0
    if arguments.command == "replay-captures":
        result = replay_captures(arguments.topic, arguments.capture_dir,
                                 arguments.runs_dir, arguments.style, arguments.duration)
        print(json.dumps({key: value for key, value in result.items() if key != "research_gaps"},
                         ensure_ascii=False))
        return 0
    if arguments.command in {"job-research", "job-render", "job-status", "job-cancel",
                             "job-retry", "job-worker"}:
        if arguments.command == "job-worker":
            import time

            while True:
                result = run_once(arguments.runs_dir)
                if result:
                    print(json.dumps(result, ensure_ascii=False))
                if arguments.once:
                    break
                if result is None:
                    time.sleep(5)
            return 0
        queue = JobStore(arguments.runs_dir)
        try:
            if arguments.command == "job-status":
                print(json.dumps(queue.get(arguments.job_id), ensure_ascii=False, indent=2))
            elif arguments.command == "job-cancel":
                print(json.dumps(queue.cancel(arguments.job_id), ensure_ascii=False, indent=2))
            elif arguments.command == "job-retry":
                print(json.dumps(queue.retry(arguments.job_id), ensure_ascii=False, indent=2))
            elif arguments.command == "job-research":
                if not 60 <= arguments.duration <= 180:
                    parser().error("Duration must be between 60 and 180 seconds")
                payload = {"topic": arguments.topic, "urls": arguments.url,
                           "file": str(arguments.file.resolve()) if arguments.file else None,
                           "episode_id": arguments.episode_id, "style": arguments.style,
                           "duration": arguments.duration, "search_api": arguments.search_api}
                print(queue.submit("research", payload, idempotency_key=arguments.idempotency_key))
            elif arguments.command == "job-render":
                if not 60 <= arguments.duration <= 180:
                    parser().error("Duration must be between 60 and 180 seconds")
                asset_map = json.loads(arguments.asset_map.read_text(encoding="utf-8")) if arguments.asset_map else {}
                payload = {"revision_id": arguments.revision_id, "duration": arguments.duration,
                           "voice": arguments.voice, "asset_map": asset_map}
                print(queue.submit("render", payload, idempotency_key=arguments.idempotency_key))
        finally:
            queue.close()
        return 0
    if arguments.command == "search":
        print(news_search.invoke({"query": arguments.query, "max_results": arguments.limit}))
        return 0
    if arguments.command == "collect":
        if arguments.output.exists() and any(arguments.output.iterdir()):
            parser().error("Collection output must be empty")
        arguments.output.mkdir(parents=True, exist_ok=True)
        results = []
        with capture_directory(arguments.output):
            for url in dict.fromkeys(arguments.url):
                try:
                    item = extract_article(url)
                except Exception as exc:
                    results.append({"url": url, "status": "failed", "error": type(exc).__name__,
                                    "detail": str(exc)})
                else:
                    results.append({"id": item["id"], "url": item["url"], "status": "captured",
                                    "passages": len(item["paragraphs"]), "method": item["method"]})
                journal = arguments.output / "_collection" / "results.json"
                journal.parent.mkdir(exist_ok=True)
                pending = journal.with_suffix(".json.tmp")
                pending.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
                pending.replace(journal)
        print(json.dumps(results, ensure_ascii=False))
        return 1 if any(item["status"] == "failed" for item in results) else 0
    if arguments.command == "research":
        if not (arguments.topic or arguments.url or arguments.file or arguments.episode_id):
            parser().error("Provide a topic, --url, --file or --episode-id")
        if not 60 <= arguments.duration <= 180:
            parser().error("Duration must be between 60 and 180 seconds")
        topic = arguments.topic
        if arguments.episode_id:
            store = EpisodeStore(arguments.runs_dir)
            try:
                row = store.connection.execute("SELECT topic FROM episode WHERE id=?",
                                               (arguments.episode_id,)).fetchone()
            finally:
                store.close()
            if row is None:
                parser().error("Unknown episode ID")
            topic = row["topic"]
        brief = topic or "News investigation"
        if arguments.url:
            brief += "\nExamine these supplied source URLs: " + ", ".join(arguments.url)
        if arguments.file:
            brief += "\nSupplied source material:\n" + arguments.file.read_text(encoding="utf-8")[:30000]
        attempts_root = (arguments.runs_dir / "attempts").resolve()
        output = arguments.resume_attempt or attempts_root / uuid4().hex
        output = output.resolve()
        if arguments.resume_attempt and (output.parent != attempts_root or not output.is_dir()):
            parser().error("Resume attempt must be an existing direct child of runs-dir/attempts")
        asyncio.run(run_research(topic or "Supplied news material", output,
                                 store_root=arguments.runs_dir, research_prompt=brief,
                                 source_file=arguments.file, source_urls=arguments.url,
                                 episode_id=arguments.episode_id,
                                 style=arguments.style, duration=arguments.duration,
                                 search_api=arguments.search_api,
                                 resume=arguments.resume_attempt is not None))
        summary = json.loads((output / "research.json").read_text(encoding="utf-8"))
        print(json.dumps({"episode_id": summary.get("episode_id"), "revision_id": summary.get("revision_id"),
                          "attempt_dir": str(output), "status": summary.get("status"),
                          "verified_claims": summary.get("verified_claims"),
                          "script_sentences": summary.get("script_sentences")}, ensure_ascii=False))
        return 0
    if arguments.command == "review":
        import os
        import uvicorn

        os.environ["NEWS_AGENT_RUNS_DIR"] = str(arguments.runs_dir)
        uvicorn.run("news_agent.review:app", host=arguments.host, port=arguments.port)
        return 0
    store = EpisodeStore(arguments.runs_dir)
    try:
        if arguments.command == "compare-drafts":
            if not 60 <= arguments.duration <= 180:
                parser().error("Duration must be between 60 and 180 seconds")
            result = compare_drafts(store, arguments.revision_id, arguments.output,
                                    arguments.style, arguments.duration)
            print(json.dumps({"baseline": {k: result["baseline"][k] for k in ("chars", "sentence_count")},
                              "editorial": {k: result["editorial"][k] for k in ("chars", "sentence_count")},
                              "output": str(arguments.output)}, ensure_ascii=False))
        elif arguments.command == "mark-checked":
            store.mark_checked(arguments.revision_id)
        elif arguments.command == "render":
            if not 60 <= arguments.duration <= 180:
                parser().error("Duration must be between 60 and 180 seconds")
            revision = store.manifest(arguments.revision_id)["revision"]
            topic = store.connection.execute("SELECT topic FROM episode WHERE id=?",
                                             (revision["episode_id"],)).fetchone()[0]
            asset_map = None
            if arguments.asset_map:
                raw = json.loads(arguments.asset_map.read_text(encoding="utf-8-sig"))
                if not isinstance(raw, dict) or any(not str(key).isdigit() or not isinstance(value, str)
                                                    for key, value in raw.items()):
                    parser().error("Asset map must be a JSON object of sentence positions to asset IDs")
                asset_map = {int(key): value for key, value in raw.items()}
            visual_map = None
            if arguments.visual_map:
                raw = json.loads(arguments.visual_map.read_text(encoding="utf-8-sig"))
                if not isinstance(raw, dict) or any(not str(key).isdigit() or not isinstance(value, str)
                                                    for key, value in raw.items()):
                    parser().error("Visual map must map sentence positions to candidate IDs")
                visual_map = {int(key): value for key, value in raw.items()}
            render_revision(store, arguments.revision_id, topic, arguments.duration, arguments.voice,
                            asset_map, visual_map)
        elif arguments.command == "render-auto-image":
            if not 60 <= arguments.duration <= 180:
                parser().error("Duration must be between 60 and 180 seconds")
            revision = store.manifest(arguments.revision_id)["revision"]
            topic = store.connection.execute("SELECT topic FROM episode WHERE id=?",
                                             (revision["episode_id"],)).fetchone()[0]
            video_path, n_matched = render_auto_imagery(
                store, arguments.revision_id, topic, arguments.duration, arguments.voice)
            print(json.dumps({"video": str(video_path), "photo_sentences": n_matched},
                             ensure_ascii=False))
        elif arguments.command == "visual-candidate":
            candidate = generate_candidate(store, arguments.revision_id, arguments.position,
                                           arguments.agy_cli, arguments.asset_id)
            print(json.dumps({key: candidate[key] for key in
                              ("candidate_id", "image", "image_sha256", "width", "height", "review_status")},
                             ensure_ascii=False))
        elif arguments.command == "visual-review":
            print(json.dumps(review_candidate(store, arguments.revision_id, arguments.candidate_id,
                                              arguments.decision, arguments.reviewer), ensure_ascii=False))
        elif arguments.command == "asset-add":
            if not arguments.path.is_file():
                parser().error("Visual asset file is missing")
            print(store.add_asset(arguments.episode_id, arguments.path.resolve(), arguments.origin_url,
                                  arguments.license, arguments.attribution))
        elif arguments.command == "asset-review":
            store.review_asset(arguments.asset_id, arguments.decision == "approve")
        elif arguments.command == "source-review":
            store.review_capture(arguments.source_id, arguments.decision == "approve", arguments.note)
        elif arguments.command == "fork":
            print(store.fork_revision(arguments.revision_id))
        elif arguments.command == "refresh-evidence":
            print(store.refresh_revision(arguments.revision_id, arguments.captures))
        elif arguments.command == "status":
            print(json.dumps(store.manifest(arguments.revision_id), ensure_ascii=False, indent=2))
        elif arguments.command == "export":
            print(export_revision(store, arguments.revision_id, arguments.output))
    finally:
        store.close()
    return 0

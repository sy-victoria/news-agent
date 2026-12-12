"""Internal, authenticated review interface for evidence and episode revisions."""

from __future__ import annotations

import html
import os
import secrets
from contextlib import contextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

from .episode import EpisodeStore
from .editorial import validate_editor_edit
from .jobs import JobStore


app = FastAPI(title="新闻视频审核")
security = HTTPBasic()


def authenticate(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    username = os.environ.get("NEWS_AGENT_REVIEW_USER")
    password = os.environ.get("NEWS_AGENT_REVIEW_PASSWORD")
    if not username or not password:
        raise HTTPException(status_code=503, detail="Review credentials are not configured")
    if not (secrets.compare_digest(credentials.username, username)
            and secrets.compare_digest(credentials.password, password)):
        raise HTTPException(status_code=401, detail="Invalid reviewer credentials",
                            headers={"WWW-Authenticate": "Basic"})
    return credentials.username


@contextmanager
def opened_store():
    store = EpisodeStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        yield store
    finally:
        store.close()


def safe(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


class JobRequest(BaseModel):
    kind: str
    payload: dict
    idempotency_key: str | None = None


@app.post("/jobs")
def submit_job(request: JobRequest, _reviewer: str = Depends(authenticate)) -> dict:
    if request.kind == "research" and request.payload.get("file"):
        raise HTTPException(status_code=422, detail="Submit local source files from the server CLI")
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            return queue.get(queue.submit(request.kind, request.payload,
                                          idempotency_key=request.idempotency_key))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        queue.close()


@app.get("/jobs/{job_id}")
def job_status(job_id: str, _reviewer: str = Depends(authenticate)) -> dict:
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            return queue.get(job_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        queue.close()


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, _reviewer: str = Depends(authenticate)) -> dict:
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            return queue.cancel(job_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        queue.close()


@app.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, _reviewer: str = Depends(authenticate)) -> dict:
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            return queue.retry(job_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        queue.close()


def form(action: str, label: str, fields: dict[str, str]) -> str:
    hidden = "".join(f'<input type="hidden" name="{safe(key)}" value="{safe(value)}">'
                     for key, value in fields.items())
    return f'<form method="post" action="{safe(action)}">{hidden}<button>{safe(label)}</button></form>'


@app.get("/revisions/{revision_id}", response_class=HTMLResponse)
def revision_page(revision_id: str, _reviewer: str = Depends(authenticate)) -> str:
    with opened_store() as store:
        try:
            manifest = store.manifest(revision_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        revision = manifest["revision"]
        lines = ["<!doctype html><html lang='zh'><meta charset='utf-8'><title>新闻视频审核</title>",
                 "<style>body{font:18px/1.6 sans-serif;max-width:1100px;margin:3rem auto;padding:0 1rem}section{border-top:1px solid #bbb;padding:1rem 0}button{padding:.4rem .8rem;margin:.3rem}blockquote{background:#f4f4f4;padding:1rem}small{color:#555}</style>",
                 f"<h1>审核版本 {safe(revision_id[:8])}</h1><p>状态 {safe(revision['status'])} · 核查截止 {safe(revision['checked_at'])}</p>"]
        if revision["status"] == "draft":
            lines.append(form(f"/revisions/{revision_id}/checked", "确认核查截止时间", {}))
            lines.append(form(f"/revisions/{revision_id}/approve", "批准此版本", {}))
        video = store.root / revision["episode_id"] / "revisions" / revision_id / "news.mp4"
        if video.is_file():
            lines.append(f"<section><h2>成片预览</h2><video controls width='900' "
                         f"src='/revisions/{safe(revision_id)}/video'></video>"
                         f"<p><a href='/revisions/{safe(revision_id)}/subtitles'>查看字幕时间轴</a></p></section>")
        for sentence in manifest["sentences"]:
            lines.append(f"<section><h2>{safe(sentence['position'])}. {safe(sentence['text'])}</h2>")
            lines.append(f"<p>稿句审核：{safe(sentence['review_status'])}"
                         f"；审核人：{safe(sentence['reviewed_by'])}</p>")
            sentence_fields = {"revision_id": revision_id, "sentence_id": sentence["id"]}
            if sentence["review_status"] != "approved":
                lines.append(form("/review/sentence", "确认本句与证据一致",
                                  {**sentence_fields, "decision": "approve"}))
            if sentence["review_status"] != "rejected":
                lines.append(form("/review/sentence", "驳回稿句",
                                  {**sentence_fields, "decision": "reject"}))
            lines.append(f'<form method="post" action="/revisions/{safe(revision_id)}/sentences/{safe(sentence["id"])}/edit">'
                         f'<label>修改口播稿句<textarea name="text" rows="3" style="display:block;width:100%">'
                         f'{safe(sentence["text"])}</textarea></label>'
                         '<button>保存为新版本并重新审核</button></form>')
            for claim in sentence["claims"]:
                lines.append(f"<p>事实 {safe(claim['statement'])} · {safe(claim['status'])}</p>")
                for evidence in claim["evidence"]:
                    passage = store.connection.execute("SELECT text FROM passage WHERE source_id=? AND id=?",
                                                       (evidence["source_id"], evidence["passage_id"])).fetchone()
                    snapshot = store.connection.execute(
                        "SELECT snapshot_path FROM source WHERE id=?", (evidence["source_id"],)).fetchone()
                    screenshot = Path(snapshot["snapshot_path"]).with_suffix(".png") if snapshot else None
                    lines.append(f"<p>用于核查的逐字引文</p><blockquote>{safe(evidence['quote'])}</blockquote>")
                    lines.append(f"<details><summary>查看引文所在的完整段落</summary>"
                                 f"<p>{safe(passage['text'] if passage else '')}</p></details>")
                    if screenshot and screenshot.is_file():
                        lines.append(f"<p><a href='/sources/{safe(evidence['source_id'])}/screenshot' target='_blank'>"
                                     "查看采集截图</a></p>")
                    else:
                        lines.append("<p>采集截图缺失，不能批准来源。</p>")
                    lines.append(f"<p><a href='{safe(evidence['url'])}' rel='noopener noreferrer' target='_blank'>"
                                 f"来源 {safe(evidence['source_id'][:8])}/{safe(evidence['passage_id'])}</a> · "
                                 f"{safe(evidence['stance'])} · 原始渠道 {safe(evidence['origin'])} · "
                                 f"页面审核 {safe(evidence['capture_review'])} · 出处审核 {safe(evidence['origin_review'])}</p>")
                    lines.append(f"<small>发布时间：{safe(evidence['published_at'])}；"
                                 f"采集时间：{safe(evidence['captured_at'])}</small>")
                    fields = {"revision_id": revision_id, "claim_id": claim["id"],
                              "source_id": evidence["source_id"], "passage_id": evidence["passage_id"]}
                    if evidence["capture_review"] != "approved":
                        lines.append(form("/review/source", "确认正文与截图", {**fields, "decision": "approve"}))
                    if evidence["capture_review"] != "rejected":
                        lines.append(form("/review/source", "驳回来源", {**fields, "decision": "reject"}))
                    if evidence["origin_review"] != "approved":
                        lines.append(form("/review/origin", "确认原始出处", {**fields, "decision": "approve"}))
                    if evidence["origin_review"] != "rejected":
                        lines.append(form("/review/origin", "驳回原始出处", {**fields, "decision": "reject"}))
            for shot in sentence["shots"]:
                lines.append(f"<p>镜头 {safe(shot['start_ms'])}–{safe(shot['end_ms'])} ms · "
                             f"来源 {safe(shot['source_label'])} · 审核 {safe(shot['review_status'])}</p>")
                if shot.get("generated_visual"):
                    lines.append(f"<p><a href='/revisions/{safe(revision_id)}/shots/{safe(shot['id'])}/image' "
                                 "target='_blank'>单独查看镜头图形</a></p>")
                if shot.get("asset_id"):
                    lines.append(f"<p>素材许可：{safe(shot['license_text'])}；署名：{safe(shot['attribution'])}</p>")
                fields = {"revision_id": revision_id, "shot_id": shot["id"]}
                if shot["review_status"] != "approved":
                    lines.append(form("/review/shot", "确认镜头画面", {**fields, "decision": "approve"}))
                if shot["review_status"] != "rejected":
                    lines.append(form("/review/shot", "驳回镜头画面", {**fields, "decision": "reject"}))
            lines.append("</section>")
        lines.append("</html>")
        return "".join(lines)


@app.get("/sources/{source_id}/screenshot")
def source_screenshot(source_id: str, _reviewer: str = Depends(authenticate)):
    with opened_store() as store:
        source = store.connection.execute("SELECT snapshot_path FROM source WHERE id=?", (source_id,)).fetchone()
        if source is None:
            raise HTTPException(status_code=404, detail="Unknown source")
        screenshot = Path(source["snapshot_path"]).with_suffix(".png")
        if not screenshot.is_file():
            raise HTTPException(status_code=404, detail="Screenshot missing")
        return FileResponse(screenshot, media_type="image/png")


@app.get("/revisions/{revision_id}/shots/{shot_id}/image")
def shot_image(revision_id: str, shot_id: str, _reviewer: str = Depends(authenticate)):
    with opened_store() as store:
        row = store.connection.execute("""SELECT revision.episode_id, generated_visual.path
            FROM shot JOIN revision ON revision.id=shot.revision_id
            JOIN generated_visual ON generated_visual.shot_id=shot.id
            WHERE shot.id=? AND shot.revision_id=?""", (shot_id, revision_id)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Shot image not found")
        relative = Path(row["path"])
        if relative.is_absolute() or relative.parts[:1] != ("render_work",) or ".." in relative.parts:
            raise HTTPException(status_code=404, detail="Invalid shot path")
        image = store.root / row["episode_id"] / "revisions" / revision_id / relative
        if not image.is_file():
            raise HTTPException(status_code=404, detail="Shot image missing")
        return FileResponse(image, media_type="image/png")


@app.get("/revisions/{revision_id}/video")
def revision_video(revision_id: str, _reviewer: str = Depends(authenticate)):
    with opened_store() as store:
        try:
            revision = store.manifest(revision_id)["revision"]
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        video = store.root / revision["episode_id"] / "revisions" / revision_id / "news.mp4"
        if not video.is_file():
            raise HTTPException(status_code=404, detail="Video missing")
        return FileResponse(video, media_type="video/mp4")


@app.get("/revisions/{revision_id}/subtitles")
def revision_subtitles(revision_id: str, _reviewer: str = Depends(authenticate)):
    with opened_store() as store:
        try:
            revision = store.manifest(revision_id)["revision"]
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        subtitles = store.root / revision["episode_id"] / "revisions" / revision_id / "subtitles.srt"
        if not subtitles.is_file():
            raise HTTPException(status_code=404, detail="Subtitles missing")
        return FileResponse(subtitles, media_type="application/x-subrip")


def checked_context(store: EpisodeStore, revision_id: str, claim_id: str, source_id: str) -> None:
    row = store.connection.execute("""SELECT 1 FROM revision JOIN claim ON claim.revision_id=revision.id
        JOIN evidence ON evidence.claim_id=claim.id JOIN source ON source.id=evidence.source_id
        WHERE revision.id=? AND claim.id=? AND evidence.source_id=?
        AND source.episode_id=revision.episode_id""", (revision_id, claim_id, source_id)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Evidence is outside this revision")


@app.post("/revisions/{revision_id}/sentences/{sentence_id}/edit")
def edit_sentence(revision_id: str, sentence_id: str, text: str = Form(),
                  _reviewer: str = Depends(authenticate)):
    text = text.strip()
    if not 1 <= len(text) <= 100:
        raise HTTPException(status_code=422, detail="Sentence must have 1 to 100 characters")
    with opened_store() as store:
        try:
            manifest = store.manifest(revision_id)
            sentence = next(item for item in manifest["sentences"] if item["id"] == sentence_id)
        except (ValueError, StopIteration) as exc:
            raise HTTPException(status_code=404, detail="Sentence not found in revision") from exc
        basis = "；".join(claim["statement"] for claim in sentence["claims"])
        try:
            validation = validate_editor_edit(text, basis)
            new_revision = store.fork_revision(revision_id)
            new_sentence = store.connection.execute("""SELECT id FROM sentence
                WHERE revision_id=? AND position=?""", (new_revision, sentence["position"])).fetchone()
            store.edit_sentence(new_revision, new_sentence["id"], text, validation)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RedirectResponse(f"/revisions/{new_revision}", status_code=303)


@app.post("/review/source")
def approve_source(revision_id: str = Form(), claim_id: str = Form(), source_id: str = Form(),
                   passage_id: str = Form(), decision: str = Form(), reviewer: str = Depends(authenticate)):
    if decision not in {"approve", "reject"}:
        raise HTTPException(status_code=422, detail="Unknown review decision")
    with opened_store() as store:
        checked_context(store, revision_id, claim_id, source_id)
        try:
            store.review_capture(source_id, decision == "approve", f"{decision} by {reviewer}")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RedirectResponse(f"/revisions/{revision_id}", status_code=303)


@app.post("/review/origin")
def approve_origin(revision_id: str = Form(), claim_id: str = Form(), source_id: str = Form(),
                   passage_id: str = Form(), decision: str = Form(), _reviewer: str = Depends(authenticate)):
    if decision not in {"approve", "reject"}:
        raise HTTPException(status_code=422, detail="Unknown review decision")
    with opened_store() as store:
        checked_context(store, revision_id, claim_id, source_id)
        try:
            store.review_evidence_origin(claim_id, source_id, passage_id, decision == "approve")
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    return RedirectResponse(f"/revisions/{revision_id}", status_code=303)


@app.post("/review/sentence")
def review_sentence(revision_id: str = Form(), sentence_id: str = Form(),
                    decision: str = Form(), reviewer: str = Depends(authenticate)):
    if decision not in {"approve", "reject"}:
        raise HTTPException(status_code=422, detail="Unknown review decision")
    with opened_store() as store:
        sentence = store.connection.execute(
            "SELECT 1 FROM sentence WHERE id=? AND revision_id=?", (sentence_id, revision_id)).fetchone()
        if sentence is None:
            raise HTTPException(status_code=404, detail="Sentence is outside this revision")
        store.review_sentence(sentence_id, decision == "approve", reviewer)
    return RedirectResponse(f"/revisions/{revision_id}", status_code=303)


@app.post("/review/shot")
def review_shot(revision_id: str = Form(), shot_id: str = Form(), decision: str = Form(),
                reviewer: str = Depends(authenticate)):
    if decision not in {"approve", "reject"}:
        raise HTTPException(status_code=422, detail="Unknown review decision")
    with opened_store() as store:
        shot = store.connection.execute("SELECT 1 FROM shot WHERE id=? AND revision_id=?",
                                        (shot_id, revision_id)).fetchone()
        if shot is None:
            raise HTTPException(status_code=404, detail="Shot is outside this revision")
        store.review_shot(shot_id, decision == "approve", reviewer)
    return RedirectResponse(f"/revisions/{revision_id}", status_code=303)


@app.post("/revisions/{revision_id}/checked")
def mark_checked(revision_id: str, _reviewer: str = Depends(authenticate)):
    with opened_store() as store:
        store.mark_checked(revision_id)
    return RedirectResponse(f"/revisions/{revision_id}", status_code=303)


@app.post("/revisions/{revision_id}/approve")
def approve_revision(revision_id: str, reviewer: str = Depends(authenticate)):
    with opened_store() as store:
        try:
            store.approve_revision(revision_id, reviewer)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RedirectResponse(f"/revisions/{revision_id}", status_code=303)

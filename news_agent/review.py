"""Internal, authenticated review interface for evidence and episode revisions."""

from __future__ import annotations

import html
import os
import secrets
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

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


def friendly_time(value) -> str:
    """把 ISO 时间戳格式化为友好的中文短格式，无法解析时原样返回。"""
    if not value:
        return ""
    from datetime import datetime
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return str(value)


class JobRequest(BaseModel):
    kind: str
    payload: dict
    idempotency_key: str | None = None


PAGE_STYLE = """<style>
:root{--bg:#f5f7fb;--surface:#ffffff;--ink:#1a2333;--ink-soft:#5b6b84;--line:#e6eaf2;--brand:#2563eb;--brand-deep:#1d4ed8;--brand-ink:#1e3a8a;--accent:#f59e0b;--ok:#059669;--warn:#d97706;--bad:#dc2626;--radius:16px;--shadow-sm:0 1px 2px rgba(16,24,40,.05),0 1px 3px rgba(16,24,40,.06);--shadow-md:0 4px 16px rgba(16,24,40,.08);--shadow-lg:0 12px 32px rgba(16,24,40,.12)}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
body::before{content://;position:fixed;inset:0;z-index:-1;background:radial-gradient(1200px 500px at 15% -10%,#dbeafe 0%,transparent 55%),radial-gradient(900px 420px at 90% 0%,#fef3c7 0%,transparent 50%)}
a{color:var(--brand);text-decoration:none}a:hover{color:var(--brand-deep)}
header{position:sticky;top:0;z-index:50;background:linear-gradient(135deg,#0f1b33 0%,#13244a 55%,#1c3a6b 100%);color:#fff;padding:0 max(24px,calc((100vw - 1180px)/2));box-shadow:0 2px 16px rgba(15,27,51,.28)}
header .bar{display:flex;align-items:center;gap:14px;height:64px}
header .brand{display:flex;align-items:center;gap:12px;color:#fff;font-weight:700;font-size:18px;letter-spacing:.2px}
header .logo{width:34px;height:34px;border-radius:9px;background:linear-gradient(135deg,#3b82f6,#8b5cf6);display:grid;place-items:center;font-size:18px;box-shadow:0 2px 8px rgba(59,130,246,.5)}
header .crumb{color:#b9c7de;font-size:14px;margin-left:2px}
header .bar a{color:#fff}header .bar a:hover{color:#dbeafe}
main{max-width:1180px;margin:0 auto;padding:36px 24px 80px}
.hero{margin:8px 0 28px}.hero h1{font-size:30px;font-weight:800;letter-spacing:-.3px;margin:0 0 8px;color:#0f1b33}
.hero p{margin:0;color:var(--ink-soft);font-size:16px}
.grid{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(320px,.85fr);gap:24px;align-items:start}
.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:26px;margin-bottom:24px;box-shadow:var(--shadow-sm);transition:box-shadow .18s ease,transform .18s ease}
.card:hover{box-shadow:var(--shadow-md)}
.card h2{display:flex;align-items:center;gap:10px;font-size:17px;font-weight:700;margin:0 0 6px;color:#0f1b33}
.card h2::before{content://;width:4px;height:18px;border-radius:2px;background:linear-gradient(180deg,#3b82f6,#8b5cf6)}
.card .hint{color:var(--ink-soft);font-size:14px;margin:0 0 18px}
h1{font-size:26px;margin:0 0 10px}p{margin:8px 0;color:var(--ink-soft)}
label{display:block;font-weight:600;font-size:14px;color:#334155;margin:16px 0 6px}
label:first-of-type{margin-top:0}
input,textarea,select{width:100%;font:inherit;color:var(--ink);border:1px solid #cfd8e6;border-radius:10px;padding:11px 13px;background:#fff;transition:border-color .15s ease,box-shadow .15s ease}
input:focus,textarea:focus,select:focus{outline:none;border-color:var(--brand);box-shadow:0 0 0 3px rgba(37,99,235,.14)}
textarea{min-height:96px;resize:vertical;line-height:1.5}
button,.button{display:inline-flex;align-items:center;justify-content:center;gap:7px;border:0;border-radius:10px;background:linear-gradient(135deg,#2563eb,#3b82f6);color:#fff;padding:11px 20px;font:600 15px/1 inherit;cursor:pointer;text-decoration:none;box-shadow:0 2px 8px rgba(37,99,235,.28);transition:transform .12s ease,box-shadow .15s ease,filter .15s ease}
button:hover,.button:hover{transform:translateY(-1px);box-shadow:0 5px 16px rgba(37,99,235,.38);filter:brightness(1.04)}
button:active,.button:active{transform:translateY(0)}
button.secondary,.button.secondary{background:#fff;color:#334155;border:1px solid #cfd8e6;box-shadow:none}
button.secondary:hover,.button.secondary:hover{border-color:#94a3b8;box-shadow:var(--shadow-sm)}
button.danger{background:linear-gradient(135deg,#dc2626,#ef4444);box-shadow:0 2px 8px rgba(220,38,38,.25)}
button.ok{background:linear-gradient(135deg,#059669,#10b981);box-shadow:0 2px 8px rgba(5,150,105,.25)}
.muted{color:var(--ink-soft);font-size:14px}
.status{display:inline-flex;align-items:center;gap:6px;border-radius:999px;padding:3px 12px;font-size:13px;font-weight:600;line-height:1.6;white-space:nowrap}
.status::before{content://;width:7px;height:7px;border-radius:50%;background:currentColor}
.status.pending,.status.queued{background:#fff7ed;color:#c2410c}
.status.running{background:#eff6ff;color:#1d4ed8}
.status.approved,.status.completed{background:#ecfdf5;color:#047857}
.status.draft{background:#f1f5f9;color:#475569}
.status.failed,.status.cancelled,.status.rejected{background:#fef2f2;color:#b91c1c}
.status.needs_review{background:#fdf4ff;color:#a21caf}
.row{display:flex;align-items:center;justify-content:space-between;gap:14px;border-top:1px solid var(--line);padding:14px 2px;transition:background .12s ease}
.row:first-of-type{border:0}.row:hover{background:#fafbfe;margin:0 -8px;padding:14px 10px;border-radius:10px}
.row a{color:#0f1b33;font-weight:600;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row a:hover{color:var(--brand)}
.row .meta{color:var(--ink-soft);font-size:13px;margin-top:2px}
.actions{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.actions form{margin:0}
.kv{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0}.kv .chip{background:#f1f5f9;border:1px solid #e2e8f0;border-radius:8px;padding:4px 10px;font-size:13px;color:#475569}
.video-frame{border-radius:var(--radius);overflow:hidden;box-shadow:var(--shadow-md);border:1px solid var(--line)}
video{max-width:100%;display:block;background:#000}
section.review{border:1px solid var(--line);border-radius:var(--radius);padding:24px;margin:20px 0;background:var(--surface);box-shadow:var(--shadow-sm)}
section.review h2{font-size:17px;margin:0 0 12px;color:#0f1b33}
blockquote{background:#f8fafc;border-left:4px solid var(--brand);padding:14px 16px;margin:12px 0;border-radius:0 10px 10px 0;color:#334155}
details{border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:10px 0;background:#fff}
details summary{cursor:pointer;font-weight:600;color:var(--brand);font-size:14px}
details[open]{background:#f8fafc}
small{color:var(--ink-soft)}
.badge{display:inline-block;border-radius:6px;padding:1px 8px;font-size:12px;font-weight:600}
.badge.approved{background:#ecfdf5;color:#047857}.badge.pending{background:#fff7ed;color:#c2410c}.badge.rejected{background:#fef2f2;color:#b91c1c}
.toolbar{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:20px}
.toolbar .actions{margin-left:auto}
@media(max-width:760px){.grid{grid-template-columns:1fr}main{padding:24px 15px 60px}header .crumb{display:none}.row{flex-direction:column;align-items:flex-start}}
</style>"""


def page(title: str, body: str, *, refresh: bool = False) -> str:
    auto = '<meta http-equiv="refresh" content="8">' if refresh else ""
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">{auto}'
            f'<title>{safe(title)} · 新闻视频 Agent</title>{PAGE_STYLE}</head><body>'
            '<header><div class="bar"><a class="brand" href="/"><span class="logo">📰</span>' f'新闻视频 Agent</a><span class="crumb">{safe(title)}</span></div></header>' '<main>' + body + '</main></body></html>')


@app.get("/", response_class=HTMLResponse)
def dashboard(_reviewer: str = Depends(authenticate)) -> str:
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        jobs = queue.recent()
    finally:
        queue.close()
    rows = []
    for job in jobs:
        subject = job["payload"].get("topic") or job["payload"].get("revision_id", "")
        rows.append(f'<div class="row"><div style="flex:1;min-width:0"><a href="/jobs/{safe(job["id"])}/view">'
                    f'{safe(subject)}</a>'
                    f'<div class="meta">{safe(job["kind"])} · {safe(job["created_at"])} · {safe(job["id"][:8])}</div></div>'
                    f'<span class="status {safe(job["status"])}">{safe(job["status"])}</span></div>')
    body = ('<div class="hero"><h1>新闻工作台</h1>'
            '<p>从主题或来源链接启动调查，在任务完成后逐句审阅证据与视频。</p></div>'
            '<div class="grid"><section class="card"><h2>创建新闻任务</h2>'
            '<p class="hint">输入一个新闻主题，Agent 会自动检索、抓取信源并生成可审核的视频稿。</p>'
            '<form method="post" action="/start"><label for="topic">新闻主题</label>'
            '<input id="topic" name="topic" maxlength="300" placeholder="例如：某地暴雨最新情况；也可只填写下方链接">'
            '<label for="urls">来源链接（可选，每行一个）</label>'
            '<textarea id="urls" name="urls" placeholder="https://..."></textarea>'
            '<div style="display:grid;grid-template-columns:1fr 1fr;gap:14px">'
            '<div><label for="duration">视频时长</label><select id="duration" name="duration">'
            '<option value="60">1 分钟</option><option value="90" selected>1 分 30 秒</option>'
            '<option value="120">2 分钟</option><option value="180">3 分钟</option></select></div>'
            '<div><label for="style">风格</label><select id="style" name="style">'
            '<option value="flash">快讯</option><option value="analysis">深度解读</option></select></div>'
            '</div>'
            '<p class="muted">启动任务需要后台 worker 运行。来源仍需逐条核查。</p>'
            '<button type="submit">开始调查</button></form></section>'
            '<section class="card"><h2>最近任务</h2>'
            '<p class="hint">最近提交的调查任务及其状态</p>'
            + (''.join(rows) or '<p>还没有任务。</p>') + '</section></div>')
    return page("工作台", body)


@app.post("/start")
def start_from_form(topic: str = Form(""), urls: str = Form(""), duration: int = Form(90),
                    style: str = Form("flash"), _reviewer: str = Depends(authenticate)):
    links = [line.strip() for line in urls.splitlines() if line.strip()]
    if ((not topic.strip() and not links) or len(topic) > 300 or len(links) > 12
            or style not in {"flash", "analysis"}
            or any(urlparse(link).scheme not in {"http", "https"} or not urlparse(link).netloc
                   for link in links)):
        raise HTTPException(status_code=422, detail="Invalid topic, source links or style")
    subject = topic.strip() or "根据所提供的新闻资料制作报道"
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            job_id = queue.submit("research", {"topic": subject, "urls": links,
                                               "duration": duration, "style": style,
                                               "search_api": None})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        queue.close()
    return RedirectResponse(f"/jobs/{job_id}/view", status_code=303)


@app.get("/jobs/{job_id}/view", response_class=HTMLResponse)
def job_page(job_id: str, _reviewer: str = Depends(authenticate)) -> str:
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            job = queue.get(job_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        queue.close()
    result = job.get("result") or {}
    revision = result.get("revision_id") if isinstance(result, dict) else None
    actions = []
    if revision:
        actions.append(f'<a class="button" href="/revisions/{safe(revision)}">审阅稿件和证据</a>')
    if job["status"] in {"queued", "running"}:
        actions.append(f'<form method="post" action="/jobs/{safe(job_id)}/cancel/view"><button class="secondary">取消任务</button></form>')
    if job["status"] in {"failed", "cancelled"}:
        actions.append(f'<form method="post" action="/jobs/{safe(job_id)}/retry/view"><button>重试任务</button></form>')
    body = (f'<div class="card"><a href="/">← 返回工作台</a>'
            f'<h1 style="margin-top:14px">{safe(job["payload"].get("topic") or job["kind"])}</h1>'
            f'<div class="kv"><span class="status {safe(job["status"])}">{safe(job["status"])}</span>'
            f'<span class="chip">尝试 {safe(job["attempts"])} / {safe(job["max_attempts"])}</span>'
            f'<span class="chip">任务 {safe(job_id[:8])}</span></div>'
            f'<p class="muted">更新于 {safe(job["updated_at"])}</p>'
            + (f'<p>结果：{safe(result.get("status", "已完成"))}</p>' if result else '')
            + (f'<div class="card" style="border-left:4px solid #dc2626;background:#fef2f2"><p style="color:#b91c1c;margin:0">错误：{safe(job["last_error"])}</p></div>' if job["last_error"] else '')
            + '<div class="actions" style="margin-top:18px">' + ''.join(actions) + '</div></div>')
    return page("任务详情", body, refresh=job["status"] in {"queued", "running"})


@app.post("/jobs/{job_id}/{action}/view")
def job_form_action(job_id: str, action: str, _reviewer: str = Depends(authenticate)):
    if action not in {"cancel", "retry"}:
        raise HTTPException(status_code=404, detail="Unknown action")
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            getattr(queue, action)(job_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        queue.close()
    return RedirectResponse(f"/jobs/{job_id}/view", status_code=303)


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
    cls = "ok" if any(k in label for k in ("确认", "批准")) else ("danger" if any(k in label for k in ("驳回", "取消")) else "secondary")
    return f'<form method="post" action="{safe(action)}">{hidden}<button class="{cls}">{safe(label)}</button></form>'


@app.get("/revisions/{revision_id}", response_class=HTMLResponse)
def revision_page(revision_id: str, _reviewer: str = Depends(authenticate)) -> str:
    with opened_store() as store:
        try:
            manifest = store.manifest(revision_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        revision = manifest["revision"]
        lines = ["<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
                 "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                 "<title>新闻视频审核</title>", PAGE_STYLE,
                 "<style>section.review{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:24px;margin:20px 0;box-shadow:var(--shadow-sm)}"
                 "section.review h2{font-size:17px;margin:0 0 12px;color:#0f1b33}"
                 "blockquote{background:#f8fafc;border-left:4px solid var(--brand);padding:14px 16px;margin:12px 0;border-radius:0 10px 10px 0;color:#334155}"
                 "details{border:1px solid var(--line);border-radius:10px;padding:10px 14px;margin:10px 0;background:#fff}"
                 "details summary{cursor:pointer;font-weight:600;color:var(--brand);font-size:14px}"
                 "video{max-width:100%;display:block;background:#000}small{color:var(--ink-soft)}form{margin:10px 0}"
                 ".verdict{display:flex;gap:8px;flex-wrap:wrap;margin:8px 0 4px}"
                 ".verdict form{margin:0}"
                 ".shot{background:#f8fafc;border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:12px 0}"
                 "</style></head><body>"
                 "<header><div class='bar'><a class='brand' href='/'><span class='logo'>📰</span>"
                 f"新闻视频 Agent</a><span class='crumb'>审核版本 {safe(revision_id[:8])}</span></div></header><main>",
                 f"<div class='hero'><h1>审核版本 {safe(revision_id[:8])}</h1>"
                 f"<p>状态 <span class='status {safe(revision['status'])}'>{safe(revision['status'])}</span> · 核查截止 {safe(friendly_time(revision['checked_at']))}</p></div>"]
        if revision["status"] == "draft":
            lines.append('<div class="card" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center">'
                         '<div style="font-weight:700;margin-right:auto">发布流程</div>')
            lines.append(form(f"/revisions/{revision_id}/checked", "确认核查截止时间", {}))
            lines.append(f'<form method="post" action="/revisions/{safe(revision_id)}/render/view" style="display:flex;gap:8px;align-items:center;margin:0">'
                         '<label style="margin:0">时长 <select name="duration" style="width:auto">'
                         '<option value="60">60</option><option value="90" selected>90</option>'
                         '<option value="120">120</option><option value="180">180</option>'
                         '</select></label><button class="secondary">生成视频草稿</button></form>')
            lines.append(form(f"/revisions/{revision_id}/approve", "批准此版本", {}))
            lines.append('</div>')
        video = store.root / revision["episode_id"] / "revisions" / revision_id / "news.mp4"
        if video.is_file():
            lines.append(f"<section class='review'><h2>成片预览</h2><div class='video-frame'>"
                         f"<video controls src='/revisions/{safe(revision_id)}/video'></video></div>"
                         f"<p><a href='/revisions/{safe(revision_id)}/subtitles'>查看字幕时间轴</a></p></section>")
        for sentence in manifest["sentences"]:
            lines.append(f"<section class='review'><h2><span class='badge {safe(sentence['review_status'])}'>句 {safe(sentence['position'])}</span>"
                         f" {safe(sentence['text'])}</h2>")
            lines.append(f"<p class='muted'>稿句审核：{safe(sentence['review_status'])} · 审核人：{safe(sentence['reviewed_by'])}</p>")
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
                lines.append(f"<div class='shot'><p style='margin:0 0 6px'><strong>镜头</strong> "
                             f"{safe(shot['start_ms'])}–{safe(shot['end_ms'])} ms · "
                             f"来源 {safe(shot['source_label'])} · "
                             f"<span class='badge {safe(shot['review_status'])}'>{safe(shot['review_status'])}</span></p>")
                if shot.get("generated_visual"):
                    lines.append(f"<p style='margin:4px 0'><a href='/revisions/{safe(revision_id)}/shots/{safe(shot['id'])}/image' "
                                 "target='_blank'>🖼 单独查看镜头图形</a></p>")
                if shot.get("asset_id"):
                    lines.append(f"<p class='muted' style='margin:4px 0'>素材许可：{safe(shot['license_text'])} · 署名：{safe(shot['attribution'])}</p>")
                fields = {"revision_id": revision_id, "shot_id": shot["id"]}
                verdict = []
                if shot["review_status"] != "approved":
                    verdict.append(form("/review/shot", "确认镜头画面", {**fields, "decision": "approve"}))
                if shot["review_status"] != "rejected":
                    verdict.append(form("/review/shot", "驳回镜头画面", {**fields, "decision": "reject"}))
                if verdict:
                    lines.append("<div class='verdict'>" + "".join(verdict) + "</div>")
                lines.append("</div>")
            lines.append("</section>")
        lines.append("</main></body></html>")
        return "".join(lines)


@app.post("/revisions/{revision_id}/render/view")
def render_from_form(revision_id: str, duration: int = Form(90),
                     _reviewer: str = Depends(authenticate)):
    with opened_store() as store:
        try:
            revision = store.manifest(revision_id)["revision"]
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if revision["status"] != "draft":
            raise HTTPException(status_code=409, detail="Only drafts can be rendered")
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        try:
            job_id = queue.submit("render", {"revision_id": revision_id, "duration": duration})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        queue.close()
    return RedirectResponse(f"/jobs/{job_id}/view", status_code=303)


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

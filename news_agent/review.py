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
:root{
--bg:#f6f7f9;--surface:#fff;--ink:#0f172a;--ink-2:#334155;--ink-soft:#64748b;
--line:#e8ecf2;--line-2:#eef1f6;
--brand:#4f46e5;--brand-deep:#4338ca;--brand-soft:#eef2ff;--brand-ink:#312e81;
--accent:#0ea5e9;--ok:#059669;--ok-soft:#ecfdf5;--warn:#d97706;--warn-soft:#fffbeb;
--bad:#dc2626;--bad-soft:#fef2f2;--purple:#7c3aed;--purple-soft:#f5f3ff;
--radius:12px;--radius-lg:16px;
--shadow-sm:0 1px 2px rgba(16,24,40,.05);--shadow-md:0 4px 12px rgba(16,24,40,.07);
--shadow-lg:0 16px 40px rgba(16,24,40,.12);
}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--brand);text-decoration:none}a:hover{color:var(--brand-deep)}
button{font-family:inherit}
/* ===== 布局骨架 ===== */
.shell{display:flex;min-height:100vh}
.sidebar{width:232px;flex-shrink:0;background:#fff;border-right:1px solid var(--line);position:sticky;top:0;height:100vh;display:flex;flex-direction:column;padding:20px 14px}
.sidebar .brand{display:flex;align-items:center;gap:10px;padding:6px 10px 18px;font-weight:700;font-size:16px;color:var(--ink)}
.sidebar .brand .logo{width:32px;height:32px;border-radius:8px;background:linear-gradient(135deg,#4f46e5,#0ea5e9);display:grid;place-items:center;font-size:16px;box-shadow:0 2px 8px rgba(79,70,229,.35)}
.sidebar nav{display:flex;flex-direction:column;gap:2px;margin-top:6px}
.sidebar nav a{display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:8px;color:var(--ink-2);font-weight:500;font-size:14px}
.sidebar nav a:hover{background:#f4f6fa;color:var(--ink)}
.sidebar nav a.active{background:var(--brand-soft);color:var(--brand-deep);font-weight:600}
.sidebar nav a .ico{width:18px;text-align:center}
.sidebar .nav-group{margin-top:22px;padding:0 4px}
.sidebar .nav-title{font-size:11px;font-weight:600;color:var(--ink-soft);text-transform:uppercase;letter-spacing:.5px;margin-bottom:8px}
.sidebar .nav-hint{display:flex;align-items:center;gap:10px;padding:7px 10px;border-radius:8px;font-size:13px;color:var(--ink-soft)}
.sidebar .nav-hint .ico{width:20px;height:20px;border-radius:50%;background:#f1f5f9;color:#64748b;display:grid;place-items:center;font-size:11px;font-weight:700;flex-shrink:0}
.sidebar .nav-hint:last-child .ico{background:var(--ok-soft);color:#047857}
.sidebar .foot{margin-top:auto;padding:12px 10px;font-size:12px;color:var(--ink-soft);border-top:1px solid var(--line)}
.main{flex:1;min-width:0;padding:32px 40px 72px;max-width:1280px}
.topbar{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:28px}
.topbar .title h1{font-size:22px;font-weight:700;margin:0;letter-spacing:-.3px}
.topbar .title p{margin:4px 0 0;color:var(--ink-soft);font-size:14px}
/* ===== 卡片 ===== */
.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-lg);padding:24px;box-shadow:var(--shadow-sm)}
.card+.card{margin-top:20px}
.card h2{font-size:16px;font-weight:700;margin:0 0 4px;color:var(--ink)}
.card .hint{color:var(--ink-soft);font-size:13px;margin:0 0 20px}
/* ===== 统计卡 ===== */
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:24px}
.stat{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-lg);padding:18px 20px;box-shadow:var(--shadow-sm)}
.stat .num{font-size:28px;font-weight:700;letter-spacing:-.5px}
.stat .lbl{font-size:13px;color:var(--ink-soft);margin-top:2px}
.stat .dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
/* ===== 表单 ===== */
.field{margin-bottom:18px}
label{display:block;font-weight:600;font-size:13px;color:var(--ink-2);margin-bottom:7px}
input,textarea,select{width:100%;font:inherit;color:var(--ink);border:1px solid #d3dae6;border-radius:9px;padding:10px 13px;background:#fff;transition:border-color .15s,box-shadow .15s}
input:focus,textarea:focus,select:focus{outline:none;border-color:var(--brand);box-shadow:0 0 0 3px rgba(79,70,229,.13)}
textarea{min-height:92px;resize:vertical;line-height:1.5}
.form-row{display:grid;grid-template-columns:1fr 1fr;gap:14px}
/* ===== 按钮 ===== */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;border:1px solid transparent;border-radius:9px;padding:10px 18px;font:600 14px/1 inherit;cursor:pointer;text-decoration:none;transition:all .13s}
.btn-primary{background:var(--brand);color:#fff;box-shadow:0 1px 3px rgba(79,70,229,.3)}
.btn-primary:hover{background:var(--brand-deep)}
.btn-ghost{background:#fff;color:var(--ink-2);border-color:#d3dae6}
.btn-ghost:hover{border-color:#9aa5b8;color:var(--ink)}
.btn-ok{background:var(--ok);color:#fff}
.btn-ok:hover{background:#047857}
.btn-danger{background:var(--bad);color:#fff}
.btn-danger:hover{background:#b91c1c}
.btn-danger-soft{background:#fff;color:var(--bad);border-color:#fecaca}
.btn-danger-soft:hover{background:var(--bad-soft);border-color:#fca5a5}
.btn-sm{padding:7px 14px;font-size:13px;border-radius:8px}
.btn:active{transform:translateY(1px)}
/* ===== 徽章 ===== */
.badge{display:inline-flex;align-items:center;gap:5px;border-radius:999px;padding:2px 11px;font-size:12px;font-weight:600;line-height:1.7;white-space:nowrap}
.badge::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.badge.queued,.badge.pending{background:var(--warn-soft);color:#b45309}
.badge.running{background:#eff6ff;color:#1d4ed8}
.badge.approved,.badge.completed{background:var(--ok-soft);color:#047857}
.badge.draft{background:#f1f5f9;color:#475569}
.badge.failed,.badge.cancelled,.badge.rejected{background:var(--bad-soft);color:#b91c1c}
.badge.needs_review{background:var(--purple-soft);color:#6d28d9}
/* ===== 任务列表 ===== */
.tasklist{display:flex;flex-direction:column;gap:10px}
.task{display:flex;align-items:center;gap:16px;padding:15px 16px;border:1px solid var(--line);border-radius:11px;background:#fff;transition:all .13s}
.task:hover{border-color:#c7d0df;box-shadow:var(--shadow-md)}
.task .t-main{flex:1;min-width:0}
.task .t-title{font-weight:600;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.task .t-title:hover{color:var(--brand)}
.task .t-meta{font-size:12px;color:var(--ink-soft);margin-top:3px}
.empty{padding:40px 20px;text-align:center;color:var(--ink-soft)}
.empty .big{font-size:36px;margin-bottom:8px}
/* ===== 元信息 chip ===== */
.kv{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}
.chip{background:#f1f5f9;border:1px solid #e2e8f0;border-radius:8px;padding:3px 11px;font-size:13px;color:#475569}
/* ===== 详情页 ===== */
.detail-head{display:flex;align-items:flex-start;justify-content:space-between;gap:20px;flex-wrap:wrap}
.detail-head .d-title{font-size:22px;font-weight:700;margin:8px 0 4px;letter-spacing:-.3px}
.backlink{display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--ink-soft)}
.backlink:hover{color:var(--brand)}
.errbox{border-left:4px solid var(--bad);background:var(--bad-soft);border-radius:0 10px 10px 0;padding:14px 18px;margin-top:16px}
.errbox p{color:#b91c1c;margin:0}
/* ===== 审核页 ===== */
.review-card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius-lg);margin-bottom:20px;overflow:hidden;box-shadow:var(--shadow-sm)}
.review-head{display:flex;align-items:flex-start;gap:14px;padding:20px 24px;border-bottom:1px solid var(--line);background:#fbfcfe}
.review-head .s-text{flex:1;font-size:16px;font-weight:600;line-height:1.5;color:var(--ink)}
.review-head .s-num{flex-shrink:0;width:34px;height:34px;border-radius:9px;background:var(--brand);color:#fff;display:grid;place-items:center;font-weight:700;font-size:14px}
.review-head .s-meta{margin-top:8px;font-size:12px;color:var(--ink-soft)}
.review-body{padding:0 24px 20px}
.review-actions{display:flex;gap:10px;flex-wrap:wrap;padding:16px 24px;border-top:1px solid var(--line);background:#fff}
.claim{margin:18px 0;padding:16px 18px;background:#f8fafc;border:1px solid var(--line-2);border-radius:10px}
.claim .fact{font-weight:600;color:var(--ink);margin-bottom:10px}
.quote-label{font-size:12px;color:var(--ink-soft);font-weight:600;margin:10px 0 2px}
.sep{color:#cbd5e1;margin:0 6px}
.evidence{margin:12px 0;padding-left:14px;border-left:2px solid #e2e8f0}
.evidence-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:12px;padding-top:10px;border-top:1px dashed var(--line-2)}
.evidence blockquote{background:#fff;border:1px solid var(--line-2);border-radius:0 8px 8px 0;border-left:3px solid var(--accent);padding:11px 15px;margin:8px 0;color:var(--ink-2);font-size:14px}
details{border:1px solid var(--line);border-radius:9px;padding:8px 13px;margin:8px 0;background:#fff}
details summary{cursor:pointer;font-weight:600;color:var(--brand);font-size:13px}
details[open]{background:#f8fafc}
.src-line{font-size:13px;color:var(--ink-soft);margin:8px 0}
.src-line a{font-weight:500}
small{color:var(--ink-soft)}
.shot{background:#fff;border:1px solid var(--line-2);border-radius:10px;padding:13px 16px;margin:12px 0}
.shot .shot-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.verdict{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.verdict form{margin:0}
form{margin:8px 0}
.video-frame{border-radius:var(--radius-lg);overflow:hidden;box-shadow:var(--shadow-md);border:1px solid var(--line)}
video{max-width:100%;display:block;background:#000}
.blockquote-plain{background:#fff;border-left:3px solid var(--accent);padding:11px 15px;margin:8px 0;color:var(--ink-2)}
.muted{color:var(--ink-soft)}
.actions-row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
@media(max-width:860px){.sidebar{display:none}.main{padding:20px 16px 60px}.stats{grid-template-columns:repeat(2,1fr)}.form-row{grid-template-columns:1fr}}
</style>"""


def page(title: str, body: str, *, refresh: bool = False, active: str = "dashboard") -> str:
    auto = '<meta http-equiv="refresh" content="8">' if refresh else ""
    nav_items = [
        ("dashboard", "/", "工作台", "▦"),
    ]
    nav = "".join(
        f'<a href="{href}" class="{"active" if key == active else ""}"><span class="ico">{ico}</span>{label}</a>'
        for key, href, label, ico in nav_items
    )
    # 侧边栏分组：工作台 + 流程说明（静态，不引入无 GET 路由的链接）
    sidebar_foot = (
        '<div class="nav-group"><div class="nav-title">流程</div>'
        '<div class="nav-hint"><span class="ico">1</span>启动调查</div>'
        '<div class="nav-hint"><span class="ico">2</span>逐句审核</div>'
        '<div class="nav-hint"><span class="ico">3</span>渲染批准</div></div>'
    )
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">{auto}'
            f'<title>{safe(title)} · 新闻视频 Agent</title>{PAGE_STYLE}</head><body>'
            '<div class="shell"><aside class="sidebar">'
            '<a class="brand" href="/"><span class="logo">📰</span>新闻视频 Agent</a>'
            f'<nav>{nav}</nav>'
            + sidebar_foot +
            '<div class="foot">新闻采编 · 审核工作台</div>'
            '</aside><div class="main">' + body + '</div></div></body></html>')


@app.get("/", response_class=HTMLResponse)
def dashboard(_reviewer: str = Depends(authenticate)) -> str:
    queue = JobStore(Path(os.environ.get("NEWS_AGENT_RUNS_DIR", "runs")))
    try:
        jobs = queue.recent()
    finally:
        queue.close()
    rows = []
    status_ok = {"completed", "approved"}
    status_bad = {"failed", "cancelled", "rejected"}
    status_run = {"queued", "running"}
    n_ok = n_run = n_bad = 0
    for job in jobs:
        st = job["status"]
        if st in status_ok:
            n_ok += 1
        elif st in status_run:
            n_run += 1
        else:
            n_bad += 1
        subject = job["payload"].get("topic") or job["payload"].get("revision_id", "") or job["kind"]
        rows.append(
            f'<div class="task"><div class="t-main">'
            f'<a class="t-title" href="/jobs/{safe(job["id"])}/view">{safe(subject)}</a>'
            f'<div class="t-meta">{safe(job["kind"])} · {safe(friendly_time(job["created_at"]))} · #{safe(job["id"][:8])}</div></div>'
            f'<span class="badge {safe(st)}">{safe(st)}</span></div>'
        )
    tasklist = '<div class="tasklist">' + (''.join(rows) or '<div class="empty"><div class="big">🗞️</div><div>还没有任务，从左侧创建第一个新闻调查</div></div>') + '</div>'
    # 已有稿件与版本（融合远程 origin/main 的功能，用新版样式）
    with opened_store() as store:
        revisions = store.connection.execute(
            """SELECT revision.id, revision.status, revision.created_at, episode.topic,
                      (SELECT COUNT(*) FROM sentence WHERE sentence.revision_id=revision.id) AS sentence_count
               FROM revision JOIN episode ON episode.id=revision.episode_id
               ORDER BY revision.created_at DESC, revision.rowid DESC LIMIT 20"""
        ).fetchall()
    revision_rows = [
        f'<div class="task"><div class="t-main">'
        f'<a class="t-title" href="/revisions/{safe(item["id"])}">{safe(item["topic"])}</a>'
        f'<div class="t-meta">{safe(item["sentence_count"])} 句 · {safe(friendly_time(item["created_at"]))} · #{safe(item["id"][:8])}</div></div>'
        f'<span class="badge {safe(item["status"])}">{safe(item["status"])}</span></div>'
        for item in revisions
    ]
    revision_list = '<div class="tasklist">' + (''.join(revision_rows) or '<div class="empty"><div class="big">📄</div><div>还没有稿件</div></div>') + '</div>'
    stats = (
        '<div class="stats">'
        f'<div class="stat"><div class="num" style="color:#4f46e5">{len(jobs)}</div><div class="lbl">全部任务</div></div>'
        f'<div class="stat"><div class="num" style="color:#0ea5e9">{n_run}</div><div class="lbl"><span class="dot" style="background:#0ea5e9"></span>进行中</div></div>'
        f'<div class="stat"><div class="num" style="color:#059669">{n_ok}</div><div class="lbl"><span class="dot" style="background:#059669"></span>已完成</div></div>'
        f'<div class="stat"><div class="num" style="color:#dc2626">{n_bad}</div><div class="lbl"><span class="dot" style="background:#dc2626"></span>异常</div></div>'
        '</div>'
    )
    body = (
        '<div class="topbar"><div class="title"><h1>新闻工作台</h1>'
        '<p>从主题或来源链接启动调查，完成后逐句审阅证据与视频。</p></div></div>'
        + stats
        + '<div class="card"><h2>创建新闻任务</h2>'
        '<p class="hint">输入一个新闻主题，Agent 会自动检索、抓取信源并生成可审核的视频稿。</p>'
        '<form method="post" action="/start">'
        '<div class="field"><label for="topic">新闻主题</label>'
        '<input id="topic" name="topic" maxlength="300" placeholder="例如：某地暴雨最新情况；也可只填写下方链接"></div>'
        '<div class="field"><label for="urls">来源链接（可选，每行一个）</label>'
        '<textarea id="urls" name="urls" placeholder="https://..."></textarea></div>'
        '<div class="form-row">'
        '<div class="field"><label for="duration">视频时长</label><select id="duration" name="duration">'
        '<option value="60">1 分钟</option><option value="90" selected>1 分 30 秒</option>'
        '<option value="120">2 分钟</option><option value="180">3 分钟</option></select></div>'
        '<div class="field"><label for="style">风格</label><select id="style" name="style">'
        '<option value="flash">快讯</option><option value="analysis">深度解读</option></select></div>'
        '</div>'
        '<p class="muted" style="font-size:12px">启动任务需要后台 worker 运行。来源仍需逐条核查。</p>'
        '<button class="btn btn-primary" type="submit">开始调查</button></form></div>'
        '<div class="card"><h2>最近任务</h2><p class="hint">最近提交的调查任务及其状态</p>'
        + tasklist + '</div>'
        '<div class="card"><h2>已有稿件与版本</h2><p class="hint">已生成的稿件版本，点击进入审核</p>'
        + revision_list + '</div>'
    )
    return page("工作台", body, active="dashboard")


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
        actions.append(f'<a class="btn btn-primary" href="/revisions/{safe(revision)}">审阅稿件和证据</a>')
    if job["status"] in {"queued", "running"}:
        actions.append(f'<form method="post" action="/jobs/{safe(job_id)}/cancel/view"><button class="btn btn-ghost">取消任务</button></form>')
    if job["status"] in {"failed", "cancelled"}:
        actions.append(f'<form method="post" action="/jobs/{safe(job_id)}/retry/view"><button class="btn btn-primary">重试任务</button></form>')
    action_btns = ''.join(actions)
    err = (f'<div class="errbox"><p>错误：{safe(job["last_error"])}</p></div>' if job["last_error"] else '')
    result_line = (f'<div class="kv"><span class="chip">结果：{safe(result.get("status", "已完成"))}</span></div>' if result else '')
    body = (
        '<div class="topbar"><div class="title"><a class="backlink" href="/">← 返回工作台</a>'
        f'<h1 class="d-title">{safe(job["payload"].get("topic") or job["kind"])}</h1>'
        f'<p>任务 #{safe(job_id[:8])} · 更新于 {safe(friendly_time(job["updated_at"]))}</p></div>'
        f'<div class="actions-row"><span class="badge {safe(job["status"])}">{safe(job["status"])}</span></div></div>'
        '<div class="card">'
        '<div class="kv">'
        f'<span class="chip">任务类型：{safe(job["kind"])}</span>'
        f'<span class="chip">尝试：{safe(job["attempts"])} / {safe(job["max_attempts"])}</span>'
        f'<span class="chip">创建：{safe(friendly_time(job["created_at"]))}</span>'
        '</div>'
        + result_line
        + err
        + (f'<div class="actions-row" style="margin-top:18px">{action_btns}</div>' if action_btns else '')
        + '</div>'
    )
    return page("任务详情", body, refresh=job["status"] in {"queued", "running"}, active="dashboard")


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


def form(action: str, label: str, fields: dict[str, str], *, danger_soft: bool = False) -> str:
    hidden = "".join(f'<input type="hidden" name="{safe(key)}" value="{safe(value)}">'
                     for key, value in fields.items())
    if danger_soft:
        cls = "btn btn-danger-soft"
    elif any(k in label for k in ("确认", "批准")):
        cls = "btn btn-ok"
    elif any(k in label for k in ("驳回", "取消")):
        cls = "btn btn-danger"
    else:
        cls = "btn btn-ghost"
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
                 "</head><body>"
                 "<div class='shell'><aside class='sidebar'>"
                 "<a class='brand' href='/'><span class='logo'>📰</span>新闻视频 Agent</a>"
                 "<nav><a href='/' class=''><span class='ico'>▦</span>工作台</a></nav>"
                 "<div class='nav-group'><div class='nav-title'>流程</div>"
                 "<div class='nav-hint'><span class='ico'>1</span>启动调查</div>"
                 "<div class='nav-hint'><span class='ico'>2</span>逐句审核</div>"
                 "<div class='nav-hint'><span class='ico'>3</span>渲染批准</div></div>"
                 "<div class='foot'>新闻采编 · 审核工作台</div></aside>"
                 "<div class='main'>",
                 "<div class='topbar'><div class='title'>"
                 f"<a class='backlink' href='/'>← 返回工作台</a>"
                 f"<h1>审核版本 {safe(revision_id[:8])}</h1>"
                 f"<p>核查截止 {safe(friendly_time(revision['checked_at']))}</p></div>"
                 f"<span class='badge {safe(revision['status'])}'>{safe(revision['status'])}</span></div>"]
        if revision["status"] == "draft":
            lines.append('<div class="card">'
                         '<h2>发布流程</h2><p class="hint">按顺序完成核查、渲染与批准，才能发布成片。</p>'
                         '<div class="actions-row">')
            lines.append(form(f"/revisions/{revision_id}/checked", "确认核查截止时间", {}))
            lines.append(f'<form method="post" action="/revisions/{safe(revision_id)}/render/view" style="display:flex;gap:8px;align-items:center;margin:0">'
                         '<label style="margin:0;font-size:13px">时长 <select name="duration" style="width:auto;display:inline-block">'
                         '<option value="60">60</option><option value="90" selected>90</option>'
                         '<option value="120">120</option><option value="180">180</option>'
                         '</select></label><button class="btn btn-ghost">生成视频草稿</button></form>')
            lines.append(form(f"/revisions/{revision_id}/approve", "批准此版本", {}))
            lines.append('</div></div>')
        video = store.root / revision["episode_id"] / "revisions" / revision_id / "news.mp4"
        if video.is_file():
            lines.append("<div class='card'><h2>成片预览</h2><p class='hint'>核对话音、字幕与画面是否一致。</p>"
                         "<div class='video-frame'>"
                         f"<video controls src='/revisions/{safe(revision_id)}/video'></video></div>"
                         f"<p style='margin-top:12px'><a href='/revisions/{safe(revision_id)}/subtitles'>查看字幕时间轴</a></p></div>")
        for sentence in manifest["sentences"]:
            lines.append("<div class='review-card'>")
            # 头部：句号徽章 + 句子 + 审核状态
            lines.append("<div class='review-head'>"
                         f"<span class='s-num'>{safe(sentence['position'])}</span>"
                         f"<div class='s-text'>{safe(sentence['text'])}"
                         f"<div class='s-meta'>稿句审核：<span class='badge {safe(sentence['review_status'])}'>{safe(sentence['review_status'])}</span>"
                         f" · 审核人：{safe(sentence['reviewed_by'] or '—')}</div></div></div>")
            # 内容区
            lines.append("<div class='review-body'>")
            sentence_fields = {"revision_id": revision_id, "sentence_id": sentence["id"]}
            for claim in sentence["claims"]:
                lines.append("<div class='claim'>"
                             f"<div class='fact'>🔍 {safe(claim['statement'])} <span class='badge {safe(claim['status'])}'>{safe(claim['status'])}</span></div>"
                             "<div class='quote-label'>用于核查的逐字引文</div>")
                for evidence in claim["evidence"]:
                    passage = store.connection.execute("SELECT text FROM passage WHERE source_id=? AND id=?",
                                                       (evidence["source_id"], evidence["passage_id"])).fetchone()
                    snapshot = store.connection.execute(
                        "SELECT snapshot_path FROM source WHERE id=?", (evidence["source_id"],)).fetchone()
                    screenshot = Path(snapshot["snapshot_path"]).with_suffix(".png") if snapshot else None
                    lines.append("<div class='evidence'>")
                    lines.append(f"<blockquote>{safe(evidence['quote'])}</blockquote>")
                    lines.append(f"<details><summary>查看引文所在的完整段落</summary>"
                                 f"<p>{safe(passage['text'] if passage else '')}</p></details>")
                    # 元数据：拆成「来源链接行」+「审核状态行」两层，避免小字拥挤
                    lines.append("<div class='src-line'>"
                                 f"<a href='{safe(evidence['url'])}' rel='noopener noreferrer' target='_blank'>"
                                 f"来源 {safe(evidence['source_id'][:8])}/{safe(evidence['passage_id'])}</a>"
                                 f"<span class='sep'>·</span>立场 {safe(evidence['stance'])}"
                                 f"<span class='sep'>·</span>原始渠道 {safe(evidence['origin'])}</div>")
                    lines.append("<div class='src-line'>"
                                 f"<small>页面审核 <span class='badge {safe(evidence['capture_review'])}'>{safe(evidence['capture_review'])}</span>"
                                 f"<span class='sep'>·</span>出处审核 <span class='badge {safe(evidence['origin_review'])}'>{safe(evidence['origin_review'])}</span>"
                                 f"<span class='sep'>·</span>发布于 {safe(friendly_time(evidence['published_at']))}"
                                 f"<span class='sep'>·</span>采集于 {safe(friendly_time(evidence['captured_at']))}</small></div>")
                    # 操作区：截图查看 + 审核按钮分组，驳回用弱化 outline 样式
                    lines.append("<div class='evidence-actions'>")
                    if screenshot and screenshot.is_file():
                        lines.append(f"<a class='btn btn-ghost btn-sm' href='/sources/{safe(evidence['source_id'])}/screenshot' target='_blank'>查看采集截图</a>")
                    else:
                        lines.append("<span class='muted' style='font-size:12px'>⚠ 采集截图缺失，不能批准来源。</span>")
                    fields = {"revision_id": revision_id, "claim_id": claim["id"],
                              "source_id": evidence["source_id"], "passage_id": evidence["passage_id"]}
                    src_verdict = []
                    if evidence["capture_review"] != "approved":
                        src_verdict.append(form("/review/source", "确认正文与截图", {**fields, "decision": "approve"}))
                    if evidence["capture_review"] != "rejected":
                        src_verdict.append(form("/review/source", "驳回来源", {**fields, "decision": "reject"}, danger_soft=True))
                    if evidence["origin_review"] != "approved":
                        src_verdict.append(form("/review/origin", "确认原始出处", {**fields, "decision": "approve"}))
                    if evidence["origin_review"] != "rejected":
                        src_verdict.append(form("/review/origin", "驳回原始出处", {**fields, "decision": "reject"}, danger_soft=True))
                    if src_verdict:
                        lines.append("<div class='verdict'>" + "".join(src_verdict) + "</div>")
                    lines.append("</div>")
                    lines.append("</div>")
                lines.append("</div>")
            for shot in sentence["shots"]:
                _src_label = shot.get('source_label') or ''
                _src_parts = [p.strip() for p in str(_src_label).split(',') if p.strip()]
                if len(_src_parts) > 2:
                    _src_disp = ', '.join(_src_parts[:2]) + f" 等 {len(_src_parts)} 家"
                else:
                    _src_disp = ', '.join(_src_parts)
                lines.append("<div class='shot'><div class='shot-head'>"
                             f"<strong>🎬 镜头</strong>"
                             f"<span class='chip'>{safe(shot['start_ms'])}–{safe(shot['end_ms'])} ms</span>"
                             f"<span class='chip' title='{safe(_src_label)}'>来源 {safe(_src_disp)}</span>"
                             f"<span class='badge {safe(shot['review_status'])}'>{safe(shot['review_status'])}</span></div>")
                if shot.get("generated_visual"):
                    lines.append(f"<p style='margin:8px 0 4px'><a href='/revisions/{safe(revision_id)}/shots/{safe(shot['id'])}/image' "
                                 "target='_blank'>🖼 单独查看镜头图形</a></p>")
                if shot.get("asset_id"):
                    lines.append(f"<p class='muted' style='margin:4px 0;font-size:12px'>素材许可：{safe(shot['license_text'])} · 署名：{safe(shot['attribution'])}</p>")
                fields = {"revision_id": revision_id, "shot_id": shot["id"]}
                verdict = []
                if shot["review_status"] != "approved":
                    verdict.append(form("/review/shot", "确认镜头画面", {**fields, "decision": "approve"}))
                if shot["review_status"] != "rejected":
                    verdict.append(form("/review/shot", "驳回镜头画面", {**fields, "decision": "reject"}))
                if verdict:
                    lines.append("<div class='verdict'>" + "".join(verdict) + "</div>")
                lines.append("</div>")
            lines.append("</div>")
            # 底部固定审核区：稿句审核按钮 + 编辑
            lines.append("<div class='review-actions'>")
            if sentence["review_status"] == "approved":
                lines.append("<span class='badge approved' style='font-size:13px'>✓ 本句已通过审核</span>")
            if sentence["review_status"] != "approved":
                lines.append(form("/review/sentence", "确认本句与证据一致",
                                  {**sentence_fields, "decision": "approve"}))
            if sentence["review_status"] != "rejected":
                lines.append(form("/review/sentence", "驳回稿句",
                                  {**sentence_fields, "decision": "reject"}))
            lines.append(f'<details style="margin:0;flex:1;min-width:220px"><summary>修改口播稿句</summary>'
                         f'<form method="post" action="/revisions/{safe(revision_id)}/sentences/{safe(sentence["id"])}/edit">'
                         f'<textarea name="text" rows="3" style="display:block;width:100%;margin-top:8px">'
                         f'{safe(sentence["text"])}</textarea>'
                         '<button class="btn btn-ghost btn-sm">保存为新版本并重新审核</button></form></details>')
            lines.append("</div>")
            lines.append("</div>")
        lines.append("</div></div></body></html>")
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

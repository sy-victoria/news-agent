"""Real news photo extraction and auto-assignment for visual narration.

把「从信源 HTML 快照提取真实新闻配图」做成内建能力，供生产流程在渲染前
自动调用：采集到的每条信源 HTML 都保存了原文 <img>，本模块负责从中筛出
真实正文配图（排除 logo/图标/占位/懒加载碎片），下载校验后按句子语义匹配，
注册为 pending 状态的 asset（待人工审批后即可进正式成片）。

设计约束：
- 版权合规：所有图片先注册为 review_status='pending' 的 asset，正式采用
  需人工 review_asset 批准（要求有 origin_url/license/attribution）。
- 兜底：未匹配到图的句子在渲染时回退到数据卡（video.card）。
- 幂等：重复调用不会重复下载/注册同一 URL。
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from PIL import Image

from .episode import EpisodeStore, file_sha256
from .research_tools import require_public_url

# 排除规则：URL 子串（小写）命中即视为非正文图（logo/图标/UI/占位）。
_BLOCK_SUBSTRINGS = [
    "logo", "icon", "tplimg", "template", "schematic", "sharepic",
    "big_logo", "icon_300", "d1.gif", "qr", "banner",
    "_next/static", "static.nbd.com.cn/images/nbd_v5",
    "down.png", "status.png", "item.png", "article-er", "police_03",
    "wcy.png", "cjh.png", "yijian.png", "prom.png", "m_nbd_er", "pc_nbd_er",
    "pp_report", "scalecode", "wechat.", "label_sm", "wuzhangai",
]

# 最小可用尺寸（过小的图是缩略图/占位，不可用于 1080p 画面）。
_MIN_WIDTH = 400
_MIN_HEIGHT = 300
_MIN_BYTES = 5000
_MAX_BYTES = 25 * 1024 * 1024

_USER_AGENT = "news-agent/0.2"


def _is_real_image(src: str) -> bool:
    """判断一个 URL 是否指向真实正文配图（非 logo/图标/占位/示意图）。"""
    s = src.lower()
    if s.startswith("data:"):
        return False
    if not re.search(r"\.(jpg|jpeg|png|webp)(\?|$)", s):
        return False
    if any(block in s for block in _BLOCK_SUBSTRINGS):
        return False
    return True


def _snapshot_base(html_path: Path) -> str:
    """从同名的 .json 元数据里取文章 URL，作为相对图片路径的 base。"""
    json_path = html_path.with_suffix(".json")
    if json_path.exists():
        try:
            import json
            return json.loads(json_path.read_text(encoding="utf-8")).get("url", "")
        except Exception:
            pass
    return ""


def _resolve(src: str, base: str) -> str:
    if src.startswith("//"):
        return "https:" + src
    if src.startswith("http"):
        return src
    return urljoin(base, src)


def extract_candidate_images(html_path: Path) -> list[str]:
    """从单个信源 HTML 快照提取候选正文图 URL（去重、已解析为绝对地址）。"""
    if not html_path.is_file():
        return []
    html = html_path.read_text(encoding="utf-8", errors="ignore")
    base = _snapshot_base(html_path)
    # og:image 优先（两种属性顺序都兼容）
    og = re.findall(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html)
    og += re.findall(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', html)
    # 正文 <img>：src 或懒加载 data-src
    imgs = re.findall(r'<img[^>]+(?:src|data-src)=["\']([^"\']+)["\']', html)
    seen: set[str] = set()
    result: list[str] = []
    for src in og + imgs:
        full = _resolve(src, base)
        if not full.startswith("http") or full in seen:
            continue
        seen.add(full)
        if _is_real_image(full):
            result.append(full)
    return result


def download_image(url: str, out_dir: Path) -> Path | None:
    """下载一张候选图并校验；成功返回本地路径，否则返回 None。

    幂等：文件名由 URL 稳定哈希 + 原始文件名组成，已存在且有效则直接复用，
    避免重复下载同一 URL。
    """
    import hashlib as _hashlib
    try:
        require_public_url(url)
    except (OSError, ValueError):
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^a-zA-Z0-9._-]", "_", urlparse(url).path.split("/")[-1] or "img")
    if len(stem) > 48:
        stem = stem[:48]
    digest = _hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
    # 保留扩展名，嵌入哈希保证 URL 唯一
    suffix = Path(stem).suffix or ".jpg"
    out_path = out_dir / f"{Path(stem).stem}_{digest}{suffix}"
    # 幂等：已存在且尺寸合格则直接复用
    if out_path.exists():
        try:
            with Image.open(out_path) as im:
                w, h = im.size
            if w >= _MIN_WIDTH and h >= _MIN_HEIGHT and out_path.stat().st_size >= _MIN_BYTES:
                return out_path
        except Exception:
            out_path.unlink(missing_ok=True)
    try:
        current = url
        for _ in range(6):
            response = requests.get(current, headers={"User-Agent": _USER_AGENT},
                                    timeout=30, allow_redirects=False, stream=True)
            with response:
                if response.is_redirect:
                    location = response.headers.get("Location")
                    if not location:
                        return None
                    current = urljoin(current, location)
                    require_public_url(current)
                    continue
                response.raise_for_status()
                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                if content_type and not content_type.startswith("image/"):
                    return None
                chunks = []
                size = 0
                for chunk in response.iter_content(chunk_size=65536):
                    size += len(chunk)
                    if size > _MAX_BYTES:
                        return None
                    chunks.append(chunk)
                data = b"".join(chunks)
                break
        else:
            return None
    except (OSError, ValueError, requests.RequestException):
        return None
    if len(data) < _MIN_BYTES:
        return None
    out_path.write_bytes(data)
    # 尺寸校验
    try:
        with Image.open(out_path) as im:
            w, h = im.size
    except Exception:
        out_path.unlink(missing_ok=True)
        return None
    if w < _MIN_WIDTH or h < _MIN_HEIGHT:
        out_path.unlink(missing_ok=True)
        return None
    return out_path


def gather_images(store: EpisodeStore, episode_id: str, out_dir: Path) -> list[dict]:
    """遍历 episode 的所有 source 快照，下载全部候选正文图。

    返回 [{"path": Path, "url": str, "source_id": str, "publisher": str}, ...]。
    已下载过的 URL 会复用本地文件（幂等）。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = store.connection.execute(
        "SELECT id, url, snapshot_path, publisher FROM source WHERE episode_id=?",
        (episode_id,)).fetchall()
    seen_url: set[str] = set()
    results: list[dict] = []
    # 收集本地已下载的图片，按 URL 记忆无法直接得知，改为每次重新提取候选但复用文件
    for row in rows:
        html_path = Path(row["snapshot_path"])
        candidates = extract_candidate_images(html_path)
        for url in candidates:
            if url in seen_url:
                continue
            seen_url.add(url)
            path = download_image(url, out_dir)
            if path is not None:
                results.append({
                    "path": path, "url": url,
                    "source_id": row["id"], "publisher": row["publisher"] or "",
                })
    return results


def _sentence_keywords(text: str) -> list[str]:
    """从句子文本提取用于图片匹配的关键词（实体/主题词）。"""
    keywords: list[str] = []
    # 专有名词/事件词：书名号内的内容、引号内的内容
    keywords += re.findall(r"[《「『]([^》」』]{2,20})[》」』]", text)
    # 数字比分、百分比等结构化信息不作为图匹配词，跳过
    # 常见事件/里程碑词
    for kw in ("夺冠", "金牌", "冠军", "大满贯", "首个", "首次", "首金",
               "获奖", "颁奖", "决赛", "晋级", "夺冠", "战胜", "击败",
               "逆转", "握手", "握手言和", "破纪录", "世界纪录", "发布会",
               "现场", "比赛", "开幕", "闭幕", "领奖", "夺金", "卫冕"):
        if kw in text:
            keywords.append(kw)
    # 去重、保序
    seen: set[str] = set()
    out: list[str] = []
    for kw in keywords:
        if kw not in seen:
            seen.add(kw)
            out.append(kw)
    return out


def match_images_to_sentences(manifest: dict, images: list[dict],
                              require_source_link: bool = False) -> dict[int, dict]:
    """按句子语义匹配候选图，返回 {句子位置: 图片dict}。

    匹配策略（从强到弱）：
    1. 书名号/引号实体词 + 里程碑词与图片 URL 文件名/来源 publisher 的文本重叠
    2. 里程碑词（夺冠/金牌/颁奖等）优先分配给「结果/里程碑」类句子
    3. 兜底：轮询分配剩余图给无图句子（保证每条都有真实画面）

    图片 dict 形如 {"path", "url", "source_id", "publisher"}。正式自动成片要求
    图片来自该句支持性证据的来源；没有证据关联时不分配图片。
    """
    matches: dict[int, dict] = {}
    sentences = manifest["sentences"]
    if not images:
        return matches

    pool = list(images)
    used: set[int] = set()

    def eligible(sentence: dict, img: dict) -> bool:
        if not require_source_link:
            return True
        return any(evidence["stance"] == "supports" and evidence["source_id"] == img.get("source_id")
                   for claim in sentence["claims"] for evidence in claim["evidence"])

    def take(idx: int, img: dict) -> None:
        matches[idx] = img
        used.add(id(img))

    # 第一轮：文本重叠匹配
    for idx, sentence in enumerate(sentences, 1):
        kws = _sentence_keywords(sentence["text"])
        if not kws:
            continue
        for img in pool:
            if id(img) in used or not eligible(sentence, img):
                continue
            blob = (img["url"] + " " + img["publisher"]).lower()
            if any(kw.lower() in blob for kw in kws):
                take(idx, img)
                break

    # 第二轮：里程碑句优先分配剩余图
    for idx, sentence in enumerate(sentences, 1):
        if idx in matches:
            continue
        if any(kw in sentence["text"] for kw in ("夺冠", "金牌", "冠军", "颁奖", "领奖", "大满贯")):
            for img in pool:
                if id(img) not in used and eligible(sentence, img):
                    take(idx, img)
                    break

    # 第三轮：兜底轮询分配，保证每条句子尽量都有真实画面
    for idx, sentence in enumerate(sentences, 1):
        if idx in matches:
            continue
        for img in pool:
            if id(img) not in used and eligible(sentence, img):
                take(idx, img)
                break

    return matches


def register_assets(store: EpisodeStore, episode_id: str,
                    matches: dict[int, dict]) -> dict[int, str]:
    """Register source photos as pending leads without asserting usage rights."""
    asset_map: dict[int, str] = {}
    for position, img in matches.items():
        existing = store.connection.execute(
            "SELECT id FROM asset WHERE episode_id=? AND origin_url=? ORDER BY rowid LIMIT 1",
            (episode_id, img["url"])).fetchone()
        asset_id = existing["id"] if existing else store.add_asset(
            episode_id, Path(img["path"]), origin_url=img["url"],
            license_text=None, attribution=img["publisher"] or None)
        asset_map[position] = asset_id
    return asset_map


def auto_assign_imagery(store: EpisodeStore, episode_id: str, revision_id: str,
                        out_dir: Path) -> tuple[dict[int, str], list[dict]]:
    """一站式：提取→下载→匹配→注册，返回 (asset_map, images)。

    asset_map 内的候选素材仍需另行核实许可，不能直接用于正式渲染。
    images 是下载的候选图清单，便于日志/排查。
    """
    manifest = store.manifest(revision_id)
    images = gather_images(store, episode_id, out_dir)
    matches = match_images_to_sentences(manifest, images)
    asset_map = register_assets(store, episode_id, matches)
    return asset_map, images

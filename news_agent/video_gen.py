"""MiniMax 图生视频 / 文生图接入模块（可选增强）。

用法：
1. 在环境变量或 config 中设置 MINIMAX_API_KEY
2. 用 generate_keyframes() 给关键句生成写实画面，替代/补充新闻源照片
3. 用 image_to_video() 让关键帧动起来（真动画，而非 Ken Burns 镜头运动）

注意：
- 需要 MiniMax 平台 API key（platform.minimax.io 注册，付费）
- 图生视频约 ¥0.5/秒（H3 768p），文生图约 ¥0.025/张
- 本模块为可选增强，未配置 key 时所有函数返回 None，不影响主流程
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import requests

MINIMAX_API_KEY = os.environ.get("MINIMAX_API_KEY", "")
# 国际版 endpoint
BASE_URL = "https://api.minimax.chat/v1"
# 国内版可用 https://api.minimaxi.com/v1（二选一，按你的账号区域填）


def _headers() -> dict:
    return {"Authorization": f"Bearer {MINIMAX_API_KEY}", "Content-Type": "application/json"}


def _configured() -> bool:
    return bool(MINIMAX_API_KEY)


def generate_image(prompt: str, out_path: Path, model: str = "image-01") -> Path | None:
    """文生图：生成一张写实画面。未配置 key 时返回 None。"""
    if not _configured():
        return None
    url = f"{BASE_URL}/image_generation"
    payload = {"model": model, "prompt": prompt, "n": 1, "response_format": "url"}
    try:
        resp = requests.post(url, headers=_headers(), json=payload, timeout=120)
        resp.raise_for_status()
        data = resp.json()
        image_url = data["data"][0]["url"]
        img = requests.get(image_url, timeout=60).content
        out_path.write_bytes(img)
        return out_path
    except Exception as exc:
        print(f"[MiniMax] 文生图失败: {exc}")
        return None


def image_to_video(image_path: Path, prompt: str, out_path: Path,
                   model: str = "MiniMax-H3", duration: int = 6) -> Path | None:
    """图生视频：让关键帧动起来。未配置 key 时返回 None。

    走 MiniMax 异步任务接口：创建任务 -> 轮询状态 -> 下载结果。
    """
    if not _configured():
        return None
    url = f"{BASE_URL}/video_generation"
    payload = {
        "model": model,
        "prompt": prompt,
        "subject_reference": [{"type": "image", "url": str(image_path)}],
        "duration": duration,
    }
    try:
        resp = requests.post(url, headers=_headers(), json=payload, timeout=120)
        resp.raise_for_status()
        task_id = resp.json().get("task_id")
        if not task_id:
            print("[MiniMax] 未返回 task_id")
            return None
        # 轮询
        result_url = None
        for _ in range(60):  # 最多等 5 分钟
            time.sleep(5)
            status = requests.get(f"{BASE_URL}/query/video_generation?task_id={task_id}",
                                  headers=_headers(), timeout=30).json()
            if status.get("status") == "Success":
                result_url = status.get("file_id") or status.get("video_url")
                break
            if status.get("status") == "Fail":
                print("[MiniMax] 任务失败:", status)
                return None
        if not result_url:
            print("[MiniMax] 超时未完成")
            return None
        video = requests.get(result_url, timeout=120).content
        out_path.write_bytes(video)
        return out_path
    except Exception as exc:
        print(f"[MiniMax] 图生视频失败: {exc}")
        return None

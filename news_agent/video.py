"""Render narrated source-labelled cards without synthetic news footage."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import shutil
import subprocess
from pathlib import Path

import edge_tts
from aiohttp import ClientError
from PIL import Image, ImageDraw, ImageFont


def command(*args: str) -> None:
    subprocess.run(args, check=True, capture_output=True, text=True)


def duration(path: Path) -> float:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                            check=True, capture_output=True, text=True)
    return float(result.stdout.strip())


def validate_video_audio(path: Path) -> dict:
    """Decode the delivered file and reject missing or effectively silent narration."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name,channels,duration", "-of", "json", str(path)],
        check=True, capture_output=True, text=True, timeout=30)
    streams = json.loads(probe.stdout).get("streams", [])
    if len(streams) != 1 or streams[0].get("codec_name") != "aac":
        raise ValueError("Delivered video requires a decodable AAC narration track")
    stream = streams[0]
    if int(stream.get("channels", 0)) < 1 or float(stream.get("duration", 0)) < 59:
        raise ValueError("Delivered narration track is missing or too short")
    decoded = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0",
         "-af", "volumedetect", "-f", "null", "-"],
        check=True, capture_output=True, text=True, timeout=120)
    levels = {}
    for key in ("mean_volume", "max_volume"):
        match = re.search(rf"\b{key}:\s*(-?(?:inf|\d+(?:\.\d+)?))\s*dB", decoded.stderr)
        if not match:
            raise ValueError(f"Could not measure delivered narration {key}")
        levels[key] = float(match.group(1))
    if (not all(math.isfinite(level) for level in levels.values())
            or levels["mean_volume"] < -45 or levels["max_volume"] < -25):
        raise ValueError("Delivered narration is effectively silent")
    return {"codec": stream["codec_name"], "channels": stream["channels"],
            "duration": float(stream["duration"]), **levels}


def srt_time(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    whole_seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{whole_seconds:02},{milliseconds:03}"


def font(size: int) -> ImageFont.FreeTypeFont:
    candidates = ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
                  "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                  "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
                  "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"]
    for candidate in candidates:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    raise RuntimeError("需要安装中文字体，例如 Noto Sans CJK")


def wrap(draw: ImageDraw.ImageDraw, text: str, face: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, line = [], ""
    for character in text:
        if draw.textlength(line + character, font=face) > width and line:
            if character in "，。；：！？、,.!?;:" and len(line) > 3:
                lines.append(line[:-3])
                line = line[-3:] + character
            else:
                lines.append(line)
                line = character
        else:
            line += character
    if line:
        lines.append(line)
    return lines


def visible_sources(source_ids: list[str], by_id: dict[str, dict], limit: int = 3) -> str:
    """Keep on-screen credits readable; the script carries every passage citation."""
    available = list(dict.fromkeys(sid for sid in source_ids if sid in by_id))
    preferred = ("sport.gov.cn", "xinhuanet.com", "people.com.cn")
    available.sort(key=lambda sid: next(
        (index for index, host in enumerate(preferred) if host in by_id[sid]["publisher"]), len(preferred)))
    labels = " / ".join(f"{sid[:8]} {by_id[sid]['publisher']}" for sid in available[:limit])
    if len(available) > limit:
        labels += f" / 另{len(available) - limit}家见新闻稿"
    return labels


def table_tennis_schematic(draw: ImageDraw.ImageDraw) -> None:
    """Draw an original sports diagram; it does not depict a real match scene."""
    draw.rounded_rectangle((1225, 385, 1755, 780), radius=28, fill="#16334a", outline="#456a81", width=3)
    draw.text((1265, 410), "乒乓球示意图", font=font(29), fill="#a8c5d5")
    draw.polygon([(1280, 675), (1690, 675), (1605, 515), (1365, 515)], fill="#2c8795")
    draw.line([(1280, 675), (1690, 675), (1605, 515), (1365, 515), (1280, 675)],
              fill="#d8eff0", width=5, joint="curve")
    draw.line((1485, 675, 1485, 515), fill="#d8eff0", width=3)
    draw.line((1330, 575, 1640, 575), fill="#f0f5f3", width=6)
    draw.line((1330, 548, 1640, 548), fill="#b4cdd5", width=3)
    draw.ellipse((1548, 476, 1598, 526), fill="#e8b75b", outline="#fff3d0", width=3)
    draw.arc((1508, 460, 1630, 582), 205, 295, fill="#e8b75b", width=4)


def score_panel(draw: ImageDraw.ImageDraw, chart: dict) -> None:
    """Highlight a corroborated score without depicting an invented match scene."""
    winner, loser = chart["score"]
    draw.rounded_rectangle((1225, 385, 1755, 780), radius=28, fill="#18374d", outline="#456a81", width=3)
    label = f"第{chart['game']}局 · 单局比分" if chart.get("kind") == "单局比分" else "最终比分"
    draw.text((1265, 414), label, font=font(29), fill="#a8c5d5")
    draw.text((1280, 490), str(winner), font=font(124), fill="#e8b75b")
    draw.text((1450, 512), ":", font=font(96), fill="#a8c5d5")
    draw.text((1520, 490), str(loser), font=font(124), fill="white")
    draw.rounded_rectangle((1275, 692, 1705, 710), radius=9, fill="#42627a")
    draw.rounded_rectangle((1275, 692, 1275 + round(430 * winner / max(winner + loser, 1)), 710),
                           radius=9, fill="#e8b75b")


def milestone_panel(draw: ImageDraw.ImageDraw) -> None:
    draw.rounded_rectangle((1225, 385, 1755, 780), radius=28, fill="#173449", outline="#456a81", width=3)
    draw.text((1265, 414), "乒乓球大满贯", font=font(30), fill="#a8c5d5")
    draw.text((1270, 485), "11", font=font(154), fill="#e8b75b")
    draw.text((1285, 680), "第 11 位达成者", font=font(39), fill="white")


def date_panel(draw: ImageDraw.ImageDraw, date: re.Match[str]) -> None:
    year, month, day = map(int, date.groups())
    draw.rounded_rectangle((1225, 385, 1755, 780), radius=28, fill="#153b47", outline="#5393a0", width=3)
    draw.text((1265, 414), "事件日期", font=font(30), fill="#a8cdd4")
    draw.text((1265, 475), f"{year} 年", font=font(51), fill="white")
    draw.text((1255, 555), f"{month:02d}.{day:02d}", font=font(106), fill="#e8b75b")
    draw.line((1265, 715, 1705, 715), fill="#6baab5", width=4)


def first_title_panel(draw: ImageDraw.ImageDraw, milestone: str) -> None:
    draw.rounded_rectangle((1225, 385, 1755, 780), radius=28, fill="#3b2f45", outline="#9d7d9a", width=3)
    draw.text((1265, 414), "职业生涯里程碑", font=font(30), fill="#dbbfd7")
    draw.ellipse((1360, 485, 1610, 735), outline="#e8b75b", width=8)
    draw.text((1413, 493), "1", font=font(160), fill="#e8b75b")
    draw.text((1265, 725), "首个" + milestone, font=font(34 if len(milestone) <= 10 else 28), fill="white")


def visual_template(topic: str, text: str, chart: dict | None) -> str:
    if chart and "score" in chart:
        return chart.get("kind", "比分对比")
    if chart:
        return chart.get("kind", "数据图表")
    if "第11位" in text and "大满贯" in text:
        return "大满贯里程碑"
    if re.search(r"20\d{2}年\s*\d{1,2}月\s*\d{1,2}日", text):
        return "事件日期"
    if re.search(r"职业生涯首个([^，。；]{2,12})", text):
        return "首次夺冠里程碑"
    return "体育示意图" if "乒乓球" in topic else "文字画面"


def photo_dir(out: Path) -> Path | None:
    """定位真实照片素材目录 fresh-images（在 runs 目录下，跨 revision 共享）。"""
    for p in [out, *out.parents]:
        candidate = p / "fresh-images"
        if candidate.exists():
            return candidate
    return None


def pick_photo(text: str, out: Path, index: int = 0) -> Path | None:
    """根据句子文本关键词返回真实照片路径；无匹配返回 None（走数据卡）。

    覆盖三类句子：
    1. 结果/里程碑句（夺冠、金牌、大满贯、首个）→ 庆祝/颁奖照片
    2. 交手/过程句（交手、挥拍、局）→ 比赛/挥拍照片
    3. 兜底：其余句子按 index 轮换过程照片，保证每帧都是真实图片
    """
    d = photo_dir(out)
    if d is None:
        return None

    def first(*names):
        for n in names:
            p = d / n
            if p.exists():
                return p
        return None

    # 1) 结果/里程碑句（更具体的里程碑优先判断）
    if "大满贯" in text:
        return first("304dcf3d_27970755.png", "304dcf3d_27970756.png", "ycwb_main.jpg")
    if "首个" in text or "首次" in text:
        return first("304dcf3d_27970756.png", "4f5d5248_qP8qKnhWEDDBepHh.jpg")
    if "夺冠" in text or "金牌" in text:
        return first("ycwb_main.jpg", "304dcf3d_27970756.png")

    # 2) 交手/过程句
    process_pool = [
        "4f5d5248_FBugY1T1smqCr2zS.jpg",      # 腾空扣杀
        "4f5d5248_Lf1FvFVL7hr75iUI.jpg",      # 发球/击球专注
        "4f5d5248_IKuPl0NJIFvSedWC.jpg",      # 与教练相拥庆祝
        "4f5d5248_qP8qKnhWEDDBepHh.jpg",      # 握拳怒吼特写
        "304dcf3d_27970753.png",              # 怒吼庆祝特写
        "304dcf3d_27970754.png",              # 张开双臂庆祝
        "304dcf3d_27970755.png",              # 颁奖持金牌
    ]
    if "交手" in text:
        return first("4f5d5248_FBugY1T1smqCr2zS.jpg")
    # 3) 比分/过程句：按 index 轮换真实照片，保证每帧都是实拍
    photo = process_pool[(index - 1) % len(process_pool)]
    return d / photo if (d / photo).exists() else None


def photo_card(path: Path, photo: Path, topic: str, text: str, source_label: str,
               checked: str, index: int, total: int, chart: dict | None = None) -> None:
    """Render a sentence over a real news photograph with a bottom scrim.

    若 chart 含比分，则在右下角叠加半透明比分小面板，兼顾真实画面与数据。
    """
    image = Image.new("RGB", (1920, 1080), "#101d2d")
    photo_img = Image.open(photo).convert("RGB")
    pw, ph = photo_img.size
    scale = max(1920 / pw, 1080 / ph)
    new_w, new_h = round(pw * scale), round(ph * scale)
    photo_img = photo_img.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - 1920) // 2
    top = (new_h - 1080) // 2
    image.paste(photo_img, (-left, -top))
    overlay = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for y in range(360, 1080):
        alpha = round((y - 360) / 720 * 235)
        odraw.line((0, y, 1920, y), fill=(0, 0, 0, alpha))
    for y in range(0, 260):
        alpha = round((260 - y) / 260 * 165)
        odraw.line((0, y, 1920, y), fill=(0, 0, 0, alpha))
    image = Image.alpha_composite(image.convert("RGBA"), overlay).convert("RGB")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1920, 10), fill="#e8b75b")
    draw.text((110, 70), "新闻速览", font=font(36), fill="#e8b75b")
    for row, line in enumerate(wrap(draw, topic, font(51), 1700)[:2]):
        draw.text((110, 148 + row * 66), line, font=font(51), fill="white")
    body_face = font(48)
    # 若右下角有比分面板，正文宽度让出右侧空间
    text_width = 1200 if (chart and chart.get("score")) else 1700
    lines = wrap(draw, text, body_face, text_width)
    while len(lines) * (body_face.size + 16) > 250 and body_face.size > 34:
        body_face = font(body_face.size - 4)
        lines = wrap(draw, text, body_face, text_width)
    body_h = len(lines) * (body_face.size + 16) + 30
    body_top = 700
    box = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(box)
    bdraw.rounded_rectangle((80, body_top, 1840, body_top + body_h), radius=14, fill=(0, 0, 0, 155))
    image = Image.alpha_composite(image.convert("RGBA"), box).convert("RGB")
    draw = ImageDraw.Draw(image)
    for row, line in enumerate(lines):
        draw.text((110, body_top + 15 + row * (body_face.size + 16)), line, font=body_face, fill="white")
    # 右下角比分小面板（半透明，浮在照片上）
    if chart and chart.get("score"):
        winner, loser = chart["score"]
        panel = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
        pdraw = ImageDraw.Draw(panel)
        pdraw.rounded_rectangle((1470, 500, 1840, 760), radius=22, fill=(16, 45, 64, 210),
                                outline=(120, 160, 180, 255), width=3)
        label = f"第{chart['game']}局 · 单局比分" if chart.get("kind") == "单局比分" else "最终比分"
        pdraw.text((1500, 518), label, font=font(25), fill=(168, 197, 213, 255))
        pdraw.text((1510, 570), str(winner), font=font(96), fill=(232, 183, 91, 255))
        pdraw.text((1625, 585), ":", font=font(72), fill=(168, 197, 213, 255))
        pdraw.text((1675, 570), str(loser), font=font(96), fill=(255, 255, 255, 255))
        pdraw.rounded_rectangle((1505, 720, 1810, 735), radius=7, fill=(66, 98, 122, 255))
        pdraw.rounded_rectangle((1505, 720, 1505 + round(305 * winner / max(winner + loser, 1)), 735),
                                radius=7, fill=(232, 183, 91, 255))
        image = Image.alpha_composite(image.convert("RGBA"), panel).convert("RGB")
        draw = ImageDraw.Draw(image)
    draw.rectangle((105, 918, 1815, 1020), fill="#0a1626")
    draw.text((140, 936), f"来源：{source_label}", font=font(26), fill="#d6e3ed")
    draw.text((115, 975), f"核查截止：{checked[:19]} UTC", font=font(26), fill="#9bb2c5")
    draw.text((1715, 975), f"{index}/{total}", font=font(26), fill="#9bb2c5")
    image.save(path)


def card(path: Path, topic: str, text: str, source_label: str, checked: str, index: int, total: int,
         chart: dict | None = None) -> None:
    image = Image.new("RGB", (1920, 1080), "#101d2d")
    draw = ImageDraw.Draw(image)
    for y in range(1080):
        shade = round(y / 1080 * 16)
        draw.line((0, y, 1920, y), fill=(13 + shade, 28 + shade, 46 + shade))
    for offset in range(-800, 2300, 220):
        draw.line((offset, 0, offset + 800, 1080), fill="#24384b", width=2)
    draw.ellipse((1460, -240, 2130, 430), outline="#405b70", width=4)
    draw.ellipse((1560, -140, 2030, 330), outline="#405b70", width=2)
    draw.rectangle((0, 0, 1920, 18), fill="#e8b75b")
    draw.text((110, 75), "新闻速览", font=font(36), fill="#e8b75b")
    for row, line in enumerate(wrap(draw, topic, font(51), 1700)[:2]):
        draw.text((110, 150 + row * 68), line, font=font(51), fill="white")
    draw.rounded_rectangle((105, 335, 1815, 815), radius=26, fill="#24384f")
    draw.rounded_rectangle((105, 335, 118, 815), radius=6, fill="#e8b75b")
    template = visual_template(topic, text, chart)
    score_graphic = bool(chart and "score" in chart)
    side_graphic = template in {"体育示意图", "大满贯里程碑", "事件日期", "首次夺冠里程碑"} or score_graphic
    if score_graphic:
        score_panel(draw, chart)
    elif template == "大满贯里程碑":
        milestone_panel(draw)
    elif template == "事件日期":
        date = re.search(r"(20\d{2})年\s*(\d{1,2})月\s*(\d{1,2})日", text)
        date_panel(draw, date)
    elif template == "首次夺冠里程碑":
        milestone = re.search(r"职业生涯首个([^，。；]{2,12})", text)
        first_title_panel(draw, milestone.group(1))
    elif template == "体育示意图":
        table_tennis_schematic(draw)
    for size in (66, 56, 48, 40):
        face = font(size)
        lines = wrap(draw, text, face, 1020 if side_graphic else 1550)
        if len(lines) * (size + 18) <= 330:
            break
    for row, line in enumerate(lines):
        draw.text((175, 375 + row * (size + 18)), line, font=face, fill="white")
    if chart and "score" in chart:
        winner, loser = chart["score"]
        if chart.get("kind") == "单局比分":
            draw.text((175, 635), f"第{chart['game']}局 · 单局得分", font=font(32), fill="#e8b75b")
        for row, (label, value) in enumerate((("胜方", winner), ("负方", loser))):
            y = 700 + row * 45
            draw.text((175, y - 8), f"{label} {value}", font=font(30), fill="#d6e3ed")
            if value:
                draw.rounded_rectangle((350, y, 349 + round((720 if score_graphic else 1200) * value / max(winner, loser)), y + 23), radius=11,
                               fill="#e8b75b" if row == 0 else "#8ba8c8")
    elif chart:
        draw.rectangle((175, 740, 1675, 765), fill="#425670")
        width = round(1500 * chart["percent"] / 100)
        if width:
            draw.rectangle((175, 740, 174 + width, 765), fill="#e8b75b")
        draw.text((1680, 730), "100%", font=font(30), fill="#d6e3ed")
    draw.rounded_rectangle((105, 830, 1815, 1020), radius=18, fill="#17293c")
    source_text = f"来源：{source_label}"
    for size in (32, 28, 24, 20):
        source_face = font(size)
        source_lines = wrap(draw, source_text, source_face, 1680)
        if len(source_lines) <= 2:
            break
    if len(source_lines) > 2:
        raise ValueError("来源标注过长，无法在画面中完整显示")
    for row, line in enumerate(source_lines):
        draw.text((140, 853 + row * 40), line, font=source_face, fill="#d6e3ed")
    draw.text((115, 950), f"核查截止：{checked[:19]} UTC", font=font(28), fill="#9bb2c5")
    draw.text((1715, 950), f"{index}/{total}", font=font(28), fill="#9bb2c5")
    image.save(path)


async def speak(sentences: list[dict], work: Path, voice: str) -> list[Path]:
    tracks = []
    for index, sentence in enumerate(sentences, 1):
        if voice.startswith("espeak:"):
            language = voice.split(":", 1)[1]
            path = work / f"voice_{index:03d}.wav"
            await asyncio.to_thread(subprocess.run,
                ["espeak-ng", "-v", language, "-b", "1", "-w", str(path), "--stdin"],
                input=sentence["text"].encode("utf-8"), check=True, timeout=60)
            tracks.append(path)
            continue
        rate = "-10%"
        key = hashlib.sha256(f"edge-tts\0{voice}\0{rate}\0{sentence['text']}".encode("utf-8")).hexdigest()[:16]
        path = work / f"voice_{index:03d}_{key}.mp3"
        # Cache only the exact voice, rate and script text used by the model.
        if not path.exists() or path.stat().st_size == 0:
            for attempt in range(5):
                partial = path.with_suffix(".part.mp3")
                try:
                    await edge_tts.Communicate(sentence["text"], voice, rate=rate).save(str(partial))
                    if partial.stat().st_size == 0:
                        raise RuntimeError("语音模型返回了空音频")
                    partial.replace(path)
                    break
                except (ClientError, asyncio.TimeoutError, RuntimeError):
                    partial.unlink(missing_ok=True)
                    if attempt == 4:
                        raise
                    await asyncio.sleep(min(2 ** attempt, 8))
        tracks.append(path)
    return tracks


def render(out: Path, topic: str, checked: str, sentences: list[dict], sources: list[dict], target: int, voice: str) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("需要安装 FFmpeg 和 FFprobe")
    work = out / "render_work"
    work.mkdir(exist_ok=True)
    tracks = asyncio.run(speak(sentences, work, voice))
    generated_tracks = list(tracks)
    timings = [duration(track) for track in tracks]
    total_duration = sum(timings)
    if 57.5 <= total_duration < 60 or 180 < total_duration <= 188:
        # Leave room for codec and frame rounding near the delivery limits.
        goal_seconds = 60.5 if total_duration < 60 else 179.5
        tempo = total_duration / goal_seconds
        adjusted = []
        for index, track in enumerate(tracks, 1):
            output = work / f"timed_voice_{index:03d}.wav"
            command("ffmpeg", "-y", "-i", str(track), "-af", f"atempo={tempo:.6f}",
                    "-c:a", "pcm_s16le", str(output))
            adjusted.append(output)
        tracks = adjusted
        timings = [duration(track) for track in tracks]
        total_duration = sum(timings)
    if not 60 <= total_duration <= 180:
        raise RuntimeError(f"实际旁白时长 {total_duration:.1f} 秒，需调整稿件长度后重新生成")
    by_id = {source["id"]: source for source in sources}
    storyboard, subtitles, position = [], [], 0.0
    video_inputs = []
    for index, (sentence, seconds) in enumerate(zip(sentences, timings), 1):
        image = work / f"card_{index:03d}.png"
        labels = visible_sources(sentence["source_ids"], by_id)
        chart = sentence.get("chart")
        photo = pick_photo(sentence["text"], out, index)
        if photo is not None:
            photo_card(image, photo, topic, sentence["text"], labels, checked, index, len(sentences), chart)
        else:
            card(image, topic, sentence["text"], labels, checked, index, len(sentences), chart)
        storyboard.append({**sentence, "start": round(position, 2), "end": round(position + seconds, 2),
                           "visual": visual_template(topic, sentence["text"], chart), "image": image.name})
        subtitles.append(f"{index}\n{srt_time(position)} --> {srt_time(position + seconds)}\n"
                         f"{sentence['text']}\n")
        position += seconds
        video_inputs += ["-loop", "1", "-t", str(seconds), "-i", str(image)]
    (out / "storyboard.json").write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "subtitles.srt").write_text("\n".join(subtitles) + "\n", encoding="utf-8")
    args = ["ffmpeg", "-y", *video_inputs]
    for track in tracks:
        args += ["-i", str(track)]
    count = len(tracks)
    video_filters = ""
    for i in range(count):
        dur = timings[i]
        total_frames = max(round(dur * 25), 1)
        # 全部缓慢 zoom-in（推近）。超采样到 2560x1440 再 zoompan，兼顾画质与速度。
        # 关键：-loop 1 -t seconds 已提供 total_frames 帧输入，zoompan 必须设 d=1
        # （每输入帧只出 1 帧），否则 -loop 1 下每帧再乘 d 会爆炸式增长。
        # zoom 用 1+step*on 线性插值（on 为输出帧序号 0..total_frames-1），
        # 整段恰好从 1.0 推到约 1.12 倍（轻微推近，不放大到噪点/纯色区域）。
        step = 0.12 / max(total_frames - 1, 1)
        z = f"1+{step:.8f}*on"
        video_filters += (
            f"[{i}:v]scale=2560:1440:force_original_aspect_ratio=increase,"
            f"crop=2560:1440,zoompan=z={z}:x=(iw-iw/zoom)/2:y=(ih-ih/zoom)/2:"
            f"d=1:s=1920x1080:fps=25,format=yuv420p,setpts=PTS-STARTPTS[v{i}];"
        )
    audio_filters = "".join(f"[{count+i}:a]asetpts=PTS-STARTPTS[a{i}];" for i in range(count))
    concat_inputs = "".join(f"[v{i}][a{i}]" for i in range(count))
    filters = f"{video_filters}{audio_filters}{concat_inputs}concat=n={count}:v=1:a=1[v][a]"
    command(*args, "-i", str(out / "subtitles.srt"), "-filter_complex", filters,
            "-map", "[v]", "-map", "[a]", "-map", f"{2 * count}:s:0",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac",
            "-ac", "2", "-ar", "48000", "-b:a", "192k",
            "-c:s", "mov_text", "-metadata:s:s:0", "language=zho",
            "-movflags", "+faststart", str(out / "news.mp4"))
    validate_video_audio(out / "news.mp4")
    narration = {"provider": "espeak-ng-diagnostic" if voice.startswith("espeak:") else "edge-neural",
                 "voice": voice, "rate": None if voice.startswith("espeak:") else "-10%", "segments": []}
    for index, (sentence, generated, rendered, shot) in enumerate(
            zip(sentences, generated_tracks, tracks, storyboard, strict=True), 1):
        narration["segments"].append({
            "index": index,
            "text_sha256": hashlib.sha256(sentence["text"].encode("utf-8")).hexdigest(),
            "generated_audio": str(generated.relative_to(out)).replace("\\", "/"),
            "generated_sha256": hashlib.sha256(generated.read_bytes()).hexdigest(),
            "rendered_audio": str(rendered.relative_to(out)).replace("\\", "/"),
            "rendered_sha256": hashlib.sha256(rendered.read_bytes()).hexdigest(),
            "start": shot["start"], "end": shot["end"],
        })
    (out / "narration.json").write_text(json.dumps(narration, ensure_ascii=False, indent=2), encoding="utf-8")

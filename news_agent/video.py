"""Render narrated source-labelled cards without synthetic news footage."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import edge_tts
from PIL import Image, ImageDraw, ImageFont


def command(*args: str) -> None:
    subprocess.run(args, check=True, capture_output=True, text=True)


def duration(path: Path) -> float:
    result = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
                            check=True, capture_output=True, text=True)
    return float(result.stdout.strip())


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
            lines.append(line)
            line = character
        else:
            line += character
    if line:
        lines.append(line)
    return lines


def card(path: Path, topic: str, text: str, source_label: str, checked: str, index: int, total: int,
         chart: dict | None = None) -> None:
    image = Image.new("RGB", (1920, 1080), "#101d2d")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1920, 16), fill="#e8b75b")
    draw.text((115, 95), "新闻速览", font=font(42), fill="#e8b75b")
    for row, line in enumerate(wrap(draw, topic, font(60), 1670)[:2]):
        draw.text((115, 185 + row * 78), line, font=font(60), fill="white")
    draw.rectangle((110, 430, 1810, 775), fill="#203047")
    for size in (66, 56, 48, 40):
        face = font(size)
        lines = wrap(draw, text, face, 1550)
        if len(lines) * (size + 18) <= 300:
            break
    for row, line in enumerate(lines):
        draw.text((180, 450 + row * (size + 18)), line, font=face, fill="white")
    if chart and "score" in chart:
        winner, loser = chart["score"]
        for row, (label, value) in enumerate((("胜方", winner), ("负方", loser))):
            y = 782 + row * 31
            draw.text((180, y - 5), f"{label} {value}", font=font(24), fill="#d6e3ed")
            if value:
                draw.rectangle((350, y, 349 + round(1250 * value / winner), y + 16),
                               fill="#e8b75b" if row == 0 else "#8ba8c8")
    elif chart:
        draw.rectangle((180, 790, 1680, 815), fill="#425670")
        width = round(1500 * chart["percent"] / 100)
        if width:
            draw.rectangle((180, 790, 179 + width, 815), fill="#e8b75b")
        draw.text((1690, 780), "100%", font=font(30), fill="#d6e3ed")
    source_text = f"来源：{source_label}"
    for size in (32, 28, 24, 20):
        source_face = font(size)
        source_lines = wrap(draw, source_text, source_face, 1680)
        if len(source_lines) <= 2:
            break
    if len(source_lines) > 2:
        raise ValueError("来源标注过长，无法在画面中完整显示")
    for row, line in enumerate(source_lines):
        draw.text((115, 840 + row * 40), line, font=source_face, fill="#d6e3ed")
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
        path = work / f"voice_{index:03d}.mp3"
        await edge_tts.Communicate(sentence["text"], voice).save(str(path))
        tracks.append(path)
    return tracks


def render(out: Path, topic: str, checked: str, sentences: list[dict], sources: list[dict], target: int, voice: str) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("需要安装 FFmpeg 和 FFprobe")
    work = out / "render_work"
    work.mkdir(exist_ok=True)
    tracks = asyncio.run(speak(sentences, work, voice))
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
        labels = " / ".join(f"{sid[:8]} {by_id[sid]['publisher']}" for sid in sentence["source_ids"] if sid in by_id)
        chart = sentence.get("chart")
        card(image, topic, sentence["text"], labels, checked, index, len(sentences), chart)
        storyboard.append({**sentence, "start": round(position, 2), "end": round(position + seconds, 2),
                           "visual": chart.get("kind", "占比图") if chart else "文字画面", "image": image.name})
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
    video_filters = "".join(f"[{i}:v]fps=25,format=yuv420p,setpts=PTS-STARTPTS[v{i}];" for i in range(count))
    audio_filters = "".join(f"[{count+i}:a]asetpts=PTS-STARTPTS[a{i}];" for i in range(count))
    concat_inputs = "".join(f"[v{i}][a{i}]" for i in range(count))
    filters = f"{video_filters}{audio_filters}{concat_inputs}concat=n={count}:v=1:a=1[v][a]"
    command(*args, "-i", str(out / "subtitles.srt"), "-filter_complex", filters,
            "-map", "[v]", "-map", "[a]", "-map", f"{2 * count}:s:0",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac",
            "-c:s", "mov_text", "-metadata:s:s:0", "language=zho",
            "-movflags", "+faststart", str(out / "news.mp4"))

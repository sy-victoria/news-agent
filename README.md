# 新闻视频生成 Agent

输入新闻主题、网页链接或本地 UTF-8 文本，生成附来源的新闻稿、核查报告和 1–3 分钟 MP4。关键事实须有两个独立的原始信息渠道支持，证据不足时仅生成核查报告。视频使用自制文字画面，不生成仿真现场画面。

## 安装

需要 Python 3.11+、FFmpeg（`ffmpeg` 和 `ffprobe` 在 PATH 中），以及支持 OpenAI Chat Completions 的模型服务。

```bash
python -m venv .venv
pip install -r requirements.txt
```

设置 `OPENAI_API_KEY`、`OPENAI_MODEL`。可选设置 `OPENAI_BASE_URL`，默认 `https://api.openai.com/v1`。模型需支持 JSON 输出指令。

```bash
python -m news_agent "某地暴雨最新情况" --duration 90 --style flash --output output/demo
python -m news_agent --url https://example.com/report --url https://example.org/report --output output/demo
python -m news_agent --file report.txt --output output/demo
```

`--style` 可选 `flash`（快讯）或 `analysis`（深度解读），`--duration` 为 60–180 秒。主题检索依次尝试 Bing News RSS 和 Google News RSS，运行环境需能访问新闻网页及模型、语音服务。文件中的网页链接也会抓取。`--voice` 可指定 Edge TTS 中文音色，默认 `zh-CN-XiaoxiaoNeural`。

输出目录包含 `script.md`、`verification.md`、`evidence.json`、`storyboard.json`、`news.mp4`。证据不足时只有核查报告与证据数据，命令以退出码 2 结束。报告中的可信度是证据质量评估，不代表自动系统对新闻真实性作出最终保证。发布前应由编辑复核。

## 核查和画面约束

- 保存来源标题、发布方、URL、发布时间、抓取时间和证据摘录。转载同一原始出处的报道归为同一渠道。
- 模型拆分事实并标注支持与反对的来源。关键事实须有两个独立渠道支持且没有未解决的冲突，才能进入稿件。无法确认的事实只在报告中出现。
- 稿件每句都包含来源编号，画面在旁白对应时段显示来源短标，完整 URL 见新闻稿和报告。
- 视频仅用程序生成的文字卡。若以后增加外部素材，应记录授权和署名，再允许进入渲染流程。最新进展必须重新运行生成，核查截止时间保存在输出中。

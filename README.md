# 新闻视频生成 Agent

## 无 API 的本地验证

目前可以先不配置模型和检索 API。安装依赖后运行 `python -m unittest discover -s tests -v`，使用固定网页样本与模拟模型输出检查证据入库、逐句关联、动态页面采集、人工审核与版本导出。此测试不代表真实新闻调查已经完成；真实主题检索及模型生成仍需配置模型和搜索服务。

采集工具会保存原始 HTML、提取段落和浏览器 PNG 截图。截图缺失或 HTML 哈希变化时，来源不能通过审核。审核服务需要设置 `NEWS_AGENT_RUNS_DIR`、`NEWS_AGENT_REVIEW_USER` 和 `NEWS_AGENT_REVIEW_PASSWORD`，然后运行 `uvicorn news_agent.review:app --host 127.0.0.1 --port 8000`。打开 `/revisions/<revision_id>` 查看段落、原文链接与截图，逐项复核来源和原始出处，再批准已渲染的版本。服务仅应在受信任的内网运行；Firefox 采集仍应置于限制网络访问的容器内。

## Open Deep Research 调查基线

`open_deep_research/` 保留了 LangChain 的 Open Deep Research 源码，基于提交 `1b7d2e80db9faa586165c60e09096dbbfd483a64`，MIT 许可见同目录 `LICENSE`。目前的本地改动是在研究员工具集中加入 `capture_source` 与 `read_passages`，让调查过程能够保存网页快照和引用编号段落。原有命令行视频原型仍独立运行，尚未将调查结果直接送入成片流水线。

配置 `OPENAI_API_KEY` 与 `TAVILY_API_KEY` 后，可运行调查基线：

```bash
python -m playwright install chromium
python -m news_agent.research "某地暴雨最新情况" --output runs/baseline
```

调查结果保存在 `research.json`，网页原文与证据段落保存在本次输出目录的 `evidence/`。调查结束后，系统将保存的网页、候选事实和逐句稿件写入版本化证据库，`research.json` 给出 `episode_id` 和 `revision_id`。研究工具单独运行时可通过 `NEWS_AGENT_EVIDENCE_DIR` 指定证据目录。浏览器采集复核、事实出处复核、成片和最终审核仍需继续完成。

动态正文默认使用 Playwright Chromium。服务器若已安装 Firefox 和 geckodriver，可设置 `NEWS_AGENT_BROWSER=selenium` 使用它们运行采集实验；Firefox 通过包装脚本安装时，用 `NEWS_AGENT_FIREFOX_BINARY` 指定实际二进制文件，用 `NEWS_AGENT_GECKODRIVER` 指定驱动路径。Firefox 路径必须部署在限制网络访问的独立容器中，避免受检网页访问内网资源。`news_agent.episode.EpisodeStore` 保存按期、按版本的事实、引文、稿句、镜头、素材许可与审核记录。`news_agent.production.render_revision` 以同一版本稿句生成视频，`news_agent.delivery.export_revision` 仅导出审核通过的版本。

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

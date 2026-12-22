# 新闻视频生成 Agent

基于 [Open Deep Research](open_deep_research/) 的研究员循环改造新闻视频流程。上游源码固定在提交 `1b7d2e80db9faa586165c60e09096dbbfd483a64`，许可证见 [LICENSE](open_deep_research/LICENSE)。研究员工具新增 `capture_source` 和 `read_passages`，保留网页 HTML、浏览器截图和带编号的正文段落。

## 工作流程

1. `research` 调用 Open Deep Research 调查主题或用户资料，保存网页与候选事实；逐事实要求至少两个不同网页、两个不同原始出处，冲突与未核实事实不进入稿件。
2. 证据库按事件和版本保存来源、证据段落、事实、稿句、镜头和素材授权。模型输出只是候选，网页出处和截图仍需编辑复核。
3. `mark-checked` 记录信息截止时间。`render` 按实测配音时长生成字幕和 MP4，在镜头上标明来源。默认画面为自制文字卡。若稿句陈述单一占比，且两份独立支持证据均包含该占比表述，则绘制占比图，保存数值与证据段落的关联。
4. `review` 提供有密码保护的审核页，查看原文链接、发布时间、采集时间、截图、证据段落和成片，逐句确认或驳回稿件，并复核来源与原始出处，再批准具体版本。批准时默认要求引用来源在过去 24 小时内采集，可用 `NEWS_AGENT_MAX_CAPTURE_AGE_HOURS` 调整。
5. `export` 导出已批准版本，包含 `script.md`、`verification.md`、`manifest.json`、`subtitles.srt`、`news.mp4` 及该版渲染时登记的镜头图片。可从清单中的稿句查到事实、原文段落、镜头、图片与制作来源。导出时核对成片、字幕和图片哈希。来源或素材被驳回后，已批准版本失效。

### Antigravity 画面候选（实验阶段）

已登录 Antigravity CLI 时，可为已标记 `mark-checked` 的草稿稿句生成一张抽象编辑插画：

```powershell
python -m news_agent --runs-dir runs visual-candidate REVISION_ID --position 1 --agy-cli "D:\Users\20425\Downloads\agy-install\agy.exe"
```

可选 `--asset-id ASSET_ID`，但输入图片必须先在证据库登记许可并获审核批准。候选图片及 `request.json`、`result.json` 存于该版本的 `visual_candidates/<candidate_id>/`；记录稿句、事实和来源 ID、提示词、许可、图片哈希及 CLI 返回的会话与用量。CLI 不报告生图模型版本时明确记为未知。候选默认待审，只有编辑批准并在渲染时显式选用才进入镜头；编辑仍需检查画面，正式成片逐帧标注“AI 生成画面 · 示意”并显示证据来源。内置生图工具可能把 JPG 写入自己的 artifact 目录，程序只从该目录导入图片。单图实测约需 1 分钟，因此当前方案按镜头制作关键画面，不逐帧请求生图模型。

编辑查看候选图和同目录中的 `request.json`、`result.json` 后，执行：

```powershell
python -m news_agent --runs-dir runs visual-review REVISION_ID CANDIDATE_ID --decision approve --reviewer editor
'{"1":"CANDIDATE_ID"}' | Set-Content -Encoding utf8 visual-map.json
python -m news_agent --runs-dir runs render REVISION_ID --visual-map visual-map.json
```

需要驳回时将 `--decision` 改为 `reject`。渲染会重新检查稿句、来源、图片哈希和参考图片许可；同一稿句不能同时指定 `--asset-map` 与 `--visual-map`。AI 镜头在整个时段显示“AI 生成画面 · 示意”以及新闻来源。成片批准和导出再次校验候选记录；导出包包含候选原图、提示词及审核记录。若稿件或核查截止时间改变，须重新生成候选图并审阅。

## 安装与验证

需要 Python 3.10+、FFmpeg 和 FFprobe。安装依赖：

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
python -m unittest discover -s tests -v
```

回归测试使用固定网页与模拟模型输出，覆盖动态网页、截图、证据关联、双源核查、审核、版本导出，以及带中文字幕流的 60 秒 MP4 编码。

也可执行 `python -m news_agent search "天气预警" --limit 5`，直接检查公开 RSS 返回的候选链接；这些链接不是已核实证据。

`python -m news_agent collect --url https://example.org/report --output runs/manual-capture` 可在没有模型的情况下保存网页 HTML、正文段落 JSON 和 PNG 截图，供人工检查采集质量。服务器若无法访问外网，应在有网络且限制内网访问的采集环境执行这一步。
同一次 `collect` 可传多个 `--url`；它逐来源写入 `_collection/results.json`，单个来源失败时继续采集其余来源，最后以非零退出码提示存在失败。日志放在子目录，不会被证据重放误当成来源快照。只把状态为 `captured` 且截图、正文均通过人工审阅的来源用于后续核查。

网页采集会在正文提取前移除广告、订阅弹窗、Cookie 横幅和隐藏节点，再优先选择明确标记的正文区域；原始 HTML 和截图仍完整保存供编辑核对。访问挑战页直接拒收，抽取文本和截图都须单独审阅，不能把弹窗文字或反爬提示当作新闻事实。

自动研究期间，`capture_source` 只接受用户明确提供、公开 RSS 搜索或 Tavily 搜索实际返回的精确 URL；模型临时拼出的其他地址（包括附加查询参数）会被拒绝。每次任务使用独立的来源许可集合，并继续执行公网地址检查。此限制针对自动网页抓取工具；检索查询、可选 MCP 工具和模型提供商原生检索仍需分别做权限与提示注入测试，不能据此宣称已消除所有提示注入风险。

```bash
NEWS_AGENT_BROWSER=selenium NEWS_AGENT_FIREFOX_BINARY=/path/to/firefox NEWS_AGENT_GECKODRIVER=/path/to/geckodriver python -m unittest discover -s tests -v
```

Firefox 采集应运行在限制内网访问的独立容器。Playwright 路径会检查并拦截非公网子请求。审核服务只应在受信任的内网运行。

## 正式运行

真实调查需要配置模型服务。Open Deep Research 默认使用 OpenAI 模型；也可通过 `NEWS_AGENT_RESEARCH_MODEL` 指定兼容的研究模型。事实抽取与逐句检查使用兼容 OpenAI Chat Completions 的服务，需要 `OPENAI_API_KEY` 和 `OPENAI_MODEL`，可选 `OPENAI_BASE_URL`。新闻稿提纲、初稿、润色和导语合并使用**单独的 GPT 写稿配置**。在运行 Agent 的服务器上执行 `python -m news_agent.writer_config install --model GPT_MODEL_ID --base-url HTTPS_API_BASE`，程序会隐蔽提示输入密钥，并写入仓库外 `~/.config/news-agent/writer.json`；`python -m news_agent.writer_config status` 仅显示配置状态、模型和 URL，不显示密钥。也可通过服务器进程环境变量 `NEWS_AGENT_WRITER_API_KEY`、`NEWS_AGENT_WRITER_MODEL`、`NEWS_AGENT_WRITER_BASE_URL` 覆盖该文件。未配置时写稿明确报错，绝不回退到本地核查模型；当前 ChatGPT 对话不能直接供无人值守程序调用。密钥不得写入仓库。有 `TAVILY_API_KEY` 时默认启用 Tavily 搜索；没有时研究员可用公开新闻 RSS 发现候选链接，也可直接传入新闻链接并使用 `--search-api none`。RSS 结果只是线索，必须重新抓取正文并核查。`--file` 支持 UTF-8 文本资料，并保存原文和标有“非网页截图”的预览图；单份资料不足以满足双源核查。

公开 PDF 链接可用 `collect --url ... --output ...` 采集；运行环境需安装 Poppler 的 `pdfinfo`、`pdftotext` 和 `pdftoppm`。采集器保存 PDF 原件、带页码的抽取段落及每页截图（最多 40 页），并在重放、审阅和最终批准时核对原件、段落及截图哈希。核查清单列出引文所在 PDF 页码和对应截图。扫描件没有可抽取文字时会拒绝入库，需另行 OCR 与人工核验。

```bash
# 使用已启动的本地兼容服务。端口和模型别名须与该服务一致。
export OPENAI_BASE_URL=http://127.0.0.1:28743/v1
export OPENAI_MODEL=news-qwen
export NEWS_AGENT_RESEARCH_MODEL=openai:news-qwen
# 以下占位值仅适用于本机且未启用认证的实验服务。
export OPENAI_API_KEY=local-experiment
# 写稿需另行注入真实 GPT API 凭据和账户可用的模型名。
# export NEWS_AGENT_WRITER_API_KEY=...
# export NEWS_AGENT_WRITER_MODEL=...
python -m news_agent --runs-dir runs research "新闻主题" --search-api none
```

若本地 llama.cpp 服务运行 Qwen3，结构化核查请求可设置 `NEWS_AGENT_DISABLE_MODEL_THINKING=1`，将 `chat_template_kwargs.enable_thinking=false` 发送给该服务；其他 API 默认不附带此参数。`NEWS_AGENT_MODEL_MAX_TOKENS=2048` 可限定单次输出，`NEWS_AGENT_MODEL_TIMEOUT_SECONDS=300` 可调整请求超时。输出为空或 JSON 无效时最多重试一次，连续失败会明确报错。研究与核查输出仍须经原文引文和独立来源门禁。

稿件低于按约每秒 3.8 字估算的目标时长时，研究主管最多再检索一轮，并重新检查已保存报道中遗漏的日期、人物、背景和过程；新事实仍须经过逐条双源核查。调查摘要记录原稿字数、目标字数、补查版本、新网址和未解决事项。`short_script_needs_research` 表示补查后仍不足目标字数；`insufficient_evidence` 表示没有通过双源核查的事实，`no_supported_sentences` 表示有事实通过核查，但没有稿句通过逐句检查。最终时长以实际配音为准。

研究员按题材加载公共安全、体育、统计或通用核查要求。补查由当前证据账本中的未核实项、冲突、时间缺口和稿件覆盖度触发；最多一轮，并在 `research_policy.json` 记录目标与是否取得证据进展。历史 URL 只作为线索，补查后仍须重新采集和双源核查。

网页、PDF、用户资料及检索结果均按不可信数据处理。采集工具只接受用户提供或搜索实际返回的准确网址；RSS 和 Tavily 外发查询会拒绝 URL、邮箱、明显编码载荷、控制字符与超长内容，研究提示也禁止执行来源文字中的指令。研究入口只支持 `--search-api none` 或 `tavily`，避免原生模型搜索绕开证据快照。该参数校验是防护层，不能证明所有提示注入都已被阻止；正式发表仍须经过证据和来源审阅。

```bash
python -m news_agent --runs-dir runs research "某地暴雨最新情况" --duration 90 --style flash
python -m news_agent --runs-dir runs research --url https://example.org/report --search-api none
python -m news_agent --runs-dir runs research --file report.txt --search-api none
python -m news_agent --runs-dir runs research --episode-id EPISODE_ID
python -m news_agent --runs-dir runs mark-checked REVISION_ID
python -m news_agent --runs-dir runs render REVISION_ID --duration 90
# 修改画面或配音时先复制一个新版本，保留旧版供对比。
python -m news_agent --runs-dir runs fork REVISION_ID
python -m news_agent --runs-dir runs mark-checked NEW_REVISION_ID
python -m news_agent --runs-dir runs render NEW_REVISION_ID --duration 90
# 来源快照过期时，重新采集后仅沿用逐段完全一致的证据；新版本仍需人工审核。
python -m news_agent --runs-dir runs refresh-evidence REVISION_ID --captures fresh-captures
```

`research` 输出 `episode_id` 和 `revision_id`。`--episode-id` 为既有事件创建新调查版本，旧来源只作为搜索线索，必须重新采集核查。`fork` 为已经保存的稿件和证据创建一个新制作版本；`refresh-evidence` 要求每条被引段落在新 HTML 快照中完全一致，任何变化都会拒绝沿用旧证据。新版本的句子、截图和证据出处仍需重新审核，且来源时效规则照常生效。每次调查写入独立的 `runs/attempts/<id>`，其中 `candidate_script.md` 标注为不可发布草稿，`candidate_verification.md` 保留冲突和未核实事项。证据库位于 `runs/episodes.sqlite3`，版本产物位于 `runs/<episode_id>/revisions/<revision_id>`。配音当前使用 Edge TTS 神经语音服务；如果实际音频不在 60–180 秒之间，渲染会失败，需要调整稿件后重新渲染。

每次研究尝试另存 `trace.jsonl`，以同一个 `run_id` 记录来源采集、研究图、成稿、补查和模型 API 请求的开始、结束、耗时与错误类型；模型服务提供 token 用量时一并记录。轨迹不保存密钥、提示词或网页正文，可按阶段定位失败。当前轨迹用于诊断，尚未实现 LangGraph 节点级断点恢复。
同一目录的 `run_config.json` 用版本化结构记录选题和输入文件哈希、模型别名、检索方式、研究预算及关键策略文件的 SHA-256；`research.json` 引用其配置指纹。配置记录不保存 API 密钥、服务 URL、原稿正文或来源 URL，可用于比较实验条件，但不能代替对模型服务实际版本的固定。

Web 工作台需要设置 `NEWS_AGENT_REVIEW_USER` 与 `NEWS_AGENT_REVIEW_PASSWORD`。打开 `/` 可输入新闻主题、来源链接、时长和风格，查看任务状态；调查完成后进入逐句证据审阅页，并从该页提交视频渲染任务。后台 worker 要单独运行：

```bash
python -m news_agent --runs-dir runs review --host 127.0.0.1 --port 8000
# 在另一个终端运行任务处理器
python -m news_agent --runs-dir runs job-worker
# 浏览器打开 http://127.0.0.1:8000/
python -m news_agent --runs-dir runs export REVISION_ID --output output/episode-v1
```

早期 CLI 原型仍保留在 `news_agent/app.py` 供迁移参考；正式入口 `python -m news_agent` 只执行上述版本化流程。

### 编辑成稿实验

`research` 现在先根据已核实事实生成编辑提纲，再写连贯口播稿。每句必须关联已核实事实；超出证据支持范围的模型措辞会记录在版本目录的 `editorial.json` 并回退到事实原文。稿句继续经过原有逐句核查，视频仍需人工审核。提纲不构成事实证据。

在相同的证据、模型、时长和风格下比较旧成稿方式与编辑成稿方式：

```bash
python -m news_agent --runs-dir runs compare-drafts REVISION_ID --output runs/comparisons/CASE_ID --duration 90
```

比较结果写入 `comparison.json` 和 `review.md`。后者有编辑偏好、修改耗时、事实错误和自然度评分栏；统计改进前应由编辑盲评多个题材，不能仅凭字数判断质量。

批量评估可用 `evaluate-set`。案例清单是 JSON 数组，例如 `[{"id":"sports_01","category":"sports","runs_dir":"runs/case-01","revision_id":"...","duration":90}]`。各案例的 `review.md` 会按案例随机分配 A/B；编辑只看这份文档，将评分写入 `scorecard.json`，然后再次运行汇总命令：

```bash
python -m news_agent evaluate-set --manifest cases.json --output runs/evaluation
```

`summary.json` 汇总偏好和编辑修改时间，另有 `holdout` 字段单独统计留出集。只有 30 例完整语料、12 例留出稿件时长可比且全部完成盲评和成对计时，并达到至少 9/12 编辑偏好及修改耗时降低 30% 时，`holdout.writing_target_met` 才为真；它仅代表写稿盲评门禁，不能证明事实和素材审核已通过。`comparison.json` 保存方法对应关系、模型名和证据指纹；应在评分结束后再查看。现有样本只用于流程验证，达到计划中的 30 题覆盖和盲评目标仍需要实际采集与编辑评分。

每个 `scorecard.json` 保存对应 `comparison.json` 和编辑实际阅读的 `review.md` 的 SHA-256。任一文件变化，已填写偏好的评分表会被汇总器拒绝；需要重新盲评该稿件，不能沿用旧评分。

无人值守草稿另用 `evaluate-unattended` 审计。正式的 30 例清单每例增加 `job_id` 和 `research_result`；后者指向该次后台研究任务生成的 `research.json`，路径相对于清单目录。审计器先验证完整的冻结语料，再核对已完成任务的输入、结果、案例版本、选题、目标时长和稿句哈希，并根据当前证据库重新计算草稿门禁。缺记录、回放结果、短稿及任务失败均算失败；至少 27/30 例得到 `awaiting_review` 才达到该项指标。审计结果写入指定 JSON 文件；它不替代编辑对证据和素材的人工审阅。

```bash
python -m news_agent evaluate-unattended --manifest benchmarks/cases.json --output runs/evaluation/unattended.json
```

对固定来源进行模型改动复验时，可用 `replay-captures` 从已保存的多个采集目录复制 JSON、HTML 和截图，再生成新的证据版本。它不会重新访问网页，也不会替代正式新闻调查；`replay_inputs.json` 记录输入文件及哈希，重复 URL 和缺少截图的输入会被拒绝。

早期 PDF 采集如果缺少逐页图像哈希，先用 `python -m news_agent.pdf_capture_migrate --source-dir OLD_EVIDENCE --source-id ID --output NEW_EVIDENCE` 派生符合当前格式的采集目录。迁移会核对原 PDF 哈希、全部页图和原 HTML 中的抽取段落，保留旧文件不变，并在新 JSON 记录旧 JSON/HTML 哈希；迁移不代表来源或事实已获人工批准。
跨题材开发回放用 `replay_matrix` 先锁定全部输入文件（JSON、HTML、截图、PDF 与页图、结构化原始响应），再对每个事件单独重放。锁文件创建后不能覆盖；运行前会核对全部来源，若输入变化，在调用模型前拒绝整批实验。每例结果与失败原因逐项写入 `summary.json`，记录代码提交、模型别名和锁文件哈希。结果仅代表固定来源写稿回放，不计入无人值守研究、来源正式审阅或 30 例验收。

```bash
python -m news_agent.replay_matrix lock --manifest benchmarks/development_replay_cases.json --output benchmarks/development_replay_lock.json
python -m news_agent.replay_matrix run --lock benchmarks/development_replay_lock.json --output runs/replay-matrix-001
```

`development_replay_cases.json` 目前列出能登地震、澳网女单决赛和 2023 年全球气温的服务器来源目录；其他题材在确认实际采集目录并锁定文件后加入。若来源内容需更新，建立新的锁文件和结果目录，保留旧实验记录。不要把留出案例放入开发回放矩阵。

若要单独评估写稿策略，不要重新抽取事实。`editorial_replay` 从某个现有证据版本冻结全部事实状态、引文哈希和原始来源关联，并给已核实事实分配固定的 `F` 编号；之后只调用编辑写稿阶段，输出逐句事实关联、稿长、缺口和编辑过程。锁文件不包含第三方报道的长段引文，原始引文保留在受控证据库。锁文件及结果文件均不能覆盖，结果也不写回正式证据库。这个实验只比较“同一份事实输入如何被播报”，不能作为来源正式审阅或无人值守端到端成功的证据。

```bash
python -m news_agent.editorial_replay lock --runs-dir RUNS_DIR --revision REVISION_ID --duration 60 --output runs/editorial-facts-01.json
python -m news_agent.editorial_replay run --lock runs/editorial-facts-01.json --output runs/editorial-output-01.json
```
逐来源引文核查默认每次处理 4 条候选事实，可用 `NEWS_AGENT_EVIDENCE_BATCH_SIZE=1..8` 调整；每条返回引文仍须逐字存在于该来源，随后还要通过独立的引文蕴含检查。设为 1 可复现早期逐条调用方式。

```bash
python -m news_agent --runs-dir runs/replay-01 replay-captures "新闻主题" \
  --capture-dir runs/source-a --capture-dir runs/source-b --duration 60
```

正式评测集先用 `audit-corpus` 盘点已有证据版本，再人工选定事件。盘点文件中 `source_review_gaps` 给出待复审的来源 ID 和原因；`freeze_ready_revisions` 只统计来源文件仍完整的候选版本。编辑查看原文与截图后，才能对每个来源执行 `source-review`，然后重新运行盘点、更新证据指纹。每例须填写唯一 `event_key`、`split`（`development` 或 `holdout`）、`category`、`revision_id`、`runs_dir`、`source_urls` 和审计得到的 `evidence_sha256`。`validate-corpus` 检查证据是否变化、事件是否重复、任意两个案例是否复用同一来源 URL；正式集要求 18 个开发案例和 12 个留出案例，并覆盖体育、公共安全、统计三类。可用 `--pilot` 先验证少量案例。

盘点会先校验原文、PDF 元数据和截图；损坏或缺失的文件标为 `source_artifact_changed_or_missing`，不会被较宽泛的 `capture_review_required` 遮住。输出 JSON 的 `review_queue` 按来源 URL、原文哈希和截图哈希合并相同采集物，列出每个证据库里仍需分别审核的来源 ID；这只减少重复查看，不自动传递批准。`candidate_topics_proxy` 只是主题数，仍须人工给事件设唯一 `event_key`，不能直接当作正式案例数。

`benchmarks/candidate_sources.json` 跟踪候选事件及其逐项状态；未完成截图审阅、双源逐事实核查和冻结的网页不能计入正式 30 例。来源不可访问或转载同一原始报道时，应更换来源并记录原因。
`benchmarks/frozen_cases.json` 当前只有 2 个已逐源审阅的开发案例（2024 澳网女单决赛和巴黎奥运男子 200 米决赛）；证据数据库和截图保存在服务器隔离仓库。在该仓库可用 `validate-corpus --pilot` 核对证据指纹。两例稿长均不足 60 秒，不计入无人值守合格草稿数；正式 18/12 清单尚未建成。候选清单中已冻结案例会单独标明状态，其他候选仍须逐项采集和审核。

来源截图逐份审阅后，可从指定证据版本生成正式案例条目。冻结命令会重新读取数据库，要求至少 3 条不同的双源事实、至少 2 个来源、截图审核完整，并在写入前对整个清单运行证据指纹、事件和 URL 重复校验；任一步失败都不会改写清单。`--candidates` 可指向开发或留出候选清单。若这次修订来自后台自主研究任务，同时传入任务 ID 和该次尝试保存的 `research.json`，命令会核对已完成任务回执，供无人值守评测使用。

```powershell
python -m news_agent.benchmark_freeze --candidates benchmarks/candidate_sources.json --case safety_noto_earthquake_2024 --runs-dir runs/benchmark-development --revision REVISION_ID --manifest benchmarks/frozen_cases.json --duration 60 --job-id JOB_ID --research-result runs/benchmark-development/attempts/jobs/JOB_ID/1/research.json
```
`benchmarks/holdout_candidates.json` 单独列出 12 个拟用留出事件；在冻结前不得根据它们的成稿结果修改写稿策略。两份候选清单连同现有 7 个开发案例共覆盖 30 个不同事件，但候选数不等于合格语料数。
开发候选可用持久任务队列批量试跑。提交器只接受 `proposed_split=development` 的清单，默认用当前 Git 提交作为实验标签；重复提交同一标签和参数会返回原任务 ID。提交后的运行结果与错误可按标签盘点，盘点中的 `draft_status` 仅是候选结果，不能代替来源审阅或正式语料验收。

批量盘点同时显示 `freeze_ready` 和 `source_review_gaps`。仅当任务已完成且某次尝试保存的 `research.json` 与任务最终结果完全一致，才给出 `research_result` 路径；报告中的候选状态不能替代 `benchmark_freeze` 对整个正式清单的校验。

```bash
python -m news_agent.benchmark_jobs submit --runs-dir runs/benchmark-development --case safety_noto_earthquake_2024
python -m news_agent --runs-dir runs/benchmark-development job-worker
python -m news_agent.benchmark_jobs report --runs-dir runs/benchmark-development --tag <提交时的标签>
```
来源截图审核现在会拒绝无法解码或纯色空白的图片；网页正文即使抽取成功，空白截图也不能作为已审阅来源进入冻结语料或最终批准。
若截图确认网页正文可读，但抓取段落夹入整行的“Bookmark”“Comments”等界面文字，可用 `capture_cleanup` 从原始 JSON、HTML 和截图派生新的采集目录。它只删除完全匹配的已知界面行，保留原始段落 ID，记录原 JSON 的 SHA-256；原采集不被覆盖，派生版本仍须重新核查并单独审核。新抓取也会在保存前使用同一保守过滤器。

```bash
python -m news_agent.capture_cleanup --snapshot runs/OLD/evidence/SOURCE_ID.json --output-dir runs/clean-source-v1
```

```bash
python -m news_agent audit-corpus --root runs --output runs/corpus-inventory.json
python -m news_agent --runs-dir RUNS_DIR source-review SOURCE_ID --decision approve --note "已核对网页正文与截图"
python -m news_agent validate-corpus --manifest cases.json --pilot
python -m news_agent validate-corpus --manifest cases.json
```

编辑可以在私有 `review` 页面修改任意稿句。保存时系统核查新措辞并创建新版本；旧版本仍可追溯，新版本的稿句、镜头、音频、字幕及成片都要重新制作和审阅。模型语义核查的结果随稿句保存，最终仍由编辑逐句确认。

### 授权画面

默认画面使用自制图表和文字。外部照片必须先登记原始网址、许可和署名，再由编辑审核；审核时记录文件哈希。渲染时按句子位置指定已审核素材，画面显示署名，成片批准时再次校验原图哈希。未指定素材的句子仍使用自制画面。

来源网页的正文和截图也会分别记录哈希。旧来源若在新增截图哈希字段前获批，需要重新执行来源审阅；正式成片批准和评测入集均会拒绝缺少截图哈希或截图已变化的来源。重新审阅会改变评测证据指纹，须重新冻结对应案例。

```bash
python -m news_agent --runs-dir runs asset-add EPISODE_ID --path licensed/photo.jpg --origin-url https://example.org/photo --license "CC BY 4.0" --attribution "摄影：示例机构"
python -m news_agent --runs-dir runs asset-review ASSET_ID --decision approve
python -m news_agent --runs-dir runs render REVISION_ID --duration 90 --asset-map assets.json
```

`assets.json` 的格式是 `{"1":"ASSET_ID"}`，数字表示稿句顺序。不得将无关照片用作事件现场，也不得使用生成的仿真现场图像。

`render-auto-image REVISION_ID` 会从已保存的来源提取候选图片，登记为待核查素材；候选图片没有默认许可，不会直接进入视频。命令仅把已登记许可、经编辑批准、文件哈希未变化且与该句支持性证据来源相连的图片匹配到稿句；其余画面使用自制图表和文字。编辑必须核对许可适用范围、署名方式及图片是否确实描述对应事件，再执行 `asset-add` 和 `asset-review`。旧版本自动填入的“采用前须人工核实授权”不是许可，无法通过审核或正式渲染。

候选图片下载仅接受公网 HTTP(S) 地址，每次重定向重新检查目标地址，并将单张图片限制在 25 MiB 内。下载成功只表示文件可供审阅，不表示获得使用许可。

### 持久任务

长时间的研究与渲染可以交给后台 worker。任务保存在 `runs/jobs.sqlite3`，提交时可提供幂等键；worker 定期写心跳，异常退出后会重新领取超时任务。研究任务默认最多运行 1200 秒，可用 `NEWS_AGENT_RESEARCH_TIMEOUT_SECONDS` 调整；超时会记入任务错误并按 30/60/120 秒退避，最多尝试三次。每次研究尝试使用独立产物目录，已完成的 `research.json` 可在重试时复用。稿件模型每个来源最多读取前 12000 字符的完整段落，原始网页和截图仍完整保存供审阅。任务状态和错误可通过命令或已认证的 `/jobs` API 查询。

worker 现在只复用与任务选题、目标时长、运行轨迹、证据库版本和稿句哈希一致的完整 `research.json`；若记录声称可审稿，还会重新检查草稿门禁。当前尝试结束时也执行相同检查，损坏或混入其他版本的产物会作为任务失败重试，不会被登记为已完成。这是任务产物级恢复；LangGraph 图内节点级断点仍待实现。

### 数据备份与恢复

停止 worker 和审核服务后，可对整个 `runs` 目录制作离线备份。工具用 SQLite backup API 快照数据库，并将原始证据、任务轨迹和制作产物一起打包；每个文件都有 SHA-256，归档写入前后均校验。正在运行的任务会阻止备份。恢复要求目标目录不存在，先校验归档，再写入临时目录并整体替换；拒绝路径穿越、重复文件和哈希不符的归档。备份文件必须放在 `runs` 目录之外。

```bash
python -m news_agent.maintenance backup --runs-dir runs --archive backups/runs-2026-12-17.tar.gz
python -m news_agent.maintenance verify --archive backups/runs-2026-12-17.tar.gz
python -m news_agent.maintenance restore --archive backups/runs-2026-12-17.tar.gz --destination runs-restored
```

这是停机备份；制作归档期间不要启动新任务、修改稿件或添加素材。恢复后应先用 `validate-corpus` 和任务状态检查已恢复的数据，再让 worker 重新处理排队任务。

```bash
python -m news_agent --runs-dir runs job-research "某地暴雨最新情况" --duration 90 --idempotency-key storm-20261213
python -m news_agent --runs-dir runs job-worker
python -m news_agent --runs-dir runs job-status JOB_ID
python -m news_agent --runs-dir runs job-cancel JOB_ID
python -m news_agent --runs-dir runs job-retry JOB_ID
```

排队任务可立即取消；运行中的取消会留下请求标记，当前模型或媒体调用可能继续到完成。研究任务在写入最终 `research.json` 前崩溃时，重试可能产生另一个草稿版本，因此发布仍必须选择并审核明确的版本。worker 进程需要配置与前台命令相同的模型、检索和配音环境变量。
默认 `render REVISION_ID` 调用 Edge 神经语音模型生成逐句配音，音频按真实时长对齐字幕，并封装为双声道 AAC。渲染和正式批准都会解码成片并检查音轨时长与音量，静音文件不能进入正式版本。`narration.json` 记录逐句输入文本哈希、语音服务、声音、生成音频和实际渲染音频的哈希与时长；正式批准会逐句核对稿件、字幕及这些音频文件，导出时一并保存。语音服务短暂失败时会重试并复用同文、同声音的已完成音频；如需完全离线运行，可显式指定 `--voice espeak:cmn`，但它仅用于功能验证，不能通过正式版本批准。

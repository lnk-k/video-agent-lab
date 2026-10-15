# 面向知识视频的素材检索与粗剪 Agent

目标：把自然语言需求转成有来源依据、可修改、经校验的剪辑方案，并在用户确认后导出视频和字幕。

当前已实现素材预处理、本地中文语音转录与纠错、关键词与语义检索、自然语言生成/修改方案、批量上下文及边界检查。T01 第 2 版已确认并导出 40.404 秒视频；新保留素材六项任务中四项生成草稿、两项报告缺项，生成内容的人工质量仍待复核。详见 [保留素材首轮评测](docs/保留素材首轮评测.md)。

现已增加手工剪辑方案、不可变版本、时间轴、确定性校验，以及具体版本确认后的 MP4/SRT 后台导出。

## 本地启动

已在 macOS Apple Silicon、Python 3.13 和 FFmpeg 9.0.2 测试。需要 Python 3.11+，以及 PATH 中的 ffmpeg/ffprobe。Worker 使用 POSIX 文件锁，支持 macOS/Linux，暂不支持原生 Windows。

在项目根目录执行：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pip install --no-deps -e .
```

统一启动 API 与 Worker（终端保持运行，Ctrl+C 停止这次启动的两个服务）：

```bash
.venv/bin/python scripts/dev.py
```

检查当前状态：

```bash
.venv/bin/python scripts/dev.py doctor
```

诊断显示 API 健康、Worker 是否持有锁、数据目录和 FFmpeg 是否可用，不输出模型密钥。若已有服务占用端口或 Worker 锁，启动器会提示并退出，不接管已有进程。可用 `--port 8766 --data-dir /绝对路径/独立数据目录` 启动独立实例；API 与 Worker 自动共用该目录。启动器从项目目录运行服务，诊断本地 HTTP 不经代理。

需要分别运行时，仍可用两个终端：

```bash
.venv/bin/python -m uvicorn video_agent.api:app --host 127.0.0.1 --port 8765
.venv/bin/python -m video_agent.worker
```

本入口为前台开发运行，不是开机自启或进程守护。电脑重启或启动终端退出后，重新运行即可。Worker 启动会按原逻辑恢复中断任务、处理已有队列，因此演示建议使用明确的数据目录。

打开 http://127.0.0.1:8765/ 使用“叙片”工作台：选择项目、上传与转录素材，检索并播放片段，提交 Agent 需求，审看方案版本、锁定片段并确认导出。任务区显示运行结果及 MP4/SRT 下载。

页面支持历史版本查看、差异对比和恢复为新版本；裁片可删除、按钮排序，替换内容可通过修改需求完成。尚无拖拽时间轴、波形编辑或自由输入裁剪点。API 与 Worker 都需要保持运行；Agent 按钮才会提交模型调用。

也可打开 http://127.0.0.1:8765/docs 使用交互接口：

1. `POST /projects`：输入项目名称，复制返回的 `id`。
2. `POST /projects/{project_id}/videos`：填入项目编号并上传样例视频。
3. `GET /tasks/{task_id}`：查看返回的任务编号，直到成功或失败。
4. `GET /videos/{video_id}`：查看时长、分辨率、帧率及有无音轨。
5. `GET /videos/{video_id}/source`：读取原视频；播放能力取决于浏览器格式支持。

默认数据保存在 `data/`，不进入版本控制。预处理成功时任务为 `succeeded`，素材为 `awaiting_transcription`，表示音频已准备好、尚未转录。继续调用下方转录接口后，完成时素材状态变为 `ready`。无音轨的视频保留元信息并报告失败。失败任务可用 `POST /tasks/{task_id}/retry` 重试，调用者应先处理失败原因。

单次处理队列任务：

```bash
.venv/bin/python -m video_agent.worker --once
```

## 配置

素材处理配置来自进程环境；Agent 的 DEEPSEEK_* 配置额外读取项目 `.env`，进程环境优先。`.env.example` 只是模板。

| 环境变量 | 默认值 | 用途 |
|---|---|---|
| VIDEO_AGENT_DATA_DIR | ./data | 数据与数据库目录，API 和 Worker 必须相同 |
| VIDEO_AGENT_MAX_UPLOAD_MB | 512 | 每个文件保存时的大小上限 |
| VIDEO_AGENT_MEDIA_TIMEOUT | 300 | ffprobe/FFmpeg 每次调用超时秒数 |

目前仅用于本机单用户，不包含账号鉴权和公网部署的入口限流。上传大小在保存阶段检查，不等同于在请求到达前拒绝整个上传。

只有提交 Agent 运行才调用 DeepSeek API；ASR 和视频处理仍在本机。API 接入不需要本地部署 DeepSeek；请勿提交真实密钥。

## 测试

本机新虚拟环境安装与空库启动已验收，见 [复现记录](docs/交付/新虚拟环境复现验收.md)。可运行 `.venv/bin/python scripts/smoke_local.py --output .tmp_check/my-smoke` 验证真实上传/预处理链路；输出目录须不存在，脚本不调用模型。

```bash
.venv/bin/python -m pytest -q
```

测试通过 `tests/conftest.py` 自动为 `127.0.0.1`、`localhost` 和 `::1` 合并代理绕过项，保留已有 `NO_PROXY`/`no_proxy` 条目与外部服务代理配置。该环境会传给测试启动的 Worker 子进程，每项测试结束后恢复；无需手工设置环境变量，不修改本机 `.env` 或生产请求行为。真实 HTTP 协议测试使用本地假模型服务，不调用付费 DeepSeek API。程序测试通过不代表方案已通过人工听审或成片验收。

测试调用真实 FFmpeg 生成一秒色块/正弦波视频，验证上传与提取音频、无音轨、损坏文件、文件缺失、空文件、大小上限、独占 Worker、中断恢复和重试。合成素材仅验证工程链路，不证明语音识别或检索质量。

## 后续工作与参考

求职展示材料：

- [架构与技术讲解](docs/交付/架构与技术讲解.md)
- [三分钟演示脚本](docs/交付/三分钟演示脚本.md)
- [已录制演示视频与验证](docs/交付/演示视频交付.md)
- [简历项目与面试草稿](docs/交付/简历项目与面试草稿.md)

- [可复现检索评测](evals/README.md)：30 条开发查询，含冻结语料、AI 草稿标签、真实两种方法输出与失败分析；尚非独立人工测试集。
- [开发任务清单](docs/开发任务清单.md)
- [首批验收任务](docs/首批验收任务.md)
- [样例素材来源](docs/样例素材来源.md)
- [项目日志](PROJECT_LOG.md)
- 实现参考：[FastAPI 文件上传](https://fastapi.tiangolo.com/tutorial/request-files/)、[SQLite Python 接口](https://docs.python.org/3/library/sqlite3.html)。

## 本地转录与搜索

工作台现在支持逐段文字纠错：点击素材，点击转录段的“纠错”，填写文字及修改依据后保存新版本。转录版本下拉框可查看历史；历史版本只读，编辑必须基于当前版。仅改变文字，不修改时间区间。旧剪辑方案与已导出的字幕仍绑定旧引用，如需使用新文字，应以新转录重新选段并保存新的剪辑方案。

对应接口：`GET /videos/{id}/transcripts` 列出版本，`GET /videos/{id}/transcripts/{version}` 读取历史，`POST /videos/{id}/transcript/revisions` 提交 `{base_transcript_id, changes:[{segment_id,text}], reason}`。过期基准或转录处理中返回 409；空文字、无变化、重复/错误片段及额外时间字段返回 422。普通转录请求复用纠错结果，显式 `force:true` 才重新识别。详见 `docs/转录纠错验收.md`。

1. 音频提取完成后调用 `POST /videos/{video_id}/transcriptions`，请求体 `{}`。
2. 查询返回任务：首次运行会下载 faster-whisper small 模型（约 460 MB），CPU 本地转录可能需要数分钟；无音频上传和付费 API 调用。
3. 成功后读取 `GET /videos/{video_id}/transcript`，获得转录版本、模型配置、片段编号、起止毫秒和原文。
4. 调用 `POST /projects/{project_id}/search`，例如 `{"query":"空间站","limit":5}`。
5. `GET /segments/{segment_id}/context` 返回命中片段及其前后各一个片段。搜索结果中的 `preview_url` 包含媒体时间范围。

转录使用 faster-whisper small、CPU int8、固定中文、VAD 和简体提示词。模型版本固定为 `536b0662742c02347bc0e980a01041f333bce120`，参数和引擎版本参与缓存键。更换模型时同时配置 `VIDEO_AGENT_ASR_MODEL` 和对应 `VIDEO_AGENT_ASR_REVISION`。超时可用 `VIDEO_AGENT_ASR_TIMEOUT` 调整，默认 900 秒，超时会终止转录子进程。

相同视频/配置且当前转录可用时直接复用；`{"force":true}` 请求新版本。同一视频不并行执行重任务。转录失败保留上一版可搜索文本，任务错误另行展示。当前不复用不同视频记录间的转录。

原始片段沿用 ASR 返回的语音区间，派生检索段按下方规则合并，尚未保证语法上的完整句子。结果校验整数时间、顺序、非空及源视频边界。ASR 文本仍可能有同音字和专名错误，需人工复核。

关键词基线在查询与匹配端使用 OpenCC 简繁归一化、jieba 分词及少量停用词，返回原文保持不变；分数是匹配查询词占比，**不是可信概率**。没匹配只说明关键词未命中，不证明素材无答案。候选从 SQLite 的活动转录版本读取，适合小规模开发。

实现参考：[faster-whisper 官方仓库](https://github.com/SYSTRAN/faster-whisper)。

实际样例转录中存在专名错误和未核验的时间空隙。当前结果证明流程运行成功，不代表内容已达到可直接发布的准确率。PyAV 约束为 15—16 系列，避免 19 版本与 faster-whisper 1.2.1 解码参数不兼容。

## 转录质量提示与检索段

`GET /videos/{video_id}/transcript` 现在附带 `quality`，列出至少 5 秒没有转录覆盖的区间（含开头和结尾）。这些区间需要复核，不能自动认定为静音或漏识别。覆盖率只计算时间覆盖，不代表文字准确率。

`GET /videos/{video_id}/chunks` 返回按现有 ASR 边界合并的检索段，目标约 15 秒、通常不超过 40 秒，不跨越大于 2 秒的空白；不足 15 秒的尾段会保留。若单个 ASR 区间已超过 40 秒，则保留并标记 `oversized`，不伪造内部时间。每段保存原始 `segment_ids`，版本变更后派生编号随之变化。此功能并不保证语法句子完整。

搜索可传 `{"query":"软件","unit":"chunk","limit":5}`。默认 `unit=segment` 仍检索原始区间。chunk 命中后可通过其 `segment_ids` 查询原始片段上下文，不把 chunk 编号传给 `/segments/{id}/context`。

诊断实验可使用 `scripts/compare_asr.py`：

```bash
.venv/bin/python scripts/compare_asr.py data/gap_40_50.wav --output data/recheck_40_50.json --offset-ms 40000 --no-vad --no-skip
```

这里的音频是开发样例的 40—50 秒裁片。实验文件不会覆盖数据库中的活动转录。详见 `docs/转录质量与片段组织验收.md`。

## 本地语义检索

安装可选依赖并预下载模型（锁定依赖安装已包含此阶段的环境）：

```bash
.venv/bin/python -m pip install -e '.[semantic]'
.venv/bin/python -m video_agent.semantic --download
```

`POST /projects/{project_id}/search` 请求示例：

```json
{"query":"通过编程让空间站自动完成任务","method":"semantic","unit":"chunk","limit":3}
```

默认仍为 `method=keyword`。语义检索使用 BAAI/bge-small-zh-v1.5，固定 revision `7999e1d3359715c523056ef9478215996d62a620`，CPU、CLS 池化及归一化，查询添加检索指令。实现依据：[官方模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5)。查询和文本先简繁归一化；原文不变。最长 512 tokens，超长截断会分别在 `query_truncated` 和 `embedding_truncated` 标明。

API 仅加载本地模型，缺依赖/模型时返回 503，不自动下载。首次语义请求加载模型并生成向量，会比后续查询慢。当前采用单进程锁串行推理和精确向量扫描，适合小规模本机开发；没有后台向量任务、硬超时或大规模索引服务。关键词查询独立可用。

向量保存在 `data/embeddings/`，缓存键包含项目、候选内容及顺序、转录版本、切分信息、模型 revision、归一化配置及关键库版本。活动转录变化会重建缓存；旧缓存保留，尚无自动清理。并发转录切换时，请求返回读取时的快照及明确转录版本。

返回余弦相似度、来源时间及预览入口；分数不是正确概率，素材无答案也会给出候选。本阶段不设置未经标定的拒答阈值。语义搜索不能恢复 ASR 遗漏的文字。

复现样例对照（输出路径必须未存在）：

```bash
.venv/bin/python scripts/compare_search.py --project-id be027431a3ed4a239c8a91f5265de6d8 --output data/search_comparison_new.json
```

## 手工剪辑方案

- `POST /projects/{project_id}/plans/validate`：仅校验，不保存；结构合法的请求返回 `valid`、错误、警告及时间轴。
- `POST /projects/{project_id}/plans`：仅保存通过校验的方案为版本 1；非法方案返回 422。
- `GET /projects/{project_id}/plans`：列出该项目方案及最新版本号。
- `GET /plans/{plan_id}`：读取最新版本。
- `GET /plans/{plan_id}/versions/{version}`：读取指定历史版本。
- `POST /plans/{plan_id}/versions`：提交 `{"base_version":1,"plan":{...}}` 新增版本；基准过期返回 409，不覆盖历史。

方案结构：

```json
{
  "title": "待审看的介绍",
  "target_duration_ms": 40000,
  "max_duration_ms": 45000,
  "clips": [{
    "video_id": "实际素材编号",
    "transcript_id": "实际转录编号",
    "segment_ids": ["实际原始片段编号"],
    "start_ms": 0,
    "end_ms": 7000
  }]
}
```

编号和时间必须取自实际转录或检索结果，示例不是可直接保存的数据。`clips` 数组顺序即成片顺序。每个裁片必须引用同一转录中连续且按原序排列的原始片段，首尾时间必须与引用边界完全一致；chunk 需展开其 `segment_ids`。跳过中间内容时拆为多个裁片。毫秒必须是整数，拒绝小数、字符串和布尔值。

硬错误包括素材归属、文件缺失、转录或片段引用错误、范围越界和总时长超限；软警告包括与目标时长不同、源区间重复/重叠、历史转录和超过 2 秒的转录空白。警告不阻止保存，需审看内容。

响应保存 `saved_validation`（保存时的文字、哈希、转录版本和时间轴）并返回 `current_validation`（读取时重检）。后续转录升级不替换旧版引用，源文件丢失会使当前检查失败。此处只检查源文件存在及已存元数据，不重新解码或计算哈希；导出前仍需复验。名义时长按区间累加，不代替成片帧级时长检查。

片段锁定和对话修改用法见下文。开发样例演示命令会创建一份新方案及两个版本，不自动确认或导出：

```bash
.venv/bin/python scripts/demo_edit_plan.py --output data/edit_plan_demo_new.json
```

## 确认与导出

审看具体版本的原文、片段和时长后，按以下流程调用接口：

1. `POST /plans/{plan_id}/versions/{version}/confirm`：记录该版本确认，重复调用幂等。
2. `POST /plans/{plan_id}/versions/{version}/exports`：创建后台导出，同一版本复用同一任务；未确认返回 409。
3. `GET /exports/{export_id}`：查询 queued/running/succeeded/failed、错误与结果。
4. 成功后通过 `/exports/{export_id}/video` 和 `/exports/{export_id}/subtitles` 下载 MP4 和 SRT。
5. 失败原因处理后调用 `POST /exports/{export_id}/retry`；同一任务重试，中断运行在 Worker 重启后标记失败。

确认只绑定指定不可变版本，新版本必须另行确认。这是本机单用户的流程状态，不是身份认证。导出不改动素材状态，独立 Worker 在素材队列空闲时处理导出。

输出统一为 640×360、25fps、H.264/AAC 48kHz 双声道；画面保持比例并补黑边，保留原声。先逐片段转码，再拼接；SRT 偏移按实际裁片时长累加，文字沿用原始转录，不生成字幕烧录。

导出前重新校验方案、源文件 SHA-256 和媒体；导出后检查音轨、解码、字幕边界及实际成片硬时长。单段及拼接时长各允许至多 80ms 的偏差用于检测异常，但硬时长上限不加宽限。超过上限标为失败，不提供下载。输出成功前放在临时目录；源数据和旧方案不被修改。

每次 FFmpeg 调用使用 `VIDEO_AGENT_MEDIA_TIMEOUT`（默认 300 秒），没有整个多片段任务的总超时或取消接口。当前为小规模 CPU 串行导出，字幕精度依赖 ASR，成片语义质量需人工检查。

## Agent：自然语言生成待审方案

在项目 `.env` 填入以下配置，文件已被 Git 忽略，不要把密钥贴到聊天或仓库：

```dotenv
DEEPSEEK_API_KEY=在本机填写
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4-pro
```

如果使用第三方 API 服务，需要填写该服务实际提供的兼容地址与模型名，并支持工具调用。默认采用官方接口、非思考模式，参考 [DeepSeek Chat Completions 文档](https://api-docs.deepseek.com/api/create-chat-completion/)。每次执行读取配置，无需为修改 `.env` 重启；已有进程环境变量优先。

`POST /projects/{project_id}/agent-runs`：

```json
{
  "instruction": "介绍空间站的长期驻留目标与技术优势，缺少素材就明确报告",
  "target_duration_ms": 40000,
  "max_duration_ms": 45000
}
```

返回运行编号后，用 `GET /agent-runs/{id}` 查看状态、工具事件、模型返回的 token usage、耗时和结果。缺 Key 返回 503。独立 Worker 在素材与导出队列空闲时处理 Agent；当前失败后需重新提交，重新提交会新建运行并可能重新计费。

模型可调用检索、上下文、视频元数据、提交校验方案和报告缺项五类工具；不能确认、导出、写任意文件或执行 Shell。项目范围由服务固定。提交方案只能引用本次工具返回的片段，不允许放宽用户给出的时长参数。通过校验只代表结构合法，不代表主题和语义正确。

最多 8 轮模型交互、累计 16 次工具调用，最多 3 次候选方案提交。同轮多个只读工具按顺序执行；保存方案或报告缺项必须单独调用，混用时整轮不执行并反馈模型。单次模型 HTTP 超时 30 秒、每次最多生成 4096 tokens；整个 Agent 子进程 180 秒超时终止。没有自动网络重试、取消接口和价格换算；记录供应商返回的 usage，不把它当作费用账单。普通文字答复不视为成功方案。

成功状态 `succeeded` 返回新建未确认方案编号；`needs_material` 表示模型报告缺项，仍需人工判断；`failed` 记录错误。模型只接收需求、检索文本和必要元数据，不上传原始视频/音频。素材文本被提示为不可信数据，工具权限与确定性校验由程序约束；这不是对所有提示注入或语义误判的完整保证。

当前时长目标/上限需在请求中显式提供，尚未实现从自然语言中稳定提取所有约束与前端交互。见 `docs/Agent接入验收.md`。

## 对话修改与锁定

`POST /plans/{plan_id}/locks` 请求 `{"base_version":1,"locked_indices":[0]}`，创建第 2 版并锁定第一段（从 0 开始）。设置 `locked_indices: []` 是显式解锁，也会创建新版本。旧版本内容、锁和确认状态均不改写。锁定只允许通过这个用户接口修改，没有提供给模型的锁操作工具。

锁定保护裁片的数组序号、视频/转录/片段引用及源起止时间。普通修订和 Agent 修订都不能删除、替换、移动或修改该裁片；若前面未锁定的裁片时长改变，它在成片中的绝对播放时刻可能改变，当前不是绝对时间轴锁。

在 Agent 请求中同时提供 `base_plan_id` 和 `base_version`，即可在该方案上生成新版本：

```json
{
  "instruction": "保持第一段不变，将第二段缩短，删去软件规模与自动化部分",
  "target_duration_ms": 18000,
  "max_duration_ms": 25000,
  "base_plan_id": "34e93e6a265b43f2985aa2456cd4beb6",
  "base_version": 2
}
```

示例对应本次历史演示；当前该方案已到第 3 版，再使用基准 2 会返回 409。提交前应读取最新版本。需要强制“保持某段不变”时先调用锁定接口；仅自然语言要求不是程序锁。

基准方案及其已有引用会传给模型，修改可直接复用；新引用必须由本次检索或上下文工具读取。新建方案仍须先搜索。接收请求、开始运行和保存时均校验基准版本，保存时在数据库事务内再次检查，发生并发修订则拒绝过期结果。模型不能另建方案绕过修改模式中的锁。

`GET /plans/{plan_id}/diff?from_version=2&to_version=3` 返回按序号比较的裁片变化、标题/时长参数变化及锁变化。历史版本通过原读取接口访问；若要恢复旧内容，可将历史方案内容作为新修订提交，但仍必须满足当前锁和素材校验。

新版本没有自动确认，须用户审看后确认导出。工作台提供裁片卡片和版本操作，尚无多轨时间轴或完整聊天历史界面。真实修改证据见 `docs/对话修改与锁定验收.md`；页面验证见 `docs/工作台页面验收.md`。

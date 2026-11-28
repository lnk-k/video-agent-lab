# StoryCut · 面向知识视频的 Hybrid RAG 与可控粗剪 Agent

> 将自然语言创作需求转化为**来源可追溯、经确定性校验、支持版本锁与人机协同确认**的剪辑方案，并由双池并发 Worker 导出原声 MP4 与精准映射的 SRT 字幕。

---

## 核心工程亮点与实测指标

- **两阶段 Hybrid RAG + 本地 Cross-Encoder 重排**：结合 Okapi BM25（简繁归一化 + 防分词切碎 bigram）与本地 `BAAI/bge-small-zh-v1.5` 双路召回、RRF 融合，并接入本地离线 `BAAI/bge-reranker-base` 精排；语义模型不可用时自动优雅降级为 BM25。
- **防幻觉受限工具循环（Bounded Agent Loop）**：模型仅可调用受限只读检索/边界检查工具与草稿提交工具，程序强制校验 `segment_ids` 引用白名单（`seen` 集合）、连续片段与时间戳边界、硬时长上限及用户锁定段（`locked_indices`），禁止擅自确认或导出。
- **上下文工程降本（Context Pruning + 幂等缓存）**：只读工具参数归一化缓存 + 滑动窗口历史轮次裁剪（跨轮次 ID 去重、按视频分组折叠），在 12 条真实多轮历史轨迹离线重放中累计输入体积下降 **31.24%**，7 轮长任务最高下降 **46.81%**。
- **实时可观测与双池并发架构**：`GET /agent-runs/{id}/stream` 原生 SSE 流式推送（支持 `Last-Event-ID` 断点续传）；Worker 采用 **Media/CPU 池 + Agent/IO 池** 双池并发调度，避免长视频转录/渲染阻塞 Agent 对话规划，支持三类排队任务取消。
- **完整工程质量保障**：**108 项自动化测试**（含真实 FFmpeg 编解码、SQLite 事务/并发冲突 `409`、本地 HTTP/子进程协议、SSE 流式与双池并发），支持 **Docker Compose 一键部署** 与冻结评测集一键复现。

---

## 量化评测结果

### 1. 检索评测：五路方法冻结集对照

在两个冻结语料评测集上对 `keyword`、`bm25`、`semantic`、`hybrid`（BM25+BGE RRF）与 `hybrid_rerank`（RRF + Cross-Encoder）进行同台对比（详情见 [多素材报告](evals/results/multisource_v1_hybrid_rerank_20261128/report.md) / [单素材改写报告](evals/results/space_station_dev_v1_hybrid_rerank_20261128/report.md)）：

| 数据集 | 方法 | Hit@1 | Hit@3 | Recall@3 | MRR@3 | 热运行中位延迟 |
|---|---|---:|---:|---:|---:|---:|
| `multisource_v1`（3 素材 / 41 候选 / 28 有答案） | `keyword` | 0.750 | 0.929 | 0.839 | 0.833 | 5.70 ms |
| | `semantic` (BGE) | 0.536 | 0.857 | 0.744 | 0.685 | 4.88 ms |
| | `hybrid` (BM25+BGE RRF) | 0.643 | 0.893 | 0.762 | 0.762 | 11.53 ms |
| | **`hybrid_rerank` (RRF + Rerank)** | **0.786**（test 划分 **0.850**） | **0.929** | **0.881** | **0.845** | **185.52 ms** |
| `space_station_dev_v1`（20 有答案含 13 改写） | `keyword` | 0.750 | 0.900 | 0.900 | 0.825 | 1.37 ms |
| | `semantic` (BGE) | 0.900 | 0.950 | 0.900 | 0.925 | 4.96 ms |
| | **`hybrid_rerank` (RRF + Rerank)** | **1.000** | **1.000** | **1.000** | **1.000** | **107.22 ms** |

### 2. Agent 上下文裁剪降本：真实历史多轮轨迹离线重放

基于主库 12 条多轮真实历史运行轨迹的离线确定性重放（零额外 API 费用，完整报告见 [context_pruning_replay_v2_20261128/report.md](evals/results/context_pruning_replay_v2_20261128/report.md)）：

| 对比维度 | 基线（无裁剪） | v1 朴素裁剪 | **v2 跨轮去重 + 视频分组折叠** |
|---|---:|---:|---:|
| 12 条多轮轨迹总累计输入 | 417,376 字符 | 377,547 字符 (-9.54%) | **286,976 字符 (-31.24%)** |
| 5 轮跨素材任务 `4b860aca40` (T01) | 67,664 字符 | 60,157 字符 (-11.09%) | **43,094 字符 (-36.31%)** |
| 7 轮 14 工具长任务 `f7893bbe04` | 104,864 字符 | 90,481 字符 (-13.72%) | **55,773 字符 (-46.81%)** |

---

## 系统架构

```mermaid
flowchart LR
    UI["叙片工作台 UI\n(SSE 实时流 + 版本差异 + 审看确认)"] <--> API["FastAPI 控制面\n(REST + SSE + 乐观并发 409)"]
    API <--> DB[("SQLite 状态机\n素材/转录版本/不可变方案/锁/事件")]
    DB <--> W["双池并发 Worker (POSIX 文件锁)"]
    W --> CPU["CPU 池 (max=1)\nFFmpeg 预处理 / faster-whisper ASR / MP4+SRT 导出"]
    W --> IO["I/O 池 (max=2)\nBounded Agent Loop (子进程超时隔离)"]
    IO --> RAG["Hybrid RAG 引擎\nBM25 + BGE-small RRF + BGE-reranker"]
    IO --> PRUNE["上下文裁剪与幂等缓存\n跨轮去重 / 分组折叠 / 审计无损"]
    IO --> VALID["确定性校验器\n引用白名单 / 边界 / 锁保护 / 硬时长"]
    VALID --> DB
```

---

## 快速启动

### 方式 A：Docker Compose 一键启动（推荐）

```bash
cp .env.example .env   # 如需运行 Agent，填入 DEEPSEEK_API_KEY
docker compose up --build
```

启动后访问工作台 `http://127.0.0.1:8765/` 或交互接口文档 `http://127.0.0.1:8765/docs`。

### 方式 B：本地虚拟环境开发运行

环境要求：Python 3.11+（已在 macOS Apple Silicon / Python 3.13 / FFmpeg 9.0.2 验证）、PATH 中可用 `ffmpeg`/`ffprobe`。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.lock.txt
.venv/bin/python -m pip install --no-deps -e .

# 可选：预下载本地向量与重排模型（离线加载，不自动联网下载）
.venv/bin/python -m video_agent.semantic --download
.venv/bin/python -m video_agent.rerank --download

# 统一前台启动 API 与双池并发 Worker
.venv/bin/python scripts/dev.py

# 只读健康与环境诊断
.venv/bin/python scripts/dev.py doctor
```

---

## 测试与评测复现

```bash
# 运行全套自动化测试（108 项）
.venv/bin/python -m pytest -q

# 复现冻结集五路检索对照
.venv/bin/python scripts/evaluate_retrieval.py \
  --dataset evals/multisource_v1/dataset.json \
  --corpus-mode frozen \
  --methods keyword bm25 semantic hybrid hybrid_rerank \
  --output evals/results/my_hybrid_run

# 复现历史轨迹上下文裁剪离线重放
.venv/bin/python scripts/measure_context_pruning.py \
  --output evals/results/my_pruning_run

# 本地干净空库端到端冒烟
.venv/bin/python scripts/smoke_local.py --output .tmp_check/my-smoke
```

---

## 核心 API 速览

| 模块 | 接口 | 说明 |
|---|---|---|
| 项目与素材 | `POST /projects` / `POST /projects/{id}/videos` | 创建项目、流式校验并导入视频 |
| 本地转录与纠错 | `POST /videos/{id}/transcriptions` / `POST /videos/{id}/transcript/revisions` | 本地 faster-whisper 转录、版本化文字纠错 |
| Hybrid 检索 | `POST /projects/{id}/search` | 支持 `keyword` / `bm25` / `semantic` / `hybrid` / `hybrid_rerank` |
| 方案版本与锁 | `POST /projects/{id}/plans` / `POST /plans/{id}/locks` / `GET /plans/{id}/diff` | 不可变版本、乐观并发 `409`、片段程序锁、差异对比 |
| Agent 与流式 | `POST /projects/{id}/agent-runs` / `GET /agent-runs/{id}/stream` | 提交规划/修改任务、SSE 实时追踪推理与工具轨迹 |
| 确认与导出 | `POST /plans/{id}/versions/{v}/confirm` / `.../exports` | 逐版本审看确认、SHA-256 复验、FFmpeg 转码拼接与 SRT 映射 |
| 任务治理 | `POST /tasks/{id}/cancel` / `POST /agent-runs/{id}/cancel` / `POST /exports/{id}/cancel` | 取消排队中的媒体、Agent 或导出任务 |

---

## 配置说明

素材处理配置来自进程环境；Agent 的 `DEEPSEEK_*` 配置额外读取项目根目录 `.env`（进程环境优先，`.env` 已被 Git 忽略）。

| 环境变量 | 默认值 | 用途 |
|---|---|---|
| `VIDEO_AGENT_DATA_DIR` | `./data` | 数据、模型与 SQLite 目录（API 与 Worker 须一致） |
| `VIDEO_AGENT_MAX_UPLOAD_MB` | `512` | 单文件上传大小上限 |
| `VIDEO_AGENT_MEDIA_TIMEOUT` | `300` | FFmpeg/ffprobe 单次调用超时秒数 |
| `DEEPSEEK_API_KEY` | 无 | DeepSeek 或 OpenAI 兼容模型接口密钥（仅触发 Agent 时调用） |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | 模型服务基地址 |
| `DEEPSEEK_MODEL` | `deepseek-v4-pro` | 模型名称 |

---

## 当前边界与延伸文档

本项目为单用户工程原型与评测实验平台，刻意保持边界透明：
- 冻结检索数据集的标签为 AI 草稿标注、样本量有限，用于迭代对照而非宣称大规模通用泛化；
- 上下文裁剪重放数据来自历史轨迹离线重放，未重复发起付费在线生成；
- 当前导出为统一规格 MP4 + 外挂 SRT，尚未包含前端拖拽时间轴、多用户鉴权或公网限流。

更多架构设计、演示脚本、验收与实验记录：
- [架构与技术讲解](docs/交付/架构与技术讲解.md)
- [三分钟演示脚本](docs/交付/三分钟演示脚本.md)
- [保留素材首轮评测](docs/保留素材首轮评测.md)
- [可复现检索评测说明](evals/README.md)
- [项目协作日志](PROJECT_LOG.md)

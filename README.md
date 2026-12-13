# RepoEvidence

RepoEvidence 是面向 GitHub Issue 的可追溯源码调查 Agent。输入公开仓库、固定 Commit 和 Issue 后，系统结合代码检索与原生 Python Agent Loop 调查源码，独立校验文件、符号、行号和引用文本，输出报告及执行轨迹。调查全程只读：不执行目标仓库代码，也不自动修改或修复源码。

![RepoEvidence 中文调查工作台的真实运行截图](docs/images/workbench.png)

## 核心实现

**Hybrid Code RAG。** Python 文件按 AST 结构切分，代码标识符按命名习惯分词；`bm25s` 负责关键词检索。本地 `Qwen/Qwen3-Embedding-0.6B` 将查询与代码块编码为向量，NumPy 持久化矩阵并进行精确余弦相似度检索。Hybrid 模式用 RRF 融合两路排名，可对有限候选使用 Cross-Encoder 重排序。可配置的 Initial Retrieval 在调查开始前提供代码线索；Agent 仍可自行调用 `retrieve_code` 重新查询。Dense 或 Rerank 不可用时，运行记录实际降级结果。默认使用 BM25，Rerank 默认关闭。

**原生 Agent Runtime。** 基于 [Green-Agent](https://github.com/w512/Green-Agent) 的 Loop、Provider 和 Session 二次开发，通过 OpenAI-compatible Function Calling 在多轮模型决策、工具调用、Tool Result 回填之间循环。固定注册 `glob`、`grep`、`read`、`find_symbol`、`read_symbol`、`retrieve_code` 六个只读工具，并限制步骤、模型请求、重复调用和运行时间；工具错误与取消状态进入 Trace。最终报告由独立的 Evidence Validator 对固定版本源码逐条校验。

**可复用的调查工作区。** Git Snapshot 固定完整 Commit，Manifest 限定可读取文件。相同仓库与 Commit 可复用经校验的 Snapshot、Chunk、完整 BM25 索引和匹配配置的 Dense 索引。FastAPI、单进程 JobManager 与 SSE 提供后台调查和可重放事件；React 工作台管理 SQLite 工作区及调查记录。每次 Agent Run 拥有独立参数、Trace 和报告；重新调查失败时保留上一次成功报告。报告支持 Markdown、JSON 下载。

## 架构

```mermaid
flowchart LR
    UI[React 工作台] --> API[FastAPI / JobManager]
    CLI[CLI] --> SERVICE[InvestigationService]
    API --> SERVICE
    SERVICE --> SNAP[固定 Commit 的 Git Snapshot]
    SNAP --> MAN[Manifest 授权文件]
    MAN --> CHUNK[Python AST / 有界文本切分]
    CHUNK --> BM[BM25 索引]
    CHUNK --> DE[可选本地 Embedding / NumPy 索引]
    BM --> RET[检索入口]
    DE --> RET
    RET -->|BM25 或 Dense| RERANK[可选 Cross-Encoder]
    RET -->|Hybrid| RRF[RRF 双路排名融合]
    RRF --> RERANK
    RERANK --> INIT[可选 Initial Retrieval]
    INIT --> LOOP[原生 Agent Loop]
    SERVICE -->|关闭初始召回| LOOP
    LOOP --> LLM[LLM 决策]
    LLM --> FC[Function Calling]
    FC --> TOOLS[只读 Tool Registry]
    TOOLS --> RESULT[Tool Result 回填]
    RESULT --> LLM
    TOOLS -. retrieve_code .-> RET
    LOOP --> VAL[Evidence Validator]
    VAL --> REPORT[JSON / Markdown 报告与源码证据]
    SERVICE --> SSE[SSE / Trace]
    SSE --> UI
    REPORT --> UI
```

BM25、Dense、Hybrid 是可选检索模式；只有 Hybrid 经过 RRF。Initial Retrieval 和 Rerank 分别开关，不替代 Agent 的自主工具调用。SQLite 只保存工作区、调查记录及 Run 关联等业务元数据；Snapshot、Manifest、索引、模型权重、Trace 和报告保存在文件系统及 Compose 专用卷中。已验证引用证明其源码位置和文本匹配，不等于根因分析已经得到证明。

## 已测效果

### 固定案例的代码定位

五个 SWE-bench Lite 开发集 pre-fix 案例（sqlfluff、marshmallow、pvlib、pydicom、pyvista）的文件级结果：

| 方法 | File Hit@1 | File Hit@5 | File Recall@5 | MRR |
|---|---:|---:|---:|---:|
| 单关键词 grep | 0.00 | 0.00 | 0.00 | 0.015 |
| AST Chunk + BM25 | 0.80 | 1.00 | 1.00 | 0.900 |

Hit@K 表示前 K 个**不同文件**中是否至少命中一个标注文件；Recall@K 是命中的标注文件数除以全部标注文件数；MRR 是第一个命中文件排名倒数的平均值。这五例各只有一个已存标注文件，Hit@K 与 Recall@K 因而数值相同。标注尚未在本轮重新对照上游 gold patch 复核；这组小样本只用于回归，不代表任意 Issue 的定位准确率。

### 单仓库的本地模型消融

对一个 marshmallow 固定案例、同一 pre-fix Commit 和授权代码块，实际运行了本地 Embedding 与 Cross-Encoder。下表为相关文件的排名，**不是五例汇总**：

| 检索方式 | 英文查询排名 | 中文查询排名 |
|---|---:|---:|
| AST + BM25 | 1 | 1 |
| AST + Dense | 1 | 1 |
| BM25 + Dense + RRF | 1 | 1 |
| Hybrid + MiniLM Rerank | 2 | 1 |

英文查询中 Rerank 将相关文件从第 1 位降至第 2 位，因此默认关闭。单例结果不能证明 Hybrid 普遍优于 BM25，也不能证明跨语言泛化。

同一案例的首次准备包含 Snapshot 获取约 **3.80 秒**、Dense 索引构建及查询阶段约 **484.63 秒**，整次离线评测约 **491.26 秒**；热缓存下 Snapshot 校验约 **0.0069 秒**、BM25 阶段约 **0.030 秒**、Dense 阶段（含模型加载与查询）约 **4.36 秒**，整次评测约 **7.01 秒**。这些是检索评测的准备与查询耗时，**不是 Agent 端到端加速数据**。模型在 Docker CPU 上运行，输出 1024 维向量；首次编码对内存和时间有明显要求。

### 真实 Agent 调查

以下数字从本机持久化的真实 `report.json` 与 `trace.jsonl` 核对。两次运行都启用了 Initial Retrieval，并分别返回 5 个候选；没有为整理 README 再次调用模型。

| Issue / Run | 实际检索模式 | Agent 步骤 / 模型请求 / 工具调用 | 工具错误 | 有效 / 被拒绝引用 | 总耗时 |
|---|---|---:|---:|---:|---:|
| marshmallow #1357 · `20261213T090957Z-48d4d03a84` | Hybrid | 13 / 13 / 25 | 0 | 10 / 1 | 9 分 10 秒 |
| pydicom 调查 · `20261213T094532Z-21db34c46e` | BM25 | 13 / 13 / 24 | 0 | 6 / 1 | 1 分 02 秒 |

pydicom 这次成功 Run 使用**粘贴描述**，其报告没有 Issue URL；下方给出的 #1693 链接是复现入口，不能把该 Run 记作已验证的 pydicom URL 输入调查。两份报告状态均为 `completed`。源码引用通过校验的数量不代表根因结论的正确率。评测过程、逐例排名与限制见 [检索评测说明](docs/retrieval-evaluation.md)。

本地离线自动化检查：Python `109 passed、1 skipped、1 deselected`；前端 `16 passed`；Ruff、TypeScript 检查和 Vite 构建通过。跳过项与在线模型调用不计入通过数。

## 快速启动

需要 Git、Docker Desktop / Docker Compose，以及支持 OpenAI-compatible Chat Completions Tool Calling 的自有模型服务。仓库尚未配置 Git remote；发布后将命令中的 `USERNAME` 替换为实际 GitHub 用户名。

```powershell
git clone https://github.com/USERNAME/RepoEvidence.git
cd RepoEvidence
Copy-Item env.docker.example env.docker
```

在本机编辑 `env.docker`，填写 `REPOEVIDENCE_API_KEY`、`REPOEVIDENCE_BASE_URL`、`REPOEVIDENCE_MODEL`。`GITHUB_TOKEN` 可选，用于提高 GitHub API 的可用额度；不要提交或在终端回显凭据。Compose 通过 `env_file` 将配置注入 backend，前端不接收模型密钥。

**BM25 轻量模式**不需要下载本地检索模型：

```powershell
$env:REPOEVIDENCE_INSTALL_HYBRID = 'false'
docker compose config --quiet
docker compose up -d --build
```

**Dense / Hybrid 模式**需要包含 CPU PyTorch 的后端镜像和显式准备的本地权重。首次下载模型会占用约 GB 级磁盘；普通调查不会隐式下载模型。

```powershell
$env:REPOEVIDENCE_INSTALL_HYBRID = 'true'
docker compose up -d --build
docker compose run --rm --no-deps backend python scripts/prepare_retrieval_models.py --cache-root /data/models
```

只有计划使用 Rerank 时才在模型准备命令后加 `--reranker`。打开 **http://localhost:8002**，在高级参数中选择 BM25、Dense 或 Hybrid，并按需开启 Initial Retrieval。Compose 仅把前端发布到 `127.0.0.1:8002`；后端 8000 仅在内部网络使用。日常启动运行 `docker compose up -d`，停止运行 `docker compose down`，后者不删除数据卷。不要使用 `down -v`。

六个专用卷分别保存 `/data/snapshots`、`/data/indexes`、`/data/models`、`/data/results`、`/data/logs`、`/data/db`；工作区和报告在容器重建后仍可访问。此前**完整后端镜像构建成功过**，但后续两次从 Dockerfile 重建遇到依赖源下载中断；当前本机运行的是基于完整镜像的报告路由增量修复镜像。新的机器从零构建仍需依赖源正常可用，不能把该增量部署当作一次新的从零构建验收。部署细节见 [Docker 文档](docs/docker.md)。

## 复现调查案例

在工作台中为每个仓库创建工作区，再输入对应的 40 位 pre-fix Commit 和 Issue。可设置最大调查轮次、格式纠正次数及模型请求上限；这些限制会影响费用和最终报告状态。

| 仓库 | Commit | Issue 输入 | 建议检索设置 |
|---|---|---|---|
| `marshmallow-code/marshmallow` | `b40a0f4e33823e6d0f341f7e8684e359a99060d1` | [Issue #1357](https://github.com/marshmallow-code/marshmallow/issues/1357) | Hybrid + Initial Retrieval，Rerank 关闭 |
| `pydicom/pydicom` | `f8cf45b6c121e5a4bf4a43f71aba3bc64af3db9c` | [原始 Issue #1693](https://github.com/pydicom/pydicom/issues/1693) 或粘贴描述 | BM25 + Initial Retrieval，Rerank 关闭 |

首次 Dense 编码可能持续数分钟；相同公开仓库、完整 Commit 和兼容的检索配置会复用已准备的源码与索引。重新调查产生独立 Run，旧成功报告在新尝试失败时保留。

## 目录与文档

```text
src/repoevidence/
  vendor/green_agent/  原生 Agent Loop 的上游衍生代码
  agent/               六个只读工具的注册与执行入口
  services/            Snapshot、Manifest、AST、检索、调查、证据与报告
  api/                 FastAPI、JobManager、工作区和 SSE
web/                   React / Vite 中文工作台与 Nginx
scripts/               模型准备与检索评测
evaluation/            固定案例及 Issue 文本；运行结果被 Git 忽略
docs/                  架构、API、部署、评测和学习文档
```

- [总体架构](docs/architecture.md) · [检索架构](docs/retrieval-architecture.md) · [评测说明](docs/retrieval-evaluation.md)
- [API](docs/api.md) · [Docker 部署](docs/docker.md) · [源码学习指南](docs/learning-guide.md)

本地开发可使用 Python 3.12+、`pip install -e ".[dev,web]"`、`python -m pytest -q` 与 `python -m ruff check .`；前端在 `web/` 中使用 `npm ci`、`npm test`、`npm run typecheck`、`npm run build`。CI 执行离线检查，不自动下载大型检索模型或调用收费 LLM。

## 限制与归属

这是本地单用户项目，未提供公网认证。结构化导航主要针对 Python AST；其他文件使用有界文本切分。CPU 上首次向量编码成本高，混合检索仅有小样本离线评测，Rerank 可能降低排名。报告需要人工复核；系统不运行目标仓库测试、不复现运行时 Bug、不自动修复。软删除不会回收底层 Snapshot、索引和报告文件。

Agent Runtime 选择性衍生自 [Green-Agent](https://github.com/w512/Green-Agent)，保留其 [MIT 许可与版权声明](src/repoevidence/vendor/green_agent/LICENSE)及[上游归属](src/repoevidence/vendor/green_agent/UPSTREAM.md)。`bm25s`、Sentence Transformers、Qwen Embedding、MiniLM Reranker、NumPy 与评测数据来源见[第三方声明](THIRD_PARTY_NOTICES.md)和[评测说明](docs/retrieval-evaluation.md)。模型权重和第三方仓库源码不随本仓库发布。

**发布前待定：**项目根目录目前没有 RepoEvidence 自身的 `LICENSE`。上游 Green-Agent 的 MIT 许可只覆盖其上游代码；公开发布前应由项目作者确定 RepoEvidence 原创部分的授权方式并补齐许可证文件。

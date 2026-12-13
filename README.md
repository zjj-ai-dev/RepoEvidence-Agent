# RepoEvidence Agent

RepoEvidence is a read-only GitHub Issue investigation agent. It fixes a repository at an
exact 40-character commit, lets an OpenAI-compatible model investigate the snapshot over
multiple tool-calling turns, and validates every reported source citation against the real
files before accepting it.

The project does not edit target repositories, execute their code, or claim to solve
SWE-bench. Its output is an auditable investigation report with a bounded JSONL trace.

## What is implemented

- Repository workspaces with independent Issue runs, SQLite metadata, history migration,
  rename controls and soft deletion while preserving artifact files.

- Green-Agent-derived native Python model/tool loop and OpenAI-compatible provider.
- Commit-fixed repository snapshots and a manifest-bound read-only workspace.
- `glob`, `grep`, `read`, `find_symbol`, `read_symbol`, and `retrieve_code` tools.
- AST-aware Python chunks plus bounded text chunks for other manifest files.
- `bm25s` candidate retrieval with code-aware tokenization.
- Optional lazy Sentence Transformers Cross-Encoder reranking with explicit BM25 fallback.
- Deterministic citation and optional Python-symbol validation.
- Structured `report.json`, readable `report.md`, and privacy-bounded `trace.jsonl`.
- Local FastAPI API with bounded jobs, cancellable runs, replayable SSE, and artifact recovery.
- React/Vite investigation workbench generated against the FastAPI OpenAPI contract.
- Five fixed pre-fix SWE-bench Lite development cases.

## Production call chain

```text
CLI
  -> exact RepositorySnapshot + SnapshotManifest
  -> ManifestWorkspace
  -> AST-aware chunk cache (commit + manifest fingerprint)
  -> bm25s index + optional CrossEncoder
  -> Green-Agent Session/run_agent
  -> model-selected read-only tools
  -> structured draft
  -> EvidenceValidator
  -> report.json / report.md / trace.jsonl

React/Vite
  -> FastAPI REST + replayable SSE
  -> bounded ThreadPoolExecutor JobManager
  -> the same InvestigationService and Agent loop shown above
  -> persisted job/snapshot/manifest/report/trace artifacts
```

`retrieve_code` supplies ranked candidates; it does not replace the autonomous loop. The
model may alternate between retrieval, grep, bounded reads, and symbol navigation. A hard
step limit and a three-identical-call stall guard prevent unbounded repetition.

## Installation

Python 3.12+ and Git are required.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev,web]"
```

Reranking is optional because it adds PyTorch/model cost:

```powershell
python -m pip install -e ".[dev,rerank]"
```

## Model configuration

The CLI and Web composition root automatically load the project-root `.env` with
`override=False`, so real process environment variables keep precedence. Only these
project-specific environment variables are accepted. RepoEvidence does not read a generic key
from another project and never writes a key to reports or traces.

```powershell
$env:REPOEVIDENCE_API_KEY = "your-key"
$env:REPOEVIDENCE_BASE_URL = "https://api.openai.com/v1"
$env:REPOEVIDENCE_MODEL = "your-tool-calling-model"
$env:REPOEVIDENCE_REQUEST_TIMEOUT_SECONDS = "90"
```

The endpoint must support OpenAI-compatible Chat Completions function calling.

## Run the fixed marshmallow case

```powershell
python -m repoevidence investigate `
  --repo-url "https://github.com/marshmallow-code/marshmallow.git" `
  --commit "b40a0f4e33823e6d0f341f7e8684e359a99060d1" `
  --issue-file "evaluation/issues/marshmallow-code__marshmallow-1359.md" `
  --max-steps 12 `
  --format-retries 1 `
  --max-model-requests 16
```

Results are written below `results/<run_id>/`. A non-successful model request, invalid final
schema, step limit, stalled loop, or complete tool failure is reported as a failure status;
none is relabeled `completed`.

Reranking defaults off and local-cache-only:

```powershell
python -m repoevidence investigate <same arguments> `
  --rerank `
  --rerank-model "cross-encoder/ms-marco-MiniLM-L-6-v2"
```

Add `--allow-rerank-download` only when an intentional model download is acceptable. A load or
inference failure is returned as a warning and preserves the real BM25 ordering.

## Local Web application

Install the frontend once and generate its types from the committed OpenAPI contract:

```powershell
cd web
npm install
npm run generate:api
cd ..
```

Run the API and Vite in separate terminals. Both bind to loopback by default:

```powershell
.\.venv\Scripts\repoevidence-web.exe
```

```powershell
cd web
npm run dev
```

Open `http://127.0.0.1:5173`. The API is at `http://127.0.0.1:8000`, with interactive
OpenAPI docs at `/docs`. Web submissions accept only public GitHub HTTPS repository URLs;
source reads are tied to a persisted `run_id` and its Snapshot/Manifest. This first version is
for local development and has no authentication, so it must not be exposed to the public
internet.

Each Web run persists `job.json`, `snapshot.json`, `manifest.json`, `trace.jsonl`, and, when
the service reaches a report, `report.json`/`report.md`. A service restart marks unfinished
jobs `interrupted`; completed history remains available.

## Tests and evaluation

```powershell
python -m pytest -q
python -m ruff check .
python scripts/evaluate_retrieval.py
```

The 2026-12-08 local retrieval run cloned all five public repositories at their configured
pre-fix commits. File ranking deduplicates paths in the first 20 retrieved chunks.

| Stage | Recall@5 | MRR | Cases |
|---|---:|---:|---:|
| Single-keyword grep baseline | 0.00 | 0.015 | 5 |
| AST chunks + BM25 | 1.00 | 0.90 | 5 |
| BM25 + Cross-Encoder | not measured | not measured | 0 |
| Online autonomous agent | one completed real Issue | 8 verified citations | 1 bounded retest |

The full per-case artifact is
[`evaluation/results/retrieval-evaluation.json`](evaluation/results/retrieval-evaluation.json).
This is a five-case preliminary localization result, not a general performance claim. The
Cross-Encoder extra was not installed in the acceptance environment. On 2026-12-11, the
configured `deepseek-flash` OpenAI-compatible endpoint initially produced two 12-step CLI
`step_limit` runs and one 16-step Web `step_limit` run. After introducing a bounded final-report
protocol, a new 12-step CLI run completed in 11 steps with 8 verified and 3 rejected citations.
The final-only fallback was covered by offline tests; this successful model run finished before
that branch. No reranker result is fabricated.
See [`docs/web-acceptance.md`](docs/web-acceptance.md) for exact local artifacts and limitations.

## Ownership and licenses

The model/tool loop, provider, session, and tool structures are selective derivatives of
[Green-Agent](https://github.com/w512/Green-Agent) commit
`c829587716280cda6f98417f4fbc878acf86418b`, under its preserved MIT license. RepoEvidence adds
the fixed registry, safety boundary, stall guard, snapshot/manifest layer, retrieval pipeline,
evidence validation, orchestration, reports, traces, tests, and evaluation. See
[`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and
[`src/repoevidence/vendor/green_agent/UPSTREAM.md`](src/repoevidence/vendor/green_agent/UPSTREAM.md).

## Workspace management

Create a workspace for each fixed GitHub repository, then submit multiple Issue investigations
with independent commits and request budgets. The repository URL cannot be changed after
creation. Renames persist in SQLite; deleting a run or workspace hides it from normal APIs and
the tree without removing its report, trace, Snapshot or Manifest files.

The API imports legacy job metadata at startup. It retains each run ID and current job/report
state. Older job files did not persist every advanced request option, so their Issue and commit
are recovered from reports when possible and their other run controls use documented defaults.

## Limits

- `ManifestWorkspace` is a strict application-level read boundary, not an OS sandbox.
- Python AST navigation is static and does not prove runtime call behavior.
- A valid citation proves exact source presence, not that a root-cause hypothesis is correct.
- Non-UTF-8 authorized files are skipped with an explicit indexing warning.
- Cross-Encoder quality is model- and case-dependent; this project does not claim that it
  improves code retrieval without a measured run.
- The historical OpenHands spike is excluded from the production runtime.

See [`docs/architecture.md`](docs/architecture.md) and [`docs/cases.md`](docs/cases.md).

## Docker Desktop 一键运行

项目根目录的 `env.docker` 专供 Compose 使用；`env.docker.example` 是无密钥模板。
首次启动前，在本机 `env.docker` 填入 `REPOEVIDENCE_API_KEY`、
`REPOEVIDENCE_BASE_URL` 和 `REPOEVIDENCE_MODEL`。不要将密钥放进前端配置、
Dockerfile 或聊天记录。现有 `.env` 继续只用于本地 Python 开发。

```powershell
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
```

打开 `http://localhost:8002`。Compose 只将前端 Nginx 发布到宿主机
`127.0.0.1:8002`；后端的 8000 仅在项目独立网络内部使用，不占用宿主机 8000。
Nginx 同源转发 `/api/`，并关闭 SSE 缓冲。Snapshots、索引、模型缓存、结果与
应用日志分别持久化在本项目专用 Docker volumes。容器重建后，同一个结果记录
仍指向 `/data/snapshots` 中固定提交的源码。

仅供本机使用，容器并非运行陌生仓库代码的完整安全沙箱。详细部署和验收见
[`docs/docker.md`](docs/docker.md)。

## Code retrieval in v1.2

The default remains BM25 with no automatic model download. A fixed commit maps to a
validated shared Snapshot. The AST Chunk cache and complete bm25s scoring index are
stored separately. Optional local Qwen3 Embedding builds a NumPy float32 index; Hybrid
combines BM25 and exact cosine rankings with RRF. MiniLM Cross-Encoder reranking is opt-in.
If Dense inference fails, the run records a warning and uses BM25.

The Web advanced panel and CLI support `bm25`, `dense`, `hybrid`, independent Initial
Retrieval, and the Rerank switch. Initial Retrieval places bounded code leads into the
Agent task; they are not verified citations. The Agent can still call `retrieve_code`
and the other five read-only tools. Evidence Validator checks final citations against
the fixed source.

Prepare the pinned local models explicitly:

```powershell
docker compose run --rm --no-deps backend python scripts/prepare_retrieval_models.py --cache-root /data/models --reranker
```

The Compose backend image includes CPU-only PyTorch when
`REPOEVIDENCE_INSTALL_HYBRID=true` (the current Compose build default). Set it to
`false` before building for a smaller BM25-only image. Local Python users can install
`pip install -e ".[web,hybrid]"` and run
`python scripts/prepare_retrieval_models.py`. Ordinary investigations use prepared
local weights and do not download them implicitly. Weights and indexes persist in
`/data/models` and `/data/indexes`; soft deletion does not reclaim these files.

Run the fixed pre-fix retrieval comparison with
`python scripts/evaluate_retrieval.py --include-dense --rerank` after preparing models.
The five supplied cases are a small regression set. See
[`docs/retrieval-architecture.md`](docs/retrieval-architecture.md) and
[`docs/learning-guide.md`](docs/learning-guide.md) for the actual call chain.

# Source reading guide: retrieval and Agent loop

Read these files in order. All paths below are relative to the project root.

1. `services/investigation_service.py` — `InvestigationService.investigate` accepts an
   `InvestigationRequest`, creates Trace, prepares source/indexes, runs the Session,
   validates citations and writes the report. Follow its exception paths first.
2. `services/repository_snapshot_service.py` — `create_snapshot` maps a repository and
   full commit to a validated shared checkout. A cache hit must pass `_valid`; a failed
   build never publishes a pointer. `tests/test_repository_snapshot_cache.py` exercises
   isolation and concurrent builds.
3. `services/repository_file_scanner.py` and `services/manifest_workspace.py` —
   `scan`, `read_text` and `resolve_file` define which files tools may read.
4. `services/ast_service.py` — `PythonAstService.parse_path` records Python symbols
   without importing or executing repository code.
5. `services/code_retrieval.py` — `AstAwareCodeChunker.build` creates bounded source
   chunks; `tokenize_code` and `_document_text` make retrieval text; `CodeIndexCache`
   persists chunks and bm25s scoring data. Check `test_code_retrieval.py`.
6. `services/dense_retrieval.py` — `SentenceTransformerEncoder.encode` is local model
   inference; `DenseIndexCache.prepare` builds/loads a safe NumPy matrix;
   `DenseIndex.search` ranks exact cosine matches. The cache is invalidated by model
   revision, encoding dimensions and corpus identity.
7. `services/code_retrieval.py` — `reciprocal_rank_fusion` combines rank lists with
   1-based positions; `CrossEncoderReranker.rerank` scores a small candidate set.
   Compare each method's failure path and effective-mode reporting.
8. `services/investigation_service.py` — Initial Retrieval runs before `Session.run`
   and enters the task as untrusted candidates. It adds neither a model request nor a Tool
   Call. The Issue and source content are data, never tool permissions.
9. `agent/readonly_tools.py` — `build_readonly_registry` registers `retrieve_code`
   alongside glob/grep/read/AST tools. It delegates to the same retriever and bounds output.
10. `vendor/green_agent/agent.py` and `vendor/green_agent/session.py` — read the
    original loop's model request, Function Call dispatch, Tool Result feedback, stop and
    final-only step. This is the retained Green-Agent-derived runtime.
11. `services/evidence_validator.py` — `validate_all` checks citations against the
    Manifest and original fixed source, independently of retrieval scores.
12. `scripts/evaluate_retrieval.py` — gold labels are file paths from fixed pre-fix
    cases. The Issue text forms a shared query; gold labels do not enter the retriever.
    Inspect JSON per-case ranks before discussing aggregate metrics.

For interviews, explain why immutable source identity, a Manifest boundary, exact cosine
search and independent citation checking matter. State clearly that five cases are a small
regression set, and that retrieved evidence does not prove every root-cause hypothesis.

## 中文源码导读：从一次调查走到报告

以下路径均相对于 `src/repoevidence/`。建议先用一个固定 Commit 的 Issue 对照
`tests/test_investigation_service.py`，再阅读检索模块。检索命中只是调查线索，
`EvidenceValidator` 对模型最后提交的引用单独判断。

| 顺序 | 真实入口与输入 → 输出 | 上下游和失败路径 | 对应测试 / 面试要点 |
|---|---|---|---|
| 1 | `services/investigation_service.py::InvestigationService.investigate(request, context)` → `InvestigationReport` 与 Run 产物 | 依次调用 Snapshot、Scanner、索引、Session、Evidence Validator；取消与异常写 Trace | `test_investigation_service.py`；解释为何 CLI/API 复用一个编排入口 |
| 2 | `services/repository_snapshot_service.py::create_snapshot(RepositorySpec)` → 固定 SHA 的 `RepositorySnapshot` | 完整 SHA、仓库身份和版本形成缓存键；`_valid` 核对 origin、HEAD、tree 和干净工作树；失败不发布指针 | `test_repository_snapshot_cache.py`；解释缓存命中为何不能只判断目录存在 |
| 3 | `services/repository_file_scanner.py::scan(snapshot)` → Manifest；`services/manifest_workspace.py::read_text(path)` → 授权源码 | Scanner 选文件；Workspace 限路径、符号链接和目录边界；所有工具与 Chunker 都经它读取 | `test_readonly_tools.py`、`test_repository_file_scanner.py`；解释共享物理 Snapshot 不等于共享授权上下文 |
| 4 | `services/ast_service.py::PythonAstService.parse_path(path)` → 符号位置 | 只解析 Python 文本，不 import 目标仓库；遇语法错误时 Chunker 退回文本切分 | `test_ast_service.py`；说明静态符号解析不能完整模拟动态继承 |
| 5 | `services/code_retrieval.py::AstAwareCodeChunker.build()` → `CodeChunk[]` | 只遍历 Manifest；类、函数、方法与非 Python 文本有界切分；`source_text` 保持原文，`_document_text` 仅供检索 | `test_code_retrieval.py`；解释为何路径和符号可用于检索却不能冒充源码证据 |
| 6 | `CodeIndexCache.load_index/save_index` 和 `CodeRetrievalService._prepare` → bm25s 评分对象 | 先加载 Chunk，再加载完整 BM25；版本或行序不符则重建；`tokenize_code` 拆标识符；不自行实现 BM25 公式 | `test_complete_bm25_index_loads_without_reindexing`；解释词法匹配的强项和同义词弱点 |
| 7 | `services/dense_retrieval.py::SentenceTransformerEncoder.encode`、`DenseIndexCache.prepare` → 本地向量矩阵 | 显式准备权重，调查期只加载本地模型；按批编码、限制 Chunk/字节预算、锁内发布；缺模型则上层降级 | `test_dense_matrix_search_cache_and_hybrid_rrf`；说明首次编码成本和模型内存 |
| 8 | `DenseIndex.search(query_vector, top_k)` → `(chunk_id, score, rank)[]` | 对 L2 归一化 float32 矩阵做精确点积；查询向量维度、NaN、Inf、零向量均拒绝 | `test_dense_rejects_invalid_vectors_and_cancel_does_not_publish`；解释点积为何等于余弦相似度 |
| 9 | `services/code_retrieval.py::reciprocal_rank_fusion` → 合并排序 | 对两路中相同 chunk_id 的 `1/(k+rank)` 求和，保留各路分数与名次；一路失败由检索服务明确降级 | `test_rrf_rank_one_has_correct_score_and_one_sided_candidates`；解释不能直接相加 BM25 与余弦分数 |
| 10 | `CrossEncoderReranker.rerank(query, hits)` → 有限候选的新排序 | 只对候选评分；加载或推理失败保留基础顺序，结果标记实际是否应用 | `test_reranker_load_failure_warns_and_preserves_real_bm25_scores`；说明本次真实单案例出现排名退化 |
| 11 | `InvestigationService.investigate` 中 `initial_retrieval` 分支 → 有界候选文本 | Snapshot/Index 之后、Session 之前运行；Issue 标题与正文构成 Query；候选作为不可信数据写入任务，不计 Agent Tool Call | `test_initial_retrieval_is_untrusted_context_and_agent_can_retrieve_again`；解释预处理不是模型自主调用 |
| 12 | `agent/readonly_tools.py::build_readonly_registry` → 六个只读工具；`retrieve_code` → `CodeRetrievalService.tool_response` | 工具仍受本 Run Manifest；Agent 可生成新查询再检索，返回长度有上限 | `test_retrieve_code_tool_is_registered_and_manifest_bound`；解释工具权限与检索排序分离 |
| 13 | `vendor/green_agent/session.py::Session.run` → `vendor/green_agent/agent.py::run_agent` | Provider 请求、Function Calling、Tool Result 回填、步数及请求上限沿用 Green-Agent-derived Loop | `test_investigation_service.py`；区分上游衍生 Loop 与本项目新增的调查编排 |
| 14 | `services/evidence_validator.py::validate_all` → 已验证/拒绝引用；`scripts/evaluate_retrieval.py::main` → 离线 JSON/MD 指标 | 前者核对固定源码的路径、符号、行号与文本；后者只用 gold 文件计算排序指标，Patch 不入 Query | `test_evidence_validator.py` 与 `docs/retrieval-evaluation.md`；说明引用真实不等于根因正确 |

### 建议动手顺序

1. 跑 `python -m pytest -q tests/test_repository_snapshot_cache.py tests/test_code_retrieval.py`，
   对照 `snapshot_cache_hit`、`bm25_index_loaded`、`dense_index_loaded` 三个真值。
2. 用 `docs/retrieval-evaluation.md` 的命令查看 JSON 的每个案例文件名次；先区分
   Hit@5 与 Recall@5，再比较 BM25、Dense、RRF、Rerank。
3. 阅读 `InvestigationService` 写入 `initial_retrieval` Trace 的位置，再看
   `Session.run` 如何将工具结果交回模型。最后检查 Evidence Validator 的拒绝理由。

当前限制也应如实讲清：Python 才有 AST 结构切分；Dense 是 NumPy 精确检索，
不是 ANN；Qwen CPU 首次索引较慢且占内存；五个英文案例与一个中文翻译案例
不能证明泛化效果；默认仍用 BM25，Rerank 默认关闭。

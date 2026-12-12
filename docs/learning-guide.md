# Learning and interview guide

## 1. Agent loop

Start at `vendor/green_agent/agent.py::run_agent()`. `initial_messages()` creates system and
user messages. The provider returns an assistant message; tool calls are parsed, looked up,
approved, executed, serialized, and appended as `role=tool`. The next request receives the
consistent history. A response without calls ends normally. Provider failure, cancellation,
`max_steps`, or three consecutive identical tool calls ends explicitly. `Session.run()` keeps
`AgentError` history and returns a failed `Outcome` rather than declaring success.

Assistant prose alone is insufficient: orchestration still requires schema parsing and
independently validated evidence.

## 2. Tool registry and workspace

`vendor/green_agent/tools.py::Tool` stores JSON Schema and an executor. Upstream Green-Agent can
dynamically load tools; production RepoEvidence deliberately does not use that loader.
`agent/readonly_tools.py::build_readonly_registry()` constructs a fixed registry and asserts its
keys equal `READ_ONLY_TOOL_NAMES`. `ReadOnlyPermissions` also requires object identity.

`ManifestWorkspace.resolve_file()` checks lexical containment, realpath, symlinks, and exact
manifest authorization. It is not an OS sandbox, so no execution primitive is registered.

## 3. Code retrieval

`AstAwareCodeChunker` turns Python module/class/function/method ranges into bounded chunks and
removes direct child-definition ranges from parents. This avoids storing a full class and all of
its methods as duplicate text. Nested qualified names and decorator starts come from
`PythonAstService`; long ranges are split. Non-Python UTF-8 files use bounded text chunks.

`tokenize_code()` keeps complete identifiers and adds snake_case/camelCase components.
`CodeRetrievalService` delegates scoring to `bm25s`, retrieves a bounded candidate set, and may
pass it to a lazy Cross-Encoder. Cache paths include commit SHA and a manifest fingerprint. A
reranker failure is an explicit warning, and the original BM25 scores/order remain real.

## 4. Evidence validation

Evidence models preserve indentation. `EvidenceValidator.validate()` rereads the authorized
file, checks bounds, compares exact text after newline normalization, and checks optional symbol
overlap. The result binds snapshot ID and commit. A matching citation proves source identity,
not causality, reproduction, or a fix.

## 5. Debugging scenarios

- No tool call: inspect the step-1 assistant event and verify model function-calling support.
- Invalid arguments: `run_tool_call()` returns an `ERROR:` observation; the model may recover.
- Repeated exact call: the third consecutive attempt returns `loop_stalled` without execution.
- Step limit: the report status is `step_limit`, never `completed`.
- Manifest exclusion: inspect `SnapshotManifest.skipped_by_reason`; do not bypass the workspace.
- Reranker unavailable: inspect `warnings`; the mode remains `bm25`.
- Invented function or quote: AST navigation or the validator rejects it.
- Model API failure: provider exceptions become `model_error`.

## Suggested five-file reading order

1. `services/investigation_service.py`: orchestration, correction, statuses, evidence gate.
2. `vendor/green_agent/agent.py`: model/tool/history loop, errors, and stall guard.
3. `services/code_retrieval.py`: chunks, tokenization, cache, BM25, reranking.
4. `agent/readonly_tools.py`: schemas, immutable allowlist, output limits.
5. `services/evidence_validator.py`: model claim versus snapshot fact boundary.

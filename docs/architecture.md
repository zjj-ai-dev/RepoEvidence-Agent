# RepoEvidence Agent architecture

## Production flow

1. `repoevidence.cli.main()` and `repoevidence.api.app.create_app()` share the composition root
   in `bootstrap.py`. It loads `.env` without overriding real environment variables and builds
   one Provider/InvestigationService instance per run.
2. `InvestigationService.investigate()` creates a run ID and a bounded trace.
3. `RepositorySnapshotService.create_snapshot()` checks out the exact requested commit.
4. `RepositoryFileScanner.scan()` verifies `HEAD` and produces a file manifest after size,
   content, sensitive-path, and symlink checks.
5. `ManifestWorkspace` binds every later read to the snapshot ID, commit SHA, and exact allowed
   file set.
6. `AstAwareCodeChunker` partitions Python by module/class/function/method ranges. Direct child
   definitions are excluded from parent ranges to avoid class/method duplication. Decorators,
   nested qualified names, and long-range splitting are preserved. Other text uses bounded
   line chunks.
7. `CodeIndexCache` stores chunks beneath the commit SHA and validates a manifest fingerprint.
   `bm25s.BM25` indexes code-aware tokens. The optional lazy `CrossEncoderReranker` only reranks
   the bounded candidate set.
8. `build_readonly_registry()` creates exactly six tools. No repository-local or upstream tool
   directory is dynamically loaded.
9. Vendored Green-Agent `Session.run()` invokes `run_agent()`:
   provider response -> tool call -> object-identity permission check -> execution -> tool
   observation in message history -> next provider turn.
10. The loop stops on a final assistant response, cancellation, provider failure, step limit,
    or three consecutive identical tool calls.
11. The final response is parsed as `AgentInvestigationDraft`; one bounded formatting correction
    is allowed by default.
12. `EvidenceValidator` rereads source lines and checks optional Python-symbol overlap. Failed
    citations never enter `verified_evidence`.
13. `write_report()` creates JSON and Markdown; `TraceRecorder` records model/tool counts,
    attempted logical model calls, durations, stable sequence numbers, statuses, and
    provider-supplied usage without prompts,
    secrets, or full results.

## Web execution flow

```text
React form/history
  -> POST /api/v1/investigations (202 + run_id)
  -> bounded single-process JobManager / ThreadPoolExecutor
  -> shared InvestigationService with external run_id, stop callback, event sink
  -> TraceRecorder JSONL (source of truth)
  -> SSE replay by sequence / Last-Event-ID
  -> report and Manifest-authorized source endpoints
```

Workspace ownership is managed by WorkspaceService and a small sqlite3 database. A stable
investigation record may point to many isolated Agent Runs; each Run retains its own request,
job.json, Trace, report, Snapshot, Manifest and source evidence. Reruns reserve a new Run ID and
promote its report transactionally only after report validation. Failed and cancelled attempts
leave the last successful report visible. On API startup, existing job.json records are imported
idempotently and grouped by normalized GitHub owner/repository while preserving run IDs and all
result artifacts. Unparseable metadata and
unsupported repository URLs are recorded as migration warnings; artifact files remain
untouched. SQLite stores workspace/run names, ownership, original run inputs and soft-delete
timestamps only. job.json remains authoritative for execution status and artifact availability.

Every SQLite operation creates and closes its own connection. Foreign-key checks, WAL and a
10-second busy timeout are enabled. A process-local lock serializes run reservation/submission
against workspace deletion; a refused JobManager submission rolls back its reserved metadata.
On restart, an incomplete reservation without job.json is hidden and recorded as a warning.
The migration importer recognizes existing database rows, including soft-deleted ones, so it
does not recreate deleted records.

The default capacity is one running and eight queued investigations. A 900-second wall-clock
timer requests cooperative cancellation; Provider requests have a 90-second default timeout,
logical Agent turns are bounded, and provider retries/fallbacks share a hard request budget.
Cancellation is observed between repository phases and at every Agent turn. A Git subprocess
already in progress cannot be force-killed by the first version.

`job.json` is updated atomically. On process startup, non-terminal records become
`interrupted`; terminal history is retained. SSE rereads `trace.jsonl`, replays events after a
stable sequence, emits heartbeats, and never treats an in-memory queue as the durable source.

The API accepts public GitHub HTTPS repositories only. It exposes no local-path parameter,
shell, repository execution, or mutation. `/source` reconstructs the exact Snapshot/Manifest,
asserts the snapshot is under the configured root, and applies `ManifestWorkspace` again.

The original Green-Agent-derived loop now reserves its final exploration step for a
tool-free structured report. The same Session/history supplies the observations; format
correction is also tool-free and remains inside the shared logical/model-request budgets.
The model can still finish earlier. The Evidence Validator independently rejects any
incorrect path, line, quote, or symbol.

## Retrieval contracts

Every `CodeChunk` records repository, snapshot ID, commit SHA, relative path, symbol,
qualified name, line range, chunk type, and exact source text. The retrieval document repeats
path/symbol metadata to make identifiers meaningful to lexical search. `tokenize_code()` keeps
full identifiers and adds snake_case and camelCase components.

`retrieve_code(query, top_k=5)` returns path, symbol, line range, bounded source, BM25 score,
optional rerank score, final score, retrieval mode, and commit SHA. `top_k` and total tool output
are hard-capped. A reranker exception adds an explicit warning and returns unchanged BM25 hits.

## Read-only boundary

Tool approval requires both an allowlisted name and the exact `Tool` instance from the immutable
registry. Paths must be relative, traversal-free, manifest-authorized, contained after realpath
resolution, and free of symlink traversal. Glob, grep, chunking, and AST navigation enumerate
the manifest rather than the raw filesystem.

The production registry has no shell, write, edit, patch, delete, fetch, or code-execution tool.
The Git client still runs with the user's OS permissions, so this boundary is not a general
sandbox.

## Source ownership

| Area | Ownership |
|---|---|
| `vendor/green_agent/{agent,llm,session,tools}.py` | Green-Agent-derived, MIT |
| timing/usage events and identical-call stall guard | RepoEvidence modifications to vendored loop |
| snapshots, manifest, read-only registry, AST navigation | RepoEvidence |
| chunks, BM25, optional reranker, cache, `retrieve_code` | RepoEvidence |
| evidence validation, reporting, trace, Issue input, CLI | RepoEvidence |
| OpenHands spike | historical experiment; excluded from production |

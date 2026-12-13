# RepoEvidence local API contract

## Workspace and investigation management

| Method | Path | Success | Purpose |
|---|---|---:|---|
| GET | /api/v1/workspaces | 200 | List active workspaces with visible investigation counts. |
| POST | /api/v1/workspaces | 201 | Create a public GitHub HTTPS repository workspace; same-repository workspaces are allowed. |
| GET | /api/v1/workspaces/{workspace_id} | 200 | Read a workspace and its visible run count. |
| PATCH | /api/v1/workspaces/{workspace_id} | 200 | Rename only the display name; repository URL and ID remain fixed. |
| DELETE | /api/v1/workspaces/{workspace_id} | 200 | Soft-delete the workspace and its runs; reject while any run is active. Artifacts remain on disk. |
| GET | /api/v1/workspaces/{workspace_id}/investigations | 200 | List stable investigation records with latest attempt state and current successful report pointer. |
| POST | /api/v1/workspaces/{workspace_id}/investigations | 202 | Create a stable investigation record and its first independent Agent Run. Issue URL must match the workspace repository. |
| GET | /api/v1/workspaces/{workspace_id}/investigations/{investigation_id} | 200 | Read the record and latest attempt only when it belongs to that workspace. |
| GET | /api/v1/workspaces/{workspace_id}/investigations/{investigation_id}/parameters | 200 | Read the latest saved parameters for this record. |
| POST | /api/v1/workspaces/{workspace_id}/investigations/{investigation_id}/reruns | 202 | Create an isolated new Run for the same record; the record count and ID stay unchanged. |
| GET | /api/v1/investigations/{run_id}/parameters | 200 | Read the exact input saved for one individual Run. |
| PATCH | /api/v1/investigations/{investigation_id} | 200 | Rename a stable record without changing its Issue, Commit, Runs or reports. A legacy Run ID is accepted as an alias. |
| DELETE | /api/v1/investigations/{investigation_id} | 200 | Soft-delete the record and hide all associated Runs from normal status, events, parameters, report and source routes. A legacy Run ID is accepted as an alias. |
| GET | /api/v1/workspaces/migration-status | 200 | Return import totals and warning count without exposing Issue contents. |

Workspace ownership metadata is stored in SQLite schema version 2. `workspace_investigations`
holds the stable user-visible `investigation_id`, name, workspace ownership, current successful
report Run pointer, and latest-attempt Run pointer. `investigation_runs` stores each independent
Run's ID and exact request parameters. Run artifacts remain in per-Run directories; reruns never
overwrite an earlier `job.json`, trace, report, Snapshot, Manifest or source evidence. A failed,
cancelled, or report-less attempt does not move the current-report pointer. Completion uses a
transaction and promotes only a report at least as recent as the current report, so a slower
callback cannot overwrite a newer successful result. The latest attempt is the only one shown in
the tree; older Run artifacts remain hidden implementation history.

Workspace ownership metadata is stored in SQLite. In Compose the database is
/data/db/repoevidence.db in its own named volume. Connections are opened per operation and
closed after use; foreign keys, WAL and a 10-second busy timeout are enabled. job.json remains
the source of execution-state truth. SQLite stores record/run association, names, report pointers,
soft-deletion markers and original inputs for each Run. Older job records cannot restore
advanced settings that were never persisted; their Issue/commit are reconstructed from reports
when available and other settings are marked as inferred defaults.

FastAPI's generated schema at `/openapi.json` is authoritative. The committed
`docs/openapi.json` is exported with `python scripts/export_openapi.py`; the React declarations
are regenerated with `npm run generate:api` in `web/`.

The server binds to `127.0.0.1:8000`. It has no authentication and is not intended for public
deployment. JSON validation errors use FastAPI's `422` format. Unknown runs/artifacts return
`404`; a full bounded queue returns `429`; missing model configuration returns `503`.

| Method | Path | Success | Purpose |
|---|---|---:|---|
| POST | `/api/v1/investigations` | 202 | Validate a GitHub repository, exact SHA and URL/text Issue input; enqueue and return `run_id`. |
| GET | `/api/v1/investigations/{run_id}` | 200 | Read durable state, phase, outcome and artifact availability. |
| GET | `/api/v1/investigations/{run_id}/events` | 200 | Replay and follow JSONL trace events as SSE. Supports `Last-Event-ID` and `after`. |
| GET | `/api/v1/investigations/{run_id}/report` | 200 | Return the validated structured report. |
| GET | `/api/v1/investigations/{run_id}/report.md` | 200 | Render a Markdown download from that Run's stored JSON report; historical conclusions stay unchanged while old runs gain the current Chinese headings and explicit unrecorded metadata labels. |
| GET | `/api/v1/investigations/{run_id}/report.json` | 200 | Download the same parsed JSON report shown by `/report`, with a descriptive filename. The stored historical artifact is unchanged. |
| GET | `/api/v1/investigations/{run_id}/source` | 200 | Read at most 400 authorized lines using `path`, `start_line`, and `end_line`. |
| POST | `/api/v1/investigations/{run_id}/cancel` | 200 | Request cooperative cancellation; running jobs first become `cancelling`. |
| GET | `/api/v1/investigations` | 200 | Return up to 100 most-recent persisted Web runs. |
| GET | `/api/v1/health` | 200/503 | Report model configuration and local queue counts without exposing credentials. |

`state` describes task execution: `queued`, `running`, `cancelling`, `succeeded`, `failed`,
`cancelled`, or `interrupted`. `outcome` retains the Agent result such as `completed`,
`insufficient_evidence`, `step_limit`, or `model_error`. A successfully executed job may still
have an evidence outcome that is not `completed`; the API never conflates transport success
with investigation success.

SSE events have a stable monotonically increasing `sequence`, UTC timestamp, Agent step,
bounded summaries, status, and optional duration/tool fields. Event data deliberately omits
full prompts, model replies, API keys, and unbounded tool output.

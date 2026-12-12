# RepoEvidence local API contract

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
| GET | `/api/v1/investigations/{run_id}/report.md` | 200 | Download the Markdown report. |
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

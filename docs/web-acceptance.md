# Web acceptance, 2026-12-11

The project root `.env` supplied all three required model settings. Its key value was not
printed or copied. The configured model name reported by the provider was `deepseek-flash`.
The CLI and API used the same `InvestigationService`, exact marshmallow pre-fix SHA
`b40a0f4e33823e6d0f341f7e8684e359a99060d1`, and default-disabled reranker.

| Run | Mode | Model calls | Tool calls | Result | Verified citations |
|---|---|---:|---:|---|---:|
| `20261211T071908Z-1563fa1afc` | real CLI | 12 | 24 | `step_limit` | 0 |
| `20261211T072024Z-d8c9499a4b` | real CLI | 12 | see local trace | `step_limit` | 0 |
| `20261211T080122Z-35ed7c896a` | real Web, sandboxed API | 0 | 0 | `tool_error`: Git credentials failure | 0 |
| `20261211T080312Z-930e09a059` | real Web, network-enabled API | 0 | 0 | `tool_error`: Git TLS early EOF | 0 |
| `20261211T080521Z-c3a280eece` | real Web, network-enabled API | 16 | 28 | `step_limit` | 0 |
| `20261211T083419Z-19c5f85a39` | real CLI, revised Loop | 11 | 20 | `completed` | 8 |

For each run, artifacts are in `results/<run_id>/`. The final Web run has `job.json`,
`snapshot.json`, `manifest.json`, `trace.jsonl`, `report.json`, and `report.md`. The trace
shows real multi-turn Function Calling, tool result events and phases through report writing.
The API returned HTTP `202` immediately for creation, then a persisted `failed` job with
`outcome=step_limit`; report JSON and Markdown returned HTTP `200`. SSE replay after sequence
115 returned the last two trace events and `end`. After an API process restart, status and the
three Web run history records were recovered. `/source` returned authorized
`src/marshmallow/fields.py` lines at the fixed SHA and rejected `.env` with HTTP `403`.

The configured model repeatedly searched source after reading relevant files. The first two
12-step CLI runs and the 16-step Web run exhausted their hard turn limits without a final JSON
draft. The revised Loop reserves a final tool-free report turn and uses tool-free format
correction. The bounded real CLI retest finished at step 11, before the forced final-only turn,
with 8 valid citations; 3 proposed citations failed strict symbol/quote checks and were not
accepted. The final-only branch is covered by an offline provider test, not this live run.

The Windows computer-use helpers still fail to start with `os error 3`. A fallback Chrome
headless/CDP check on the production Nginx image verified the Chinese desktop layout, mobile
layout without horizontal overflow, the Issue URL/pasted-text switch, and advanced options.
Screenshots: `results/ui-acceptance/desktop-connected.png` and
`results/ui-acceptance/mobile-interaction.png`. This was an offline browser check with dummy
model settings and no investigation submission. Live-model browser submission, real evidence
clicks, and refresh recovery remain unverified in this run; the earlier real Web run ended at
`step_limit`, while the later CLI retest completed with verified evidence.

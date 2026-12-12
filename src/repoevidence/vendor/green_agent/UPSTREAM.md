# Green-Agent source attribution

- Project: https://github.com/w512/Green-Agent
- Commit: `c829587716280cda6f98417f4fbc878acf86418b`
- License: MIT, copyright (c) 2026 Nick Blokhin

The files `agent.py`, `llm.py`, `session.py`, and `tools.py` are selective,
namespace-adjusted derivatives of the corresponding upstream harness modules.
RepoEvidence adds structured usage/timing events and a three-identical-call
stall guard while preserving the upstream model -> tool call -> tool result ->
next model turn control flow.

The upstream dynamic default-tool loader is intentionally not used. Loading
the complete upstream `tools/` directory would expose shell, write, edit,
delete, patch, and fetch capabilities. RepoEvidence constructs a fixed
read-only registry in `repoevidence.agent.readonly_tools` instead.

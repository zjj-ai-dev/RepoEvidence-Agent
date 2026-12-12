# RepoEvidence Agent v1 requirements

## Delivered scope

- Clone an HTTPS Git repository and fix it at a user-supplied 40-character commit.
- Build a manifest and allow later reads only from its selected files.
- Use the Green-Agent-derived single-agent loop for autonomous multi-turn investigation.
- Register only `glob`, `grep`, `read`, `find_symbol`, `read_symbol`, and `retrieve_code`.
- Provide Python AST navigation, AST-aware chunks, `bm25s` retrieval, and optional reranking.
- Validate model-proposed source ranges and symbols against the fixed snapshot.
- Write Pydantic JSON, Markdown, and bounded JSONL trace artifacts.
- Accept a public GitHub Issue or offline Issue text.
- Cover the loop, permissions, cache isolation, reranker fallback, evidence, and reports in tests.
- Evaluate fixed pre-fix cases without giving gold patches to the agent or retriever.

## Explicit exclusions

- Executing target-repository code or exposing a general shell.
- Writes, edits, deletes, patches, automatic fixes, or pull requests.
- LangGraph, MCP, OpenHands production runtime, databases, vector stores, or a web frontend.
- Claims that source localization or citation validity proves the root cause or a fix.

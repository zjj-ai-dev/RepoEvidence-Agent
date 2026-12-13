# Third-party notices

## Green-Agent

- Source: https://github.com/w512/Green-Agent
- Integrated commit: `c829587716280cda6f98417f4fbc878acf86418b`
- License: MIT
- Copyright: Copyright (c) 2026 Nick Blokhin

RepoEvidence selectively vendors namespace-adjusted derivatives of upstream
`agent/agent.py`, `agent/llm.py`, `agent/session.py`, and the Tool data
structures from `agent/tools.py`. The complete upstream license is preserved at
`src/repoevidence/vendor/green_agent/LICENSE`.

RepoEvidence-original work includes the Manifest-bound read-only tools, Python
AST navigation, Issue input, AST-aware chunking, code tokenization, retrieval and
reranking adapters, deterministic evidence validation, report schemas, trace
recording, orchestration, CLI, tests, and evaluation utilities.

The upstream dynamic tool loader and upstream shell/write/edit/delete/patch/
fetch tools are not part of the production registry.

## bm25s

- Source: https://github.com/xhluca/bm25s
- License: MIT
- Copyright: Copyright (c) 2024 Xing Han Lu

`bm25s` is a runtime dependency used as the BM25 implementation. RepoEvidence
supplies its own code-aware tokens and does not reimplement the BM25 formula.

## Sentence Transformers (optional)

- Source: https://github.com/huggingface/sentence-transformers
- License: Apache License 2.0
- Copyright notice in upstream license: Copyright 2019 Nils Reimers

Sentence Transformers is an optional dependency for local code embeddings and
Cross-Encoder reranking. Model weights are downloaded explicitly and are not
distributed by this repository.

## Local retrieval models and NumPy

- Qwen3-Embedding-0.6B: https://huggingface.co/Qwen/Qwen3-Embedding-0.6B (Apache-2.0)
- ms-marco-MiniLM-L6-v2: https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2 (Apache-2.0)
- NumPy: https://numpy.org/ (BSD-3-Clause)

Model revision pins and local preparation are documented in `docs/retrieval-architecture.md`.

## Evaluation data

- Source: https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite

The five stored pre-fix development cases are a small subset. The dataset page did not
state a dataset-wide license when checked; underlying repositories have their own
licenses. The project does not distribute the downloaded repositories, model weights,
or upstream gold patches. See `docs/retrieval-evaluation.md` for label and revision
limitations.

## Web runtime libraries

The local Web application uses python-dotenv (BSD-3-Clause), FastAPI (MIT),
Uvicorn (BSD-3-Clause), React (MIT), Vite (MIT), and their transitive runtime
dependencies. No third-party frontend source is copied into this repository;
package versions are recorded in `web/package-lock.json`.


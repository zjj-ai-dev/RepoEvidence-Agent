# RepoEvidence code retrieval (v1.2)

## Fixed source and permissions

An investigation receives a full 40-character pre-fix commit. `RepositorySnapshotService.create_snapshot`
uses a cache key derived from normalized repository identity, full commit and snapshot format
version. A cache hit validates the origin URL, HEAD, Git tree and clean worktree. A miss clones
into a temporary directory, checks out the commit, validates it, and publishes a generation
through `current.json`. A later rebuild publishes a new generation; old snapshot paths remain
available to old Run metadata. The Snapshot ID itself is new for every Run. The cache lock
serializes concurrent builders of the same key. Branch names use the previous independent
clone path because their target can change.

`RepositoryFileScanner.scan` builds the Manifest. `ManifestWorkspace.read_text` and
`resolve_file` enforce the authorized file set and path boundary. Shared physical source
does not share Agent messages, reports or Run ownership.

## Chunking and sparse index

`AstAwareCodeChunker.build` reads authorized files. Python uses `PythonAstService` to
separate modules, classes, functions and methods. Long spans are split by line and character
bounds; non-Python files use bounded text spans. `CodeChunk.source_text` is actual repository
source. `_document_text` is a retrieval-only representation containing path and symbol
metadata plus source. The Evidence Validator never treats retrieval metadata as source.

`tokenize_code` preserves complete identifiers and adds snake_case/camelCase parts.
`CodeIndexCache` persists chunks and the full bm25s index separately, with ordered chunk IDs,
manifest fingerprint, tokenizer version, cache version and bm25s version. Index files are
loaded with `allow_pickle=False`; incompatible or missing files are rebuilt under a cache
lock. Chunk IDs include repository, commit, path, line range and symbol.

## Local vectors and fusion

`SentenceTransformerEncoder` loads prepared local weights only, with
`trust_remote_code=False`. The default model is
[Qwen3-Embedding-0.6B](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) at a pinned revision.
Documents encode `_document_text`; queries use an explicit investigation instruction.
`DenseIndexCache` saves a float32 `embeddings.npy`, ordered chunk IDs and metadata. It
checks dimensions, finiteness and SHA-256 on load and rejects pickle. All vectors are L2
normalized. `DenseIndex.search` performs an exact matrix-vector product; for unit vectors,
the dot product equals cosine similarity. This is not an ANN or vector database.

`CodeRetrievalService.search` supports BM25, Dense and Hybrid. Hybrid uses
`reciprocal_rank_fusion`: for each candidate, sum `1/(k + rank)` from the lists where it
appears, with ranks starting at one. BM25 scores and cosine scores are never added directly.
Each result retains original scores and ranks. Zero-score BM25 candidates are excluded.
Requested and effective modes are distinct. Missing or failing Dense inference falls back to
BM25 with a warning; this is reported as BM25, not as successful Hybrid.

`CrossEncoderReranker` optionally scores only the limited candidate set using
[ms-marco-MiniLM-L6-v2](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L6-v2).
The default is off. A load/inference/invalid-score error retains the previous order and
adds a warning. MiniLM is English retrieval oriented; code and Chinese benefit require
measurement.

## Agent integration

`InvestigationService.investigate` prepares Snapshot, Manifest and indexes before the
Green-Agent-derived `Session.run`. If enabled, it performs one deterministic,
bounded Initial Retrieval over the Issue title/body and puts candidates in the task as
untrusted leads. This consumes no model call or Agent Tool Call. The existing
`retrieve_code` tool remains available through `build_readonly_registry`; the Agent may
form another query and call it repeatedly within the normal Loop budget. Results contain
real source slices, location and score metadata, but citations must still be checked with
`read`/`read_symbol`. `EvidenceValidator.validate_all` independently compares final
citations against the fixed snapshot.

Trace events record snapshot cache status, BM25/Dense index status and Initial Retrieval
outcome. The React timeline renders only those observed events. The API stores complete
Run parameters, so a rerun may select another retrieval mode without altering a prior Run.

## Limits

CPU Qwen embedding of thousands of code chunks can be slow. The dense builder rejects
repositories above configured chunk or matrix-byte limits instead of silently indexing a
subset. Query encoding still runs on every query. Cache cleanup and cross-commit incremental
indexing are not implemented. Soft deletion of an investigation does not reclaim shared
source, indexes or model weights. Model weights are prepared explicitly; ordinary runs never
download them. A validated citation establishes source accuracy, not root-cause correctness.

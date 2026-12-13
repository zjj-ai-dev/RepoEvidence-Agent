# Retrieval evaluation, 2026-12-13

The fixed set in `evaluation/cases.json` contains five SWE-bench Lite development
instances (sqlfluff, marshmallow, pvlib, pydicom, pyvista). Each uses its pre-fix
`base_commit` and the stored original Issue text. The file labels in this project are
used only for evaluation. No gold patch is passed to the retriever or Agent. This audit
did not re-derive the stored labels from upstream patches; completeness of those labels
is a limitation. The dataset source is
`https://huggingface.co/datasets/princeton-nlp/SWE-bench_Lite` (dev split).
The dataset page did not display a dataset-wide license when checked; each underlying
repository has its own license. The five stored records do not pin a dataset revision,
so reproducing labels against a later dataset release requires a separate check.

File ranks deduplicate multiple chunks from the same path. Hit@K means at least one
labeled file appears by K; Recall@K divides labeled files found by all labeled files;
MRR uses the first labeled file's reciprocal rank. All five stored cases currently have
one labeled file, so Hit@K and Recall@K happen to be numerically equal.

## Five-case real grep/BM25 run

The Windows Git TLS backend initially returned `SEC_E_NO_CREDENTIALS`. The completed
run used a process-local `http.sslBackend=openssl` override, without changing user
Git configuration. The first attempt with the original long cache paths had two
Windows permission/path failures; the cache paths were shortened and all five cases
then ran. Raw local artifacts are in `evaluation/results/`.

| Case | grep first file rank | BM25 first file rank |
|---|---:|---:|
| sqlfluff-1625 | not found in returned set | 1 |
| marshmallow-1359 | not found in returned set | 1 |
| pvlib-1707 | not found in returned set | 1 |
| pydicom-1694 | not found in returned set | 2 |
| pyvista-4315 | 13 | 1 |

Grep: Hit@1/5/10 = 0/0/0, MRR = 0.0154. BM25: Hit@1/5/10 =
0.8/1.0/1.0, Recall@5/10 = 1.0/1.0, MRR = 0.9. These are file
localization metrics for five selected cases, not an accuracy estimate for arbitrary
GitHub Issues.

The second run hit all five Snapshot, Chunk and full BM25 caches. Per-case Snapshot
validation took 0.17–0.23 seconds; BM25 index loading took 0.10–0.21 seconds;
single-query BM25 search took 0.001–0.009 seconds on this host.

## Real local-model ablation: one full marshmallow repository

Docker used Qwen3-Embedding-0.6B at revision
`97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3`, CPU, 1024 dimensions,
512-token maximum and batch size 2. The 2,732 authorized chunks were all encoded;
this is a full-repository index for this fixed case, not a hand-picked subset.
MiniLM Cross-Encoder ran at revision
`233902d25c440f23af6f7d6e94d2946bac0bee0a`.

| Method | Relevant file rank | Hit@5 | MRR |
|---|---:|---:|---:|
| Single-keyword grep | not found | 0 | 0 |
| AST + BM25 | 1 | 1 | 1 |
| AST + Dense | 1 | 1 | 1 |
| BM25 + Dense + RRF | 1 | 1 | 1 |
| Hybrid + MiniLM rerank | 2 | 1 | 0.5 |

All Dense and Rerank entries above used actual local model inference. Rerank degraded
the ranking on this case, so it remains off by default. The full first evaluation took
491.26 seconds, including 484.63 seconds for the initial Dense index build/query
stage. A second process loaded persisted data and finished in 7.01 seconds:
Snapshot cache validation 0.0069 s, BM25 index load 0.0215 s, BM25 query 0.0089 s,
Dense stage including model load/query 4.36 s, and Hybrid stage 0.47 s. The first
Snapshot preparation took 3.8 s. These times are not directly comparable to the
Windows five-case run because they used different operating systems and cache states.

The official embedding safetensors response reported 1,191,586,416 bytes.
The Docker model volume occupied about 1.3 GB, this evaluation's snapshot 9.2 MB,
its index directory 14 MB, and the CPU backend image about 2.08 GB.
Installed versions: torch 2.7.1+cpu, sentence-transformers 5.1.2,
transformers 4.57.3, bm25s 0.3.17, NumPy 2.5.5.
In a separate Docker CPU process, loading Qwen and encoding two short documents
took 4.409 s; process peak RSS rose from 47,956 KiB to 3,815,328 KiB.
This high memory cost is a reason to keep BM25 as the default on smaller hosts.

The other four cases were not run with Dense or Rerank. English and Chinese query
comparisons across all five cases were not completed. One fixed Chinese translation
of the same marshmallow Issue was run against the same commit, manifest, chunks and
gold file, with no extra answer-bearing file name in the query. The stored query
and result are in `evaluation/results/hybrid-marshmallow-zh-20261213.json`.
The Chinese query gave relevant-file rank 1 for BM25, Dense, Hybrid and Hybrid +
MiniLM rerank; single-keyword grep did not find the file. Hot-cache query/stage
times were 0.032 s, 4.838 s (including model load), 0.346 s and 1.893 s,
respectively. This single translated case cannot establish multilingual quality.
No claim of a general Hybrid improvement follows from the one-case results.

## Reproduce

```powershell
python scripts/evaluate_retrieval.py --output evaluation/results/bm25.json
docker compose run --rm --no-deps backend python scripts/prepare_retrieval_models.py --cache-root /data/models --reranker
docker compose run --rm --no-deps backend python scripts/evaluate_retrieval.py --include-dense --rerank --snapshots-root /data/snapshots/evaluation --index-cache-root /data/indexes/evaluation --model-cache-root /data/models --output /data/results/evaluation/hybrid.json
```

On the measured Windows host, Git's Schannel backend failed before clone. For that
host only, the successful run used a process-local Git override (it did not edit
global Git configuration):

```powershell
$env:GIT_CONFIG_COUNT='1'
$env:GIT_CONFIG_KEY_0='http.sslBackend'
$env:GIT_CONFIG_VALUE_0='openssl'
python scripts/evaluate_retrieval.py --output evaluation/results/bm25.json
```

The final command indexes all five repositories and may take much longer than the
single-case measurement. Initial Retrieval/Agent performance is not measured by this
retrieval-only experiment. Evidence validation proves source citation accuracy, not
root-cause analysis accuracy.

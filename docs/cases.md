# Fixed Issue investigation cases

`evaluation/cases.json` contains five public SWE-bench Lite development cases. Each case fixes
the repository at its pre-fix `base_commit`. Only Issue text and the commit are available to the
agent. Gold patches are excluded; evaluator relevant-file labels are used only after retrieval.

The cases cover sqlfluff, marshmallow, pvlib, pydicom, and pyvista.

## Retrieval evaluation

```powershell
python scripts/evaluate_retrieval.py
```

The script prepares each fixed commit and manifest, runs a single-keyword grep baseline
and BM25 over AST-aware chunks, and writes file-level Hit@K, Recall@K, MRR, per-case
ranks, and timings to `evaluation/results/retrieval-evaluation.json`. It checkpoints
after every case. See `docs/retrieval-evaluation.md` for metric definitions and actual results.

An optional reranker run is explicit:

```powershell
python -m pip install -e ".[hybrid]"
python scripts/prepare_retrieval_models.py --reranker
python scripts/evaluate_retrieval.py --include-dense --rerank
```

Model preparation downloads pinned weights explicitly. Evaluation uses prepared local
weights. Without a loadable model, the artifact records a warning and does not count
the fallback as a Dense or Rerank result.

## Online agent case

```powershell
python -m repoevidence investigate `
  --repo-url "https://github.com/marshmallow-code/marshmallow.git" `
  --commit "b40a0f4e33823e6d0f341f7e8684e359a99060d1" `
  --issue-file "evaluation/issues/marshmallow-code__marshmallow-1359.md" `
  --max-steps 20
```

Do not create a synthetic online result when model settings are missing. Fake-provider tests
verify control flow and report behavior only; they are not model-quality measurements. Five
cases are a preliminary localization sample and cannot support broad statistical claims.

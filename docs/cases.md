# Fixed Issue investigation cases

`evaluation/cases.json` contains five public SWE-bench Lite development cases. Each case fixes
the repository at its pre-fix `base_commit`. Only Issue text and the commit are available to the
agent. Gold patches are excluded; evaluator relevant-file labels are used only after retrieval.

The cases cover sqlfluff, marshmallow, pvlib, pydicom, and pyvista.

## Retrieval evaluation

```powershell
python scripts/evaluate_retrieval.py
```

The script clones each fixed commit, builds the manifest, runs the single-keyword grep baseline,
runs BM25 over AST-aware chunks, and writes per-case ranks plus aggregate Recall@5/MRR to
`evaluation/results/retrieval-evaluation.json`. It checkpoints after every case.

An optional reranker run is explicit:

```powershell
python -m pip install -e ".[rerank]"
python scripts/evaluate_retrieval.py --rerank --allow-rerank-download
```

Without a loadable Cross-Encoder, the artifact records the warning and `effective: false`; the
fallback is not counted as a reranker result.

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

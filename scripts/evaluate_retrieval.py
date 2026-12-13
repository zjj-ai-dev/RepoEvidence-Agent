"""Compare fixed pre-fix Issue queries against grep, BM25, Dense, RRF and reranking."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import subprocess
import time
from pathlib import Path
from typing import Any

from repoevidence.domain.models import RepositorySpec
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.infrastructure.github_issue_client import read_issue_file
from repoevidence.services.baseline import single_keyword_search
from repoevidence.services.code_retrieval import (
    DEFAULT_RERANK_MODEL,
    CodeRetrievalService,
    CrossEncoderReranker,
    RerankerConfig,
)
from repoevidence.services.dense_retrieval import DenseConfig
from repoevidence.services.manifest_workspace import ManifestWorkspace
from repoevidence.services.repository_file_scanner import RepositoryFileScanner
from repoevidence.services.repository_snapshot_service import RepositorySnapshotService

METHODS = ["grep_baseline", "bm25", "dense", "hybrid", "hybrid_rerank"]


def _ranked_unique(paths: list[str]) -> list[str]:
    return list(dict.fromkeys(paths))


def _location_metrics(ranked_paths: list[str], relevant: list[str]) -> dict[str, Any]:
    relevant_set = set(relevant)
    top_five = set(ranked_paths[:5])
    first_rank = next(
        (rank for rank, path in enumerate(ranked_paths, 1) if path in relevant_set), None
    )
    matched_five = len(top_five & relevant_set)
    matched_ten = len(set(ranked_paths[:10]) & relevant_set)
    return {
        "ranked_files": ranked_paths,
        "relevant_files_found_at_5": sorted(top_five & relevant_set),
        "file_hit_at_1": int(bool(set(ranked_paths[:1]) & relevant_set)),
        "file_hit_at_5": int(matched_five > 0),
        "file_hit_at_10": int(matched_ten > 0),
        "file_recall_at_5": matched_five / len(relevant_set) if relevant_set else 0.0,
        "file_recall_at_10": matched_ten / len(relevant_set) if relevant_set else 0.0,
        "mrr": 1.0 / first_rank if first_rank else 0.0,
        "first_relevant_rank": first_rank,
    }


def _aggregate(cases: list[dict[str, Any]], method: str, metric: str) -> float | None:
    values = [
        query["methods"][method][metric]
        for case in cases
        for query in case.get("queries", [])
        if query.get("methods", {}).get(method, {}).get("status") == "completed"
    ]
    return sum(values) / len(values) if values else None


def _version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _git_metadata() -> dict[str, Any]:
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain"], check=True, capture_output=True, text=True
        ).stdout.splitlines()
        return {"commit": commit, "dirty": bool(status), "modified_path_count": len(status)}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None, "modified_path_count": None}


def _query_variants(
    case: dict[str, Any], root: Path, english_only: bool
) -> list[tuple[str, Any, str]]:
    english_path = root / case["issue_file"]
    english_issue = read_issue_file(english_path)
    variants = [("en", english_issue, case["issue_file"])]
    if not english_only and case.get("issue_file_zh"):
        zh_path = root / case["issue_file_zh"]
        if zh_path.is_file():
            variants.append(("zh", read_issue_file(zh_path), case["issue_file_zh"]))
    return variants


def _method_result(
    service: CodeRetrievalService,
    query: str,
    relevant_files: list[str],
    *,
    rerank_expected: bool = False,
) -> dict[str, Any]:
    started = time.monotonic()
    hits = service.search(query, top_k=20)
    elapsed = time.monotonic() - started
    paths = _ranked_unique([hit.chunk.relative_path for hit in hits])
    applied = any(hit.rerank_score is not None for hit in hits)
    expected_mode = service.requested_mode
    effective_ok = service.effective_mode == expected_mode and (
        not rerank_expected or applied
    )
    return {
        "status": "completed" if effective_ok else "degraded",
        "requested_mode": expected_mode,
        "effective_mode": service.effective_mode,
        "rerank_requested": service.reranker.enabled,
        "rerank_applied": applied,
        "dense_index_truncated_chunk_count": (
            service.dense_index.truncated_document_count if service.dense_index else None
        ),
        "warnings": service.warnings[:10],
        "query_seconds": round(elapsed, 6),
        "rerank_seconds": round(service.reranker.last_elapsed_seconds, 6),
        "top_chunks": [
            {
                "rank": hit.rank,
                "path": hit.chunk.relative_path,
                "symbol": hit.chunk.qualified_name,
                "lines": [hit.chunk.start_line, hit.chunk.end_line],
                "bm25_score": hit.bm25_score,
                "bm25_rank": hit.bm25_rank,
                "dense_score": hit.dense_score,
                "dense_rank": hit.dense_rank,
                "rrf_score": hit.rrf_score,
                "rerank_score": hit.rerank_score,
                "final_score": hit.final_score,
            }
            for hit in hits[:5]
        ],
        **_location_metrics(paths, relevant_files),
    }


def _save_partial(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=Path("evaluation/cases.json"))
    parser.add_argument("--snapshots-root", type=Path, default=Path(".repoevidence/eval-snapshots"))
    parser.add_argument("--index-cache-root", type=Path, default=Path(".repoevidence/eval-indexes"))
    parser.add_argument(
        "--output", type=Path, default=Path("evaluation/results/retrieval-evaluation.json")
    )
    parser.add_argument("--include-dense", action="store_true")
    parser.add_argument("--rerank", action="store_true")
    parser.add_argument("--english-only", action="store_true")
    parser.add_argument("--model-cache-root", type=Path, default=Path(".repoevidence/models"))
    parser.add_argument("--rerank-model", default=DEFAULT_RERANK_MODEL)
    parser.add_argument("--allow-rerank-download", action="store_true")
    args = parser.parse_args()
    if args.rerank and not args.include_dense:
        parser.error("--rerank requires --include-dense so reranking is evaluated over RRF")

    case_file = args.cases.resolve()
    repo_root = case_file.parent.parent
    payload = json.loads(case_file.read_text(encoding="utf-8"))
    git_client = GitClient(timeout_seconds=600)
    snapshot_service = RepositorySnapshotService(git_client, args.snapshots_root)
    scanner = RepositoryFileScanner(git_client)
    results: list[dict[str, Any]] = []
    started_all = time.monotonic()
    run_meta = {
        "dataset": payload["source"],
        "git": _git_metadata(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "dependencies": {
            name: _version(name)
            for name in ("bm25s", "numpy", "torch", "sentence-transformers", "transformers")
        },
        "retrieval_config": {
            "top_k": 20,
            "bm25_candidate_k": 30,
            "dense_candidate_k": 30,
            "rrf_k": 60,
            "rerank_candidate_k": 20,
            "embedding_model": DenseConfig.model_id,
            "embedding_revision": DenseConfig.revision,
            "embedding_dimension": DenseConfig.dimension,
            "max_sequence_length": DenseConfig.max_sequence_length,
            "batch_size": DenseConfig.batch_size,
            "reranker_model": args.rerank_model if args.rerank else None,
            "reranker_revision": (
                RerankerConfig.model_revision if args.rerank else None
            ),
            "dense_requested": args.include_dense,
            "rerank_requested": args.rerank,
            "english_only": args.english_only,
        },
        "hardware": {"device": "cpu by default; actual device is recorded by model smoke"},
        "cases": [],
    }

    for case in payload["cases"]:
        case_started = time.monotonic()
        case_result: dict[str, Any] = {
            "instance_id": case["instance_id"],
            "repository_url": case["repository_url"],
            "pre_fix_commit": case["base_commit"],
            "relevant_files": case["relevant_files"],
            "status": "failed",
            "queries": [],
        }
        try:
            variants = _query_variants(case, repo_root, args.english_only)
            snapshot_started = time.monotonic()
            snapshot = snapshot_service.create_snapshot(
                RepositorySpec(
                    repository_url=case["repository_url"], revision=case["base_commit"]
                )
            )
            if snapshot.resolved_commit_sha != case["base_commit"]:
                raise ValueError("snapshot did not resolve to the fixed pre-fix commit")
            snapshot_seconds = time.monotonic() - snapshot_started
            manifest_started = time.monotonic()
            manifest = scanner.scan(snapshot)
            workspace = ManifestWorkspace(snapshot, manifest)
            manifest_seconds = time.monotonic() - manifest_started
            case_result["snapshot"] = {
                "cache_status": snapshot_service.last_cache_status,
                "duration_seconds": round(snapshot_seconds, 6),
            }
            case_result["manifest"] = {
                "authorized_file_count": len(manifest.files),
                "duration_seconds": round(manifest_seconds, 6),
            }

            prep_started = time.monotonic()
            services: dict[str, CodeRetrievalService] = {
                "bm25": CodeRetrievalService(
                    workspace,
                    cache_root=args.index_cache_root,
                    mode="bm25",
                )
            }
            if args.include_dense:
                dense_config = DenseConfig(cache_folder=args.model_cache_root)
                services["dense"] = CodeRetrievalService(
                    workspace,
                    cache_root=args.index_cache_root,
                    mode="dense",
                    dense_config=dense_config,
                )
                services["hybrid"] = CodeRetrievalService(
                    workspace,
                    cache_root=args.index_cache_root,
                    mode="hybrid",
                    dense_config=dense_config,
                )
                if args.rerank:
                    services["hybrid_rerank"] = CodeRetrievalService(
                        workspace,
                        cache_root=args.index_cache_root,
                        mode="hybrid",
                        dense_config=dense_config,
                        reranker=CrossEncoderReranker(
                            RerankerConfig(
                                enabled=True,
                                model_name=args.rerank_model,
                                cache_folder=args.model_cache_root,
                                local_files_only=not args.allow_rerank_download,
                                max_candidates=20,
                            )
                        ),
                    )
            case_result["index_preparation"] = {
                method: {
                    "total_seconds": round(
                        time.monotonic() - prep_started, 6
                    ) if index == 0 else None,
                    "chunk_cache_hit": service.cache_hit,
                    "bm25_index_loaded": service.bm25_index_loaded,
                    "dense_index_loaded": service.dense_index_loaded,
                    "chunk_prepare_seconds": round(service.chunk_preparation_seconds, 6),
                    "bm25_prepare_seconds": round(service.bm25_preparation_seconds, 6),
                    "dense_prepare_seconds": round(service.dense_preparation_seconds, 6),
                    "chunk_count": len(service.chunks),
                    "warnings": service.warnings[:10],
                }
                for index, (method, service) in enumerate(services.items())
            }

            required_methods = ["grep_baseline", "bm25"]
            if args.include_dense:
                required_methods += ["dense", "hybrid"]
                if args.rerank:
                    required_methods += ["hybrid_rerank"]
            for language, issue, issue_path in variants:
                query = f"{issue.title}\n{issue.body}".strip()
                variant: dict[str, Any] = {
                    "language": language,
                    "issue_file": issue_path,
                    "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
                    "methods": {},
                }
                baseline_started = time.monotonic()
                try:
                    baseline = single_keyword_search(issue, workspace)
                    baseline_paths = _ranked_unique(
                        [item["path"] for item in baseline["hits"]]
                    )
                    variant["methods"]["grep_baseline"] = {
                        "status": "completed",
                        "keyword": baseline["keyword"],
                        "line_hits": len(baseline["hits"]),
                        "truncated": baseline["truncated"],
                        "query_seconds": round(time.monotonic() - baseline_started, 6),
                        **_location_metrics(baseline_paths, case["relevant_files"]),
                    }
                except Exception as error:
                    variant["methods"]["grep_baseline"] = {
                        "status": "failed",
                        "failure_reason": f"{type(error).__name__}: {error}",
                    }
                for method, service in services.items():
                    try:
                        variant["methods"][method] = _method_result(
                            service,
                            query,
                            case["relevant_files"],
                            rerank_expected=method == "hybrid_rerank",
                        )
                    except Exception as error:
                        variant["methods"][method] = {
                            "status": "failed",
                            "failure_reason": f"{type(error).__name__}: {error}",
                        }
                case_result["queries"].append(variant)
            case_result["status"] = (
                "completed"
                if all(
                    query["methods"].get(method, {}).get("status") == "completed"
                    for query in case_result["queries"]
                    for method in required_methods
                )
                else "partial"
            )
            case_result["evaluation_limitations"] = [
                "Five selected SWE-bench Lite dev cases are a small regression set.",
                "Stored relevant-file labels were not re-derived from upstream gold patches "
                "in this run.",
                "This is retrieval-only evaluation; no Agent or evidence-quality claim is made.",
            ]
        except Exception as error:
            case_result["failure_reason"] = f"{type(error).__name__}: {error}"
        case_result["duration_seconds"] = round(time.monotonic() - case_started, 6)
        results.append(case_result)
        run_meta["cases"] = results
        run_meta["sample_size"] = len(results)
        run_meta["completed_cases"] = sum(item["status"] == "completed" for item in results)
        run_meta["partial_cases"] = sum(item["status"] == "partial" for item in results)
        run_meta["duration_seconds"] = round(time.monotonic() - started_all, 3)
        _save_partial(args.output, run_meta)

    aggregate = {
        method: {
            "completed_query_count": sum(
                query.get("methods", {}).get(method, {}).get("status") == "completed"
                for case in results
                for query in case.get("queries", [])
            ),
            "mean_hit_at_1": _aggregate(results, method, "file_hit_at_1"),
            "mean_hit_at_5": _aggregate(results, method, "file_hit_at_5"),
            "mean_hit_at_10": _aggregate(results, method, "file_hit_at_10"),
            "mean_recall_at_5": _aggregate(results, method, "file_recall_at_5"),
            "mean_recall_at_10": _aggregate(results, method, "file_recall_at_10"),
            "mrr": _aggregate(results, method, "mrr"),
        }
        for method in METHODS
    }
    run_meta["aggregate"] = aggregate
    _save_partial(args.output, run_meta)
    lines = [
        "# Bilingual fixed pre-fix code retrieval evaluation",
        "",
        f"Cases: {len(results)}; completed: {run_meta['completed_cases']}; "
        f"partial: {run_meta['partial_cases']}.",
        "File ranks deduplicate chunks by path. Gold files are used only for scoring.",
        "Hit@K means at least one target appears in the first K unique files; Recall@K divides",
        "matched target files by all labeled target files; MRR uses the first relevant file.",
        "English and Chinese are scored separately, then macro-averaged across completed queries.",
        "",
        "| Method | Queries | Hit@1 | Hit@5 | Hit@10 | Recall@5 | Recall@10 | MRR |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]

    def show(value: float | None) -> str:
        return "not run" if value is None else f"{value:.3f}"

    for method in METHODS:
        values = aggregate[method]
        lines.append(
            f"| {method} | {values['completed_query_count']} | {show(values['mean_hit_at_1'])} "
            f"| {show(values['mean_hit_at_5'])} | {show(values['mean_hit_at_10'])} "
            f"| {show(values['mean_recall_at_5'])} | {show(values['mean_recall_at_10'])} "
            f"| {show(values['mrr'])} |"
        )
    lines += [
        "",
        "## Per-query first relevant file rank",
        "",
        "| Case | Language | " + " | ".join(METHODS) + " |",
        "|---|---|" + "---:|" * len(METHODS),
    ]
    for case in results:
        for query in case.get("queries", []):
            ranks = [
                str(query.get("methods", {}).get(method, {}).get("first_relevant_rank") or "—")
                if query.get("methods", {}).get(method, {}).get("status") == "completed"
                else "n/a"
                for method in METHODS
            ]
            lines.append(
                f"| {case['instance_id']} | {query['language']} | "
                + " | ".join(ranks)
                + " |"
            )
    lines += [
        "",
        "The data set is small. Labels have not been re-derived from upstream gold patches.",
        "Retrieval results do not measure Agent root-cause correctness or citation validation.",
        "A degraded or failed model run is retained as such and excluded from that method's mean.",
    ]
    args.output.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "markdown": str(args.output.with_suffix(".md")),
                "cases": len(results),
                "completed_cases": run_meta["completed_cases"],
                "partial_cases": run_meta["partial_cases"],
                "aggregate": aggregate,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if run_meta["completed_cases"] == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

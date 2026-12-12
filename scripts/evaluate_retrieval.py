"""Evaluate grep and code retrieval on the fixed pre-fix case set."""

from __future__ import annotations

import argparse
import json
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
from repoevidence.services.manifest_workspace import ManifestWorkspace
from repoevidence.services.repository_file_scanner import RepositoryFileScanner
from repoevidence.services.repository_snapshot_service import RepositorySnapshotService


def _ranked_unique(paths: list[str]) -> list[str]:
    return list(dict.fromkeys(paths))


def _location_metrics(ranked_paths: list[str], relevant: list[str]) -> dict[str, Any]:
    relevant_set = set(relevant)
    top_five = ranked_paths[:5]
    found = relevant_set.intersection(top_five)
    first_rank = next(
        (rank for rank, path in enumerate(ranked_paths, 1) if path in relevant_set),
        None,
    )
    return {
        "ranked_files": ranked_paths,
        "relevant_files_found_at_5": sorted(found),
        "recall_at_5": len(found) / len(relevant_set) if relevant_set else 0.0,
        "reciprocal_rank": 1.0 / first_rank if first_rank else 0.0,
        "first_relevant_rank": first_rank,
    }


def _mean(cases: list[dict[str, Any]], stage: str, metric: str) -> float | None:
    values = [
        case[stage][metric]
        for case in cases
        if case.get("status") == "completed" and case.get(stage)
    ]
    return sum(values) / len(values) if values else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=Path("evaluation/cases.json"))
    parser.add_argument(
        "--snapshots-root", type=Path, default=Path(".repoevidence/eval-snapshots")
    )
    parser.add_argument(
        "--index-cache-root", type=Path, default=Path(".repoevidence/eval-indexes")
    )
    parser.add_argument(
        "--output", type=Path, default=Path("evaluation/results/retrieval-evaluation.json")
    )
    parser.add_argument("--rerank", action="store_true")
    parser.add_argument("--rerank-model", default=DEFAULT_RERANK_MODEL)
    parser.add_argument("--allow-rerank-download", action="store_true")
    args = parser.parse_args()

    payload = json.loads(args.cases.read_text(encoding="utf-8"))
    git_client = GitClient(timeout_seconds=600)
    snapshot_service = RepositorySnapshotService(git_client, args.snapshots_root)
    scanner = RepositoryFileScanner(git_client)
    results: list[dict[str, Any]] = []
    started_all = time.monotonic()

    for case in payload["cases"]:
        case_started = time.monotonic()
        result: dict[str, Any] = {
            "instance_id": case["instance_id"],
            "repository_url": case["repository_url"],
            "pre_fix_commit": case["base_commit"],
            "relevant_files": case["relevant_files"],
            "status": "failed",
        }
        try:
            issue = read_issue_file(Path(case["issue_file"]))
            snapshot = snapshot_service.create_snapshot(
                RepositorySpec(
                    repository_url=case["repository_url"],
                    revision=case["base_commit"],
                )
            )
            if snapshot.resolved_commit_sha != case["base_commit"]:
                raise ValueError("snapshot did not resolve to the fixed pre-fix commit")
            manifest = scanner.scan(snapshot)
            workspace = ManifestWorkspace(snapshot, manifest)

            baseline_started = time.monotonic()
            baseline = single_keyword_search(issue, workspace)
            baseline_paths = _ranked_unique([item["path"] for item in baseline["hits"]])
            result["grep_baseline"] = {
                "keyword": baseline["keyword"],
                "line_hits": len(baseline["hits"]),
                "truncated": baseline["truncated"],
                "duration_seconds": time.monotonic() - baseline_started,
                **_location_metrics(baseline_paths, case["relevant_files"]),
            }

            reranker = CrossEncoderReranker(
                RerankerConfig(
                    enabled=args.rerank,
                    model_name=args.rerank_model,
                    cache_folder=Path(".repoevidence/models"),
                    local_files_only=not args.allow_rerank_download,
                )
            )
            retrieval_started = time.monotonic()
            retrieval = CodeRetrievalService(
                workspace,
                cache_root=args.index_cache_root,
                reranker=reranker,
            )
            query = f"{issue.title}\n{issue.body}"
            hits = retrieval.search(query, top_k=20)
            ranked_paths = _ranked_unique([hit.chunk.relative_path for hit in hits])
            modes = sorted({hit.retrieval_mode for hit in hits})
            result["bm25"] = {
                "chunk_count": len(retrieval.chunks),
                "cache_hit": retrieval.cache_hit,
                "duration_seconds": time.monotonic() - retrieval_started,
                "top_chunks": [
                    {
                        "rank": hit.rank,
                        "path": hit.chunk.relative_path,
                        "symbol": hit.chunk.qualified_name,
                        "lines": [hit.chunk.start_line, hit.chunk.end_line],
                        "score": hit.bm25_score,
                    }
                    for hit in hits[:5]
                ],
                **_location_metrics(ranked_paths, case["relevant_files"]),
            }
            result["rerank"] = {
                "requested": args.rerank,
                "model": args.rerank_model if args.rerank else None,
                "effective": "bm25+cross_encoder" in modes,
                "modes": modes,
                "warnings": retrieval.warnings,
            }
            result["agent"] = {
                "available": False,
                "tool_calls": None,
                "model_calls": None,
                "duration_seconds": None,
                "citation_validation_rate": None,
                "failure_reason": (
                    "No online-model report was supplied; required model configuration "
                    "was unavailable."
                ),
            }
            result["manifest_file_count"] = len(manifest.files)
            result["status"] = "completed"
        except Exception as error:
            result["failure_reason"] = f"{type(error).__name__}: {error}"
        result["duration_seconds"] = time.monotonic() - case_started
        results.append(result)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps({"cases": results}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    completed = [item for item in results if item["status"] == "completed"]
    report = {
        "dataset": payload["source"],
        "sample_size": len(results),
        "completed_cases": len(completed),
        "aggregate": {
            "grep_baseline": {
                "mean_recall_at_5": _mean(results, "grep_baseline", "recall_at_5"),
                "mean_reciprocal_rank": _mean(
                    results, "grep_baseline", "reciprocal_rank"
                ),
            },
            "bm25": {
                "mean_recall_at_5": _mean(results, "bm25", "recall_at_5"),
                "mean_reciprocal_rank": _mean(results, "bm25", "reciprocal_rank"),
            },
            "rerank": {
                "requested": args.rerank,
                "effective_cases": sum(
                    bool(item.get("rerank", {}).get("effective")) for item in results
                ),
            },
            "agent": {
                "online_cases": 0,
                "reason": "REPOEVIDENCE model configuration was unavailable.",
            },
        },
        "duration_seconds": time.monotonic() - started_all,
        "cases": results,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if len(completed) == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Command-line entry point for RepoEvidence Agent."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from repoevidence.bootstrap import (
    RuntimePaths,
    build_online_investigation_service,
    load_settings,
)
from repoevidence.domain.investigation import InvestigationRequest, InvestigationStatus
from repoevidence.infrastructure.github_issue_client import (
    GitHubIssueClient,
    IssueFetchError,
    read_issue_file,
)
from repoevidence.services.code_retrieval import DEFAULT_RERANK_MODEL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repoevidence",
        description="Evidence-grounded, read-only GitHub Issue investigation agent.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    investigate = subparsers.add_parser("investigate", help="investigate one Issue at a commit")
    issue_group = investigate.add_mutually_exclusive_group(required=True)
    issue_group.add_argument("--issue-url", help="public GitHub Issue URL")
    issue_group.add_argument("--issue-file", type=Path, help="offline UTF-8 Issue text file")
    investigate.add_argument("--issue-title", help="title for --issue-file (otherwise first line)")
    investigate.add_argument(
        "--repo-url",
        help="HTTPS Git URL; derived from --issue-url by default",
    )
    investigate.add_argument("--commit", required=True, help="exact 40-character Git commit SHA")
    investigate.add_argument(
        "--snapshots-root",
        type=Path,
        default=Path(".repoevidence/snapshots"),
    )
    investigate.add_argument("--results-root", type=Path, default=Path("results"))
    investigate.add_argument("--max-steps", type=int, default=30)
    investigate.add_argument("--format-retries", type=int, default=1)
    investigate.add_argument(
        "--max-model-requests",
        type=int,
        default=16,
        help="hard cap including provider retries and model fallbacks",
    )
    investigate.add_argument(
        "--index-cache-root", type=Path, default=Path(".repoevidence/indexes")
    )
    investigate.add_argument(
        "--rerank", action="store_true", help="enable optional Cross-Encoder reranking"
    )
    investigate.add_argument("--rerank-model", default=DEFAULT_RERANK_MODEL)
    investigate.add_argument(
        "--retrieval-mode", choices=("bm25", "dense", "hybrid"), default=None
    )
    investigate.add_argument("--initial-retrieval", action="store_true")
    investigate.add_argument(
        "--allow-rerank-download",
        action="store_true",
        help="allow sentence-transformers to download the selected reranker",
    )
    return parser


def _run_investigate(args: argparse.Namespace) -> int:
    settings = load_settings()
    if args.issue_url:
        issue, derived_repo = GitHubIssueClient().fetch(args.issue_url)
        repo_url = args.repo_url or derived_repo
    else:
        issue = read_issue_file(args.issue_file, args.issue_title)
        repo_url = args.repo_url
        if not repo_url:
            raise ValueError("--repo-url is required with --issue-file")

    request = InvestigationRequest(
        issue=issue,
        repository_url=repo_url,
        requested_revision=args.commit,
    )
    if args.max_model_requests <= 0:
        raise ValueError("--max-model-requests must be positive")
    service = build_online_investigation_service(
        settings=settings,
        paths=RuntimePaths(
            snapshots_root=args.snapshots_root,
            results_root=args.results_root,
            index_cache_root=args.index_cache_root,
            model_cache_root=Path(".repoevidence/models"),
        ),
        max_steps=args.max_steps,
        format_retries=args.format_retries,
        max_model_requests=args.max_model_requests,
        rerank_enabled=args.rerank,
        retrieval_mode=args.retrieval_mode,
        initial_retrieval=args.initial_retrieval,
        rerank_model=args.rerank_model,
        allow_rerank_download=args.allow_rerank_download,
    )
    report = service.investigate(request)
    output_dir = args.results_root / report.run_id
    print(f"status: {report.status.value}")
    print(f"report: {output_dir / 'report.md'}")
    print(f"json: {output_dir / 'report.json'}")
    print(f"trace: {output_dir / 'trace.jsonl'}")
    if report.status in {
        InvestigationStatus.COMPLETED,
        InvestigationStatus.INSUFFICIENT_EVIDENCE,
    }:
        return 0
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "investigate":
            return _run_investigate(args)
    except (ValueError, ValidationError, IssueFetchError) as error:
        parser.error(str(error))
    return 2


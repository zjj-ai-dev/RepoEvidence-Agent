"""Run the one-keyword baseline and optionally compare an existing agent report."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from repoevidence.domain.investigation import InvestigationReport
from repoevidence.domain.models import RepositorySpec
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.infrastructure.github_issue_client import read_issue_file
from repoevidence.services.baseline import single_keyword_search
from repoevidence.services.manifest_workspace import ManifestWorkspace
from repoevidence.services.repository_file_scanner import RepositoryFileScanner
from repoevidence.services.repository_snapshot_service import RepositorySnapshotService


def _load_case(path: Path, instance_id: str) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    for case in payload["cases"]:
        if case["instance_id"] == instance_id:
            return case
    raise ValueError(f"Unknown instance_id: {instance_id}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("instance_id")
    parser.add_argument("--cases", type=Path, default=Path("evaluation/cases.json"))
    parser.add_argument("--snapshots-root", type=Path, default=Path(".repoevidence/eval-snapshots"))
    parser.add_argument("--report", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    case = _load_case(args.cases, args.instance_id)
    issue = read_issue_file(Path(case["issue_file"]))
    git_client = GitClient()
    snapshot = RepositorySnapshotService(git_client, args.snapshots_root).create_snapshot(
        RepositorySpec(
            repository_url=case["repository_url"],
            revision=case["base_commit"],
        )
    )
    manifest = RepositoryFileScanner(git_client).scan(snapshot)
    baseline = single_keyword_search(issue, ManifestWorkspace(snapshot, manifest))

    result: dict[str, Any] = {
        "issue": case["instance_id"],
        "repository_commit": snapshot.resolved_commit_sha,
        "ground_truth_relevant_files": case["relevant_files"],
        "single_search_keyword": baseline["keyword"],
        "single_search_hits": baseline["hits"],
        "agent_located_files": None,
        "agent_tool_calls": None,
        "agent_steps": None,
        "duration_seconds": None,
        "citation_validity": None,
        "failure_reason": "agent report not supplied",
    }
    if args.report:
        report = InvestigationReport.model_validate_json(
            args.report.read_text(encoding="utf-8")
        )
        result.update(
            {
                "agent_located_files": sorted(
                    {item.path for item in report.relevant_files}
                    | {item.citation.path for item in report.verified_evidence}
                ),
                "agent_tool_calls": report.metrics.tool_calls,
                "agent_steps": report.metrics.agent_steps,
                "duration_seconds": report.metrics.elapsed_seconds,
                "citation_validity": {
                    "verified": len(report.verified_evidence),
                    "rejected": len(report.rejected_evidence),
                },
                "failure_reason": report.error,
            }
        )
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


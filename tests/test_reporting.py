from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from repoevidence.domain.investigation import (
    InvestigationReport,
    InvestigationStatus,
    IssueDetails,
    RunMetrics,
)
from repoevidence.services.reporting import write_report


def test_report_schema_serialization_and_markdown(tmp_path: Path) -> None:
    report = InvestigationReport(
        run_id="run-1",
        created_at=datetime.now(UTC),
        issue=IssueDetails(title="Example"),
        repository_url="https://github.com/example/repo.git",
        requested_revision="a" * 40,
        resolved_commit_sha="a" * 40,
        snapshot_id="snapshot-1",
        status=InvestigationStatus.INSUFFICIENT_EVIDENCE,
        summary="No validated citation.",
        metrics=RunMetrics(agent_steps=2, tool_calls=1, elapsed_seconds=0.1),
    )
    markdown_path, json_path = write_report(report, tmp_path / "result")
    loaded = InvestigationReport.model_validate_json(json_path.read_text(encoding="utf-8"))
    assert loaded == report
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "insufficient_evidence" in markdown
    assert "Citation validation proves" in markdown


def test_report_artifacts_redact_project_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("REPOEVIDENCE_API_KEY", "secret-key-test")
    report = InvestigationReport(
        run_id="run-redacted",
        created_at=datetime.now(UTC),
        issue=IssueDetails(title="Example"),
        repository_url="https://github.com/example/repo.git",
        requested_revision="a" * 40,
        status=InvestigationStatus.MODEL_ERROR,
        summary="Provider failed",
        error="Provider echoed secret-key-test in an error",
    )
    markdown_path, json_path = write_report(report, tmp_path / "result")
    assert "secret-key-test" not in markdown_path.read_text(encoding="utf-8")
    assert "secret-key-test" not in json_path.read_text(encoding="utf-8")


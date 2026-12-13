from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from repoevidence.domain.investigation import (
    EvidenceCitation,
    EvidenceValidation,
    InvestigationReport,
    InvestigationStatus,
    IssueDetails,
    RetrievalRunInfo,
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
    assert "引用校验只证明" in markdown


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


def test_markdown_uses_chinese_sections_real_issue_title_and_retrieval_metadata(
    tmp_path: Path,
) -> None:
    report = InvestigationReport(
        run_id="run-report-1",
        created_at=datetime.now(UTC),
        issue=IssueDetails(title="L031 should not trigger without a join"),
        repository_url="https://github.com/example/repo.git",
        requested_revision="a" * 40,
        resolved_commit_sha="a" * 40,
        status=InvestigationStatus.COMPLETED,
        summary="已找到相关实现。",
        verified_evidence=[
            EvidenceValidation(
                citation=EvidenceCitation(
                    path="src/rules/L031.sql",
                    start_line=3,
                    end_line=3,
                    symbol="L031._eval",
                    claim="检查 JOIN 条件",
                    quoted_code="value = `literal`",
                ),
                valid=True,
                snapshot_id="snapshot-1",
                resolved_commit_sha="a" * 40,
            )
        ],
        retrieval_info=RetrievalRunInfo(
            requested_mode="hybrid",
            effective_mode="bm25",
            initial_retrieval_status="completed",
            snapshot_cache_status="snapshot_cache_hit",
            rerank_requested=True,
            rerank_applied=False,
            warnings=["Dense 模型不可用，已降级"],
        ),
    )
    markdown_path, json_path = write_report(report, tmp_path)
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "## 调查摘要" in markdown
    assert "L031 should not trigger without a join" in markdown
    assert "## 检索运行信息" in markdown
    assert "hybrid" in markdown and "bm25" in markdown
    assert "未记录" in markdown
    assert "snapshot_cache_hit" in markdown
    assert "```sql" in markdown
    assert "value = `literal`" in markdown
    assert json_path.read_text(encoding="utf-8").startswith("{")


def test_legacy_report_marks_retrieval_metadata_unrecorded(tmp_path: Path) -> None:
    report = InvestigationReport(
        run_id="legacy-run",
        created_at=datetime.now(UTC),
        issue=IssueDetails(title="Legacy issue"),
        repository_url="https://github.com/example/repo.git",
        requested_revision="a" * 40,
        status=InvestigationStatus.INSUFFICIENT_EVIDENCE,
        summary="旧报告。",
    )
    markdown_path, _ = write_report(report, tmp_path)
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "旧报告未记录检索配置、索引或缓存状态。" in markdown


def test_markdown_uses_longer_fence_for_source_with_backticks_and_utf8(tmp_path: Path) -> None:
    report = InvestigationReport(
        run_id="run-chinese-code",
        created_at=datetime.now(UTC),
        issue=IssueDetails(title="中文标题：错误仍然存在"),
        repository_url="https://github.com/example/repo.git",
        requested_revision="a" * 40,
        status=InvestigationStatus.COMPLETED,
        summary="检查已完成。",
        verified_evidence=[
            EvidenceValidation(
                citation=EvidenceCitation(
                    path="src/example.py",
                    start_line=1,
                    end_line=2,
                    claim="原始代码",
                    quoted_code="message = '中文'\n# ```",
                ),
                valid=True,
                snapshot_id="snapshot-1",
                resolved_commit_sha="a" * 40,
            )
        ],
    )
    markdown_path, _ = write_report(report, tmp_path)
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "## Issue 标题（原文）" in markdown
    assert "中文标题：错误仍然存在" in markdown
    assert "````python\nmessage = '中文'\n# ```\n````" in markdown


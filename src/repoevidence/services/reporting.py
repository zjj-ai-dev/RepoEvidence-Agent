"""Serialize validated reports to JSON and human-readable Markdown."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from repoevidence.domain.investigation import EvidenceValidation, InvestigationReport


def _section_list(values: list[str], empty: str = "None recorded.") -> str:
    return "\n".join(f"- {value}" for value in values) if values else empty


def _code_fence(code: str) -> str:
    fence = "````" if "```" in code else "```"
    return f"{fence}python\n{code}\n{fence}"


def _render_evidence(item: EvidenceValidation) -> str:
    citation = item.citation
    heading = f"### `{citation.path}:{citation.start_line}-{citation.end_line}`"
    symbol = f" (`{citation.symbol}`)" if citation.symbol else ""
    return (
        f"{heading}{symbol}\n\n"
        f"Claim: {citation.claim}\n\n"
        f"Snapshot: `{item.snapshot_id}` at `{item.resolved_commit_sha}`\n\n"
        f"{_code_fence(item.normalized_quoted_code or citation.quoted_code)}"
    )


def render_markdown(report: InvestigationReport) -> str:
    verified = (
        "\n\n".join(_render_evidence(item) for item in report.verified_evidence)
        or "No model-proposed citation passed deterministic validation."
    )
    rejected = (
        "\n".join(
            f"- `{item.citation.path}:{item.citation.start_line}-{item.citation.end_line}`: "
            f"{'; '.join(item.reasons)}"
            for item in report.rejected_evidence
        )
        or "None."
    )
    relevant = (
        "\n".join(
            f"- `{item.path}`"
            f"{f' — `{item.symbol}`' if item.symbol else ''}: {item.reason}"
            for item in report.relevant_files
        )
        or "None validated."
    )
    usage = report.metrics.token_usage
    usage_text = (
        f"prompt={usage.prompt_tokens}, completion={usage.completion_tokens}, "
        f"total={usage.total_tokens}"
        if usage
        else "not provided by model service"
    )
    issue_reference = str(report.issue.url) if report.issue.url else report.issue.title
    error = f"\n\nExecution error: `{report.error}`" if report.error else ""
    return f"""# RepoEvidence Investigation Report

- Run ID: `{report.run_id}`
- Issue: {issue_reference}
- Repository: `{report.repository_url}`
- Requested revision: `{report.requested_revision}`
- Resolved commit: `{report.resolved_commit_sha or 'not resolved'}`
- Snapshot ID: `{report.snapshot_id or 'not created'}`
- Execution mode: **{report.execution_mode.value}**
- Model: `{report.model or 'not available'}`
- Status: **{report.status.value}**

## Summary

{report.summary}{error}

## Relevant Files and Symbols

{relevant}

## Verified Evidence

{verified}

## Rejected Evidence

{rejected}

## Findings Supported by Verified Evidence

{_section_list(report.findings_supported_by_evidence)}

## Unverified Root Cause Hypotheses

{_section_list(report.unverified_root_cause_hypotheses)}

## Missing Information

{_section_list(report.missing_information)}

## Suggested Verification Steps

{_section_list(report.suggested_verification_steps)}

## Run Metrics

- Agent steps: {report.metrics.agent_steps}
- Model calls: {report.metrics.model_calls}
- Tool calls: {report.metrics.tool_calls}
- Tool errors: {report.metrics.tool_errors}
- Elapsed: {report.metrics.elapsed_seconds:.3f} seconds
- Token usage: {usage_text}

> Citation validation proves that paths, ranges, symbols, and quoted text match
> this snapshot. It does not prove that a hypothesis is the true root cause.
"""


def write_report(report: InvestigationReport, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "report.json"
    markdown_path = output_dir / "report.md"
    secrets = tuple(
        value
        for name in ("REPOEVIDENCE_API_KEY", "GITHUB_TOKEN")
        if (value := os.getenv(name))
    )

    def redact(value: Any) -> Any:
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "[REDACTED]")
        elif isinstance(value, list):
            value = [redact(item) for item in value]
        elif isinstance(value, dict):
            value = {key: redact(item) for key, item in value.items()}
        return value

    serialized = json.dumps(redact(report.model_dump(mode="json")), ensure_ascii=False, indent=2)
    markdown = render_markdown(report)
    for secret in secrets:
        markdown = markdown.replace(secret, "[REDACTED]")
    json_path.write_text(serialized, encoding="utf-8")
    markdown_path.write_text(markdown, encoding="utf-8")
    return markdown_path, json_path

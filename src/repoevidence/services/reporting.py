"""Serialize validated reports to JSON and human-readable Markdown."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from repoevidence.domain.investigation import EvidenceValidation, InvestigationReport


def _section_list(values: list[str], empty: str = "无。") -> str:
    return "\n".join(f"- {value}" for value in values) if values else empty


def _code_fence(code: str, language: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{code}\n{fence}"


def _source_language(path: str) -> str:
    suffix = Path(path).suffix.lower()
    return {
        ".py": "python",
        ".pyi": "python",
        ".js": "javascript",
        ".jsx": "jsx",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".sql": "sql",
        ".sh": "bash",
        ".ps1": "powershell",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
    }.get(suffix, "text")


def _render_evidence(item: EvidenceValidation) -> str:
    citation = item.citation
    heading = f"### `{citation.path}:{citation.start_line}-{citation.end_line}`"
    symbol = f" (`{citation.symbol}`)" if citation.symbol else ""
    code = item.normalized_quoted_code or citation.quoted_code
    code_block = _code_fence(code, _source_language(citation.path))
    return (
        f"{heading}{symbol}\n\n"
        f"主张：{citation.claim}\n\n"
        f"Snapshot：`{item.snapshot_id}`，Commit：`{item.resolved_commit_sha}`\n\n"
        f"{code_block}"
    )


def _retrieval_lines(report: InvestigationReport) -> list[str]:
    retrieval = report.retrieval_info
    if retrieval is None:
        return ["旧报告未记录检索配置、索引或缓存状态。"]

    def shown(value: object) -> str:
        return "未记录" if value is None else str(value)

    return [
        f"- 请求模式：{shown(retrieval.requested_mode)}",
        f"- 实际模式：{shown(retrieval.effective_mode)}",
        f"- 检索实际执行：{shown(retrieval.retrieval_execution_status)}，"
        f"成功 {shown(retrieval.retrieval_success_count)} / "
        f"尝试 {shown(retrieval.retrieval_query_count)} 次",
        f"- 初始召回：{shown(retrieval.initial_retrieval_status)}",
        f"- 初始候选数：{shown(retrieval.initial_retrieval_candidate_count)}",
        f"- 初始召回耗时：{shown(retrieval.initial_retrieval_elapsed_ms)} ms",
        f"- Snapshot 缓存：{shown(retrieval.snapshot_cache_status)}",
        f"- Chunk 缓存命中：{shown(retrieval.chunk_cache_hit)}",
        f"- BM25 索引：{shown(retrieval.bm25_index_status)}",
        f"- Dense 索引：{shown(retrieval.dense_index_status)}",
        f"- Embedding 模型状态 / 加载耗时：{shown(retrieval.embedding_model_status)} / "
        f"{shown(retrieval.embedding_model_load_ms)} ms",
        f"- 被截断的代码块：{shown(retrieval.dense_truncated_chunk_count)}",
        f"- 被截断的查询：{shown(retrieval.dense_query_truncated_count)}",
        f"- Rerank 请求/实际应用：{shown(retrieval.rerank_requested)} / "
        f"{shown(retrieval.rerank_applied)}",
        f"- Rerank 耗时：{shown(retrieval.rerank_elapsed_ms)} ms",
        f"- Embedding 模型 / revision：{shown(retrieval.embedding_model_id)} / "
        f"{shown(retrieval.embedding_revision)}",
        f"- Reranker 模型 / revision：{shown(retrieval.reranker_model_id)} / "
        f"{shown(retrieval.reranker_revision)}",
        f"- 检索警告：{'; '.join(retrieval.warnings) if retrieval.warnings else '无'}",
    ]


def render_markdown(report: InvestigationReport) -> str:
    verified = (
        "\n\n".join(_render_evidence(item) for item in report.verified_evidence)
        or "没有模型提交的引用通过确定性校验。"
    )
    rejected = (
        "\n".join(
            f"- `{item.citation.path}:{item.citation.start_line}-{item.citation.end_line}`："
            f"{'; '.join(item.reasons)}"
            for item in report.rejected_evidence
        )
        or "无。"
    )
    relevant = (
        "\n".join(
            f"- `{item.path}`"
            f"{f' — `{item.symbol}`' if item.symbol else ''}：{item.reason}"
            for item in report.relevant_files
        )
        or "无已验证的相关文件。"
    )
    usage = report.metrics.token_usage
    usage_text = (
        f"提示={usage.prompt_tokens}，生成={usage.completion_tokens}，总计={usage.total_tokens}"
        if usage
        else "模型服务未提供"
    )
    issue_reference = str(report.issue.url) if report.issue.url else "未提供 Issue URL"
    error = f"\n\n执行错误：`{report.error}`" if report.error else ""
    return f"""# RepoEvidence 调查报告

- Run ID：`{report.run_id}`
- 仓库：`{report.repository_url}`
- Issue URL：{issue_reference}
- 请求 Commit：`{report.requested_revision}`
- 固定 Commit：`{report.resolved_commit_sha or '未解析'}`
- Snapshot ID：`{report.snapshot_id or '未创建'}`
- 执行模式：**{report.execution_mode.value}**
- 模型：`{report.model or '不可用'}`
- 调查状态：**{report.status.value}**

## Issue 标题（原文）

> {report.issue.title}

## 调查摘要

{report.summary}{error}

## 相关文件与符号

{relevant}

## 已验证源码证据

{verified}

## 被拒绝的引用

{rejected}

## 有证据支持的发现

{_section_list(report.findings_supported_by_evidence)}

## 未验证的根因假设

{_section_list(report.unverified_root_cause_hypotheses)}

## 缺失信息

{_section_list(report.missing_information)}

## 建议验证步骤

{_section_list(report.suggested_verification_steps)}

## 检索运行信息

{chr(10).join(_retrieval_lines(report))}

## 运行指标

- Agent 步骤：{report.metrics.agent_steps}
- 模型请求：{report.metrics.model_calls}
- 工具调用：{report.metrics.tool_calls}
- 工具错误：{report.metrics.tool_errors}
- 总耗时：{report.metrics.elapsed_seconds:.3f} 秒
- Token 用量：{usage_text}

> 引用校验只证明路径、行号、符号和引用文本与固定 Snapshot 一致，不能单独证明根因假设正确。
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

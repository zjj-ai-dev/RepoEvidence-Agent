"""Structured contracts for issue investigation, evidence, and reports."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

SHA40_PATTERN = r"^[0-9a-fA-F]{40}$"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class InvestigationStatus(StrEnum):
    COMPLETED = "completed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    STEP_LIMIT = "step_limit"
    LOOP_STALLED = "loop_stalled"
    MODEL_ERROR = "model_error"
    TOOL_ERROR = "tool_error"
    CANCELLED = "cancelled"


class DraftStatus(StrEnum):
    COMPLETED = "completed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class ExecutionMode(StrEnum):
    ONLINE_MODEL = "online_model"
    OFFLINE_FAKE_PROVIDER = "offline_fake_provider"


class IssueDetails(StrictModel):
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=100_000)
    url: HttpUrl | None = None


class InvestigationRequest(StrictModel):
    issue: IssueDetails
    repository_url: HttpUrl
    requested_revision: str = Field(pattern=SHA40_PATTERN)

    @field_validator("requested_revision")
    @classmethod
    def normalize_commit(cls, value: str) -> str:
        return value.lower()


class SymbolLocation(StrictModel):
    path: str
    symbol: str
    qualified_name: str
    kind: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class EvidenceCitation(StrictModel):
    # Source quotations are byte-for-byte evidence after newline normalization;
    # global whitespace stripping would silently corrupt indentation.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    symbol: str | None = None
    claim: str = Field(min_length=1, max_length=4_000)
    quoted_code: str = Field(min_length=1, max_length=40_000)

    @field_validator("path", "claim", "symbol")
    @classmethod
    def strip_metadata(cls, value: str | None) -> str | None:
        return value.strip() if isinstance(value, str) else value

    @field_validator("quoted_code")
    @classmethod
    def reject_blank_quote(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("quoted_code must not be blank")
        return value


class RelevantCode(StrictModel):
    path: str
    symbol: str | None = None
    reason: str = Field(min_length=1, max_length=2_000)


class DraftFinding(StrictModel):
    text: str = Field(min_length=1, max_length=4_000)
    evidence_indices: list[int] = Field(min_length=1, max_length=20)


class AgentInvestigationDraft(StrictModel):
    status: DraftStatus
    summary: str = Field(min_length=1, max_length=10_000)
    relevant_files: list[RelevantCode] = Field(default_factory=list, max_length=100)
    evidence: list[EvidenceCitation] = Field(default_factory=list, max_length=100)
    findings: list[DraftFinding] = Field(default_factory=list, max_length=100)
    root_cause_hypotheses: list[str] = Field(default_factory=list, max_length=50)
    missing_information: list[str] = Field(default_factory=list, max_length=50)
    suggested_verification_steps: list[str] = Field(default_factory=list, max_length=50)


class EvidenceValidation(StrictModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    citation: EvidenceCitation
    valid: bool
    reasons: list[str] = Field(default_factory=list)
    snapshot_id: str
    resolved_commit_sha: str
    normalized_quoted_code: str | None = None
    quote_source: str = "model"


class TokenUsage(StrictModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class RunMetrics(StrictModel):
    agent_steps: int = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    tool_errors: int = Field(default=0, ge=0)
    elapsed_seconds: float = Field(default=0.0, ge=0)
    token_usage: TokenUsage | None = None


class RetrievalRunInfo(StrictModel):
    """Observed retrieval configuration and cache/model outcomes for one Run."""

    requested_mode: str | None = None
    effective_mode: str | None = None
    retrieval_execution_status: str | None = None
    retrieval_query_count: int | None = Field(default=None, ge=0)
    retrieval_success_count: int | None = Field(default=None, ge=0)
    initial_retrieval_requested: bool | None = None
    initial_retrieval_status: str | None = None
    initial_retrieval_candidate_count: int | None = Field(default=None, ge=0)
    initial_retrieval_elapsed_ms: int | None = Field(default=None, ge=0)
    snapshot_cache_status: str | None = None
    chunk_cache_hit: bool | None = None
    bm25_index_status: str | None = None
    dense_index_status: str | None = None
    embedding_model_status: str | None = None
    embedding_model_load_ms: int | None = Field(default=None, ge=0)
    dense_truncated_chunk_count: int | None = Field(default=None, ge=0)
    dense_query_truncated_count: int | None = Field(default=None, ge=0)
    rerank_requested: bool | None = None
    rerank_applied: bool | None = None
    rerank_elapsed_ms: int | None = Field(default=None, ge=0)
    embedding_model_id: str | None = None
    embedding_revision: str | None = None
    reranker_model_id: str | None = None
    reranker_revision: str | None = None
    warnings: list[str] = Field(default_factory=list, max_length=10)


class InvestigationReport(StrictModel):
    run_id: str
    created_at: datetime
    issue: IssueDetails
    repository_url: HttpUrl
    requested_revision: str
    resolved_commit_sha: str | None = None
    snapshot_id: str | None = None
    execution_mode: ExecutionMode = ExecutionMode.ONLINE_MODEL
    model: str | None = None
    status: InvestigationStatus
    summary: str
    relevant_files: list[RelevantCode] = Field(default_factory=list)
    verified_evidence: list[EvidenceValidation] = Field(default_factory=list)
    rejected_evidence: list[EvidenceValidation] = Field(default_factory=list)
    findings_supported_by_evidence: list[str] = Field(default_factory=list)
    unverified_root_cause_hypotheses: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    suggested_verification_steps: list[str] = Field(default_factory=list)
    metrics: RunMetrics = Field(default_factory=RunMetrics)
    retrieval_info: RetrievalRunInfo | None = None
    error: str | None = None


"""HTTP request and response contracts for the local Web application."""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from repoevidence.domain.investigation import SHA40_PATTERN, InvestigationStatus

RUN_ID_PATTERN = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{10}$")


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class RunPhase(StrEnum):
    ACCEPTED = "accepted"
    FETCHING_ISSUE = "fetching_issue"
    SNAPSHOT = "snapshot"
    MANIFEST = "manifest"
    INDEXING = "indexing"
    AGENT = "agent"
    EVIDENCE_VALIDATION = "evidence_validation"
    REPORTING = "reporting"
    FINISHED = "finished"


class IssueUrlInput(ApiModel):
    kind: Literal["url"]
    url: HttpUrl

    @model_validator(mode="after")
    def validate_public_github_issue(self) -> IssueUrlInput:
        parsed = urlparse(str(self.url))
        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise ValueError("Issue URL must be a public GitHub HTTPS URL")
        if parsed.username or parsed.password or parsed.port or parsed.query or parsed.fragment:
            raise ValueError("Issue URL must not contain credentials, port, query, or fragment")
        if not re.fullmatch(
            r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*/?",
            parsed.path,
        ):
            raise ValueError("Issue URL must look like /owner/repository/issues/123")
        return self


class IssueTextInput(ApiModel):
    kind: Literal["text"]
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=100_000)


IssueInput = Annotated[IssueUrlInput | IssueTextInput, Field(discriminator="kind")]


class CreateInvestigationRequest(ApiModel):
    repository_url: HttpUrl
    commit: str = Field(pattern=SHA40_PATTERN)
    issue: IssueInput
    max_steps: int = Field(default=12, ge=2, le=30)
    format_retries: int = Field(default=1, ge=0, le=1)
    max_model_requests: int = Field(default=16, ge=1, le=40)
    rerank: bool = False
    retrieval_mode: Literal["bm25", "dense", "hybrid"] = "bm25"
    initial_retrieval: bool = False

    @model_validator(mode="after")
    def validate_repository(self) -> CreateInvestigationRequest:
        parsed = urlparse(str(self.repository_url))
        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise ValueError("Repository URL must be a public GitHub HTTPS URL")
        if parsed.username or parsed.password or parsed.port:
            raise ValueError("Repository URL must not contain credentials or a custom port")
        if parsed.query or parsed.fragment:
            raise ValueError("Repository URL must not contain a query or fragment")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) != 2 or not all(
            re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts
        ):
            raise ValueError("Repository URL must identify one GitHub owner/repository")
        self.commit = self.commit.lower()
        return self


class CreateInvestigationResponse(ApiModel):
    run_id: str
    investigation_id: str | None = None
    state: RunState
    status_url: str
    events_url: str


class InvestigationRun(ApiModel):
    run_id: str
    state: RunState
    phase: RunPhase
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    repository_url: str
    commit: str
    issue_kind: str
    issue_reference: str
    outcome: InvestigationStatus | None = None
    end_reason: str | None = None
    error: str | None = None
    last_sequence: int = 0
    report_available: bool = False


class InvestigationRunList(ApiModel):
    items: list[InvestigationRun]


class CancelResponse(ApiModel):
    run_id: str
    state: RunState


class HealthResponse(ApiModel):
    status: Literal["ok", "degraded"]
    model_configured: bool
    active_runs: int
    queued_runs: int


class SourceResponse(ApiModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    run_id: str
    snapshot_id: str
    commit: str
    path: str
    start_line: int
    end_line: int
    source: str


class CreateWorkspaceRequest(ApiModel):
    name: str | None = Field(default=None, max_length=120)
    repository_url: HttpUrl


class RenameRequest(ApiModel):
    name: str = Field(min_length=1, max_length=160)


class WorkspaceInvestigationRequest(ApiModel):
    name: str | None = Field(default=None, max_length=160)
    commit: str = Field(pattern=SHA40_PATTERN)
    issue: IssueInput
    max_steps: int = Field(default=12, ge=2, le=30)
    format_retries: int = Field(default=1, ge=0, le=1)
    max_model_requests: int = Field(default=16, ge=1, le=40)
    rerank: bool = False
    retrieval_mode: Literal["bm25", "dense", "hybrid"] = "bm25"
    initial_retrieval: bool = False


class Workspace(ApiModel):
    id: str
    name: str
    repository_url: str
    created_at: datetime
    updated_at: datetime
    investigation_count: int = 0
    origin: Literal["user", "legacy"] = "user"


class WorkspaceList(ApiModel):
    items: list[Workspace]


class WorkspaceInvestigation(InvestigationRun):
    investigation_id: str
    latest_attempt_run_id: str
    current_report_run_id: str | None = None
    name: str
    workspace_id: str
    name_updated_at: datetime
    parameters_source: str


class WorkspaceInvestigationList(ApiModel):
    items: list[WorkspaceInvestigation]


class InvestigationParameters(ApiModel):
    run_id: str
    investigation_id: str | None = None
    workspace_id: str
    name: str
    parameters_source: str
    parameters: WorkspaceInvestigationRequest


class DeleteResponse(ApiModel):
    deleted: bool
    message: str


class MigrationStatus(ApiModel):
    workspaces: int
    investigations: int
    warnings: int

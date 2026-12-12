from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class RepositorySpec(BaseModel):
    """Describe a repository version requested for analysis."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    repository_url: HttpUrl
    revision: str | None = Field(
        default=None,
        min_length=1,
        description="Git branch,tag, or commit to analyze"
    )


class RepositorySnapshot(BaseModel):
    """Describe a locally materialized repository at a fixed commit."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    snapshot_id: str
    repository_url: HttpUrl
    requested_revision: str | None = None
    resolved_commit_sha: str = Field(min_length=1)
    local_path: Path
    created_at: datetime


class FileKind(StrEnum):
    """Role of a file inside a repository."""

    SOURCE = "source"
    TEST = "test"
    DOCUMENTATION = "documentation"
    CONFIG = "config"
    OTHER = "other"


class RepositoryFile(BaseModel):
    """Describe a repository file selected for analysis."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    relative_path: Path
    kind: FileKind
    language: str | None = None
    size_bytes: int = Field(ge=0)


class SnapshotManifest(BaseModel):
    """Files selected from a fixed repository snapshot."""

    snapshot_id: str
    resolved_commit_sha: str

    tracked_file_count: int = Field(ge=0)

    files: list[RepositoryFile] = Field(default_factory=list)

    skipped_by_reason: dict[str, int] = Field(
        default_factory=dict
    )
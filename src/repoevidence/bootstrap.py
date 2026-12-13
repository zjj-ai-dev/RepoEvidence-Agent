"""Shared composition root for CLI and FastAPI investigations."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from repoevidence.config import Settings
from repoevidence.domain.investigation import ExecutionMode
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.services.code_retrieval import RerankerConfig
from repoevidence.services.dense_retrieval import DenseConfig
from repoevidence.services.investigation_service import InvestigationService
from repoevidence.services.repository_file_scanner import RepositoryFileScanner
from repoevidence.services.repository_snapshot_service import RepositorySnapshotService
from repoevidence.vendor.green_agent.llm import create_provider


@dataclass(frozen=True)
class RuntimePaths:
    snapshots_root: Path = Path(".repoevidence/snapshots")
    results_root: Path = Path("results")
    index_cache_root: Path = Path(".repoevidence/indexes")
    model_cache_root: Path = Path(".repoevidence/models")
    database_path: Path | None = None

    @classmethod
    def from_environment(cls) -> RuntimePaths:
        defaults = cls()
        return cls(
            snapshots_root=Path(
                os.getenv("REPOEVIDENCE_SNAPSHOTS_ROOT", str(defaults.snapshots_root))
            ),
            results_root=Path(os.getenv("REPOEVIDENCE_RESULTS_ROOT", str(defaults.results_root))),
            index_cache_root=Path(
                os.getenv("REPOEVIDENCE_INDEX_CACHE_ROOT", str(defaults.index_cache_root))
            ),
            model_cache_root=Path(
                os.getenv("REPOEVIDENCE_MODEL_CACHE_ROOT", str(defaults.model_cache_root))
            ),
            database_path=(
                Path(os.environ["REPOEVIDENCE_DB_PATH"])
                if os.getenv("REPOEVIDENCE_DB_PATH")
                else None
            ),
        )


def load_settings(project_root: Path | None = None) -> Settings:
    settings = Settings.from_environment(project_root=project_root)
    settings.validate()
    return settings


def build_online_investigation_service(
    *,
    settings: Settings,
    paths: RuntimePaths,
    max_steps: int,
    format_retries: int,
    max_model_requests: int,
    rerank_enabled: bool = False,
    rerank_model: str,
    allow_rerank_download: bool = False,
    git_timeout_seconds: int = 180,
    retrieval_mode: str | None = None,
    initial_retrieval: bool | None = None,
) -> InvestigationService:
    """Create one isolated online service instance for a single run."""

    provider = create_provider(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=settings.model,
        fallbacks=settings.fallback_models,
        log=lambda message: print(f"model: {message}", file=sys.stderr),
        timeout_seconds=settings.request_timeout_seconds,
        max_requests=max_model_requests,
    )
    git_client = GitClient(timeout_seconds=git_timeout_seconds)
    return InvestigationService(
        snapshot_service=RepositorySnapshotService(git_client, paths.snapshots_root),
        scanner=RepositoryFileScanner(git_client),
        provider=provider,
        results_root=paths.results_root,
        max_steps=max_steps,
        format_retries=format_retries,
        max_model_calls=max_steps + format_retries,
        execution_mode=ExecutionMode.ONLINE_MODEL,
        index_cache_root=paths.index_cache_root,
        retrieval_mode=retrieval_mode or os.getenv("REPOEVIDENCE_RETRIEVAL_MODE", "bm25"),
        initial_retrieval=(
            initial_retrieval
            if initial_retrieval is not None
            else os.getenv("REPOEVIDENCE_INITIAL_RETRIEVAL", "false").lower() == "true"
        ),
        retrieval_candidate_count=int(os.getenv("REPOEVIDENCE_RETRIEVAL_CANDIDATES", "30")),
        rrf_k=int(os.getenv("REPOEVIDENCE_RRF_K", "60")),
        dense_config=DenseConfig(
            model_id=os.getenv("REPOEVIDENCE_EMBEDDING_MODEL", DenseConfig.model_id),
            revision=os.getenv("REPOEVIDENCE_EMBEDDING_REVISION", DenseConfig.revision),
            dimension=int(os.getenv("REPOEVIDENCE_EMBEDDING_DIMENSION", "1024")),
            max_sequence_length=int(os.getenv("REPOEVIDENCE_EMBEDDING_MAX_LENGTH", "512")),
            batch_size=int(os.getenv("REPOEVIDENCE_EMBEDDING_BATCH_SIZE", "2")),
            device=os.getenv("REPOEVIDENCE_EMBEDDING_DEVICE", "cpu"),
            normalize_embeddings=os.getenv("REPOEVIDENCE_EMBEDDING_NORMALIZE", "true").lower()
            == "true",
            pooling=os.getenv("REPOEVIDENCE_EMBEDDING_POOLING", "model-defined"),
            max_chunks=int(os.getenv("REPOEVIDENCE_DENSE_MAX_CHUNKS", "20000")),
            max_matrix_bytes=int(os.getenv("REPOEVIDENCE_DENSE_MAX_MATRIX_BYTES", "160000000")),
            cache_folder=paths.model_cache_root,
        ),
        reranker_config=RerankerConfig(
            enabled=rerank_enabled,
            model_name=rerank_model,
            model_revision=os.getenv("REPOEVIDENCE_RERANK_REVISION", RerankerConfig.model_revision),
            cache_folder=paths.model_cache_root,
            local_files_only=not allow_rerank_download,
            max_candidates=int(os.getenv("REPOEVIDENCE_RERANK_CANDIDATES", "20")),
        ),
    )

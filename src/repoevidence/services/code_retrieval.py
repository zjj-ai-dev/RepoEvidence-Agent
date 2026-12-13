"""Manifest-bound code chunking, BM25 retrieval, and optional reranking."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

import bm25s
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from repoevidence.domain.investigation import SymbolLocation
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.cache_lock import cache_lock
from repoevidence.services.dense_retrieval import (
    DenseConfig,
    DenseIndexCache,
    Encoder,
    SentenceTransformerEncoder,
)
from repoevidence.services.execution import InvestigationCancelled
from repoevidence.services.manifest_workspace import ManifestWorkspace, WorkspaceAccessError
from repoevidence.services.repository_identity import repository_identity

CACHE_VERSION = 4
CHUNKING_VERSION = 2
TOKENIZER_VERSION = 1
RETRIEVAL_TEXT_VERSION = 1
DEFAULT_CANDIDATES = 30
HARD_MAX_CANDIDATES = 100
HARD_MAX_TOP_K = 20
MAX_CHUNK_LINES = 120
MAX_CHUNK_CHARS = 12_000
MAX_TOOL_SOURCE_CHARS = 8_000
MAX_TOOL_TOTAL_CHARS = 36_000
DEFAULT_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L6-v2"
DEFAULT_RERANK_REVISION = "233902d25c440f23af6f7d6e94d2946bac0bee0a"

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\W_]+", re.UNICODE)
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


class CodeChunk(BaseModel):
    """One immutable, line-addressable unit from a fixed repository snapshot."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    chunk_id: str
    repository: str
    snapshot_id: str
    commit_sha: str
    manifest_fingerprint: str
    relative_path: str
    language: str
    symbol: str | None = None
    qualified_name: str | None = None
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    chunk_type: str
    source_text: str
    retrieval_text: str


class RetrievalHit(BaseModel):
    """A ranked chunk with independently visible first- and second-stage scores."""

    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk: CodeChunk
    bm25_score: float | None = None
    bm25_rank: int | None = None
    dense_score: float | None = None
    dense_rank: int | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None
    final_score: float
    retrieval_mode: str


class Reranker(Protocol):
    enabled: bool

    def rerank(
        self, query: str, hits: Sequence[RetrievalHit]
    ) -> tuple[list[RetrievalHit], str | None]: ...


def tokenize_code(text: str) -> list[str]:
    """Tokenize prose, paths, snake_case, and camelCase without language stemming."""

    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(text):
        raw = match.group(0)
        lowered = raw.lower()
        tokens.append(lowered)
        for snake_part in raw.split("_"):
            for camel_part in _CAMEL_BOUNDARY_RE.split(snake_part):
                part = camel_part.lower()
                if part and part != lowered:
                    tokens.append(part)
    return tokens


def _chunk_id(
    repository: str,
    commit_sha: str,
    path: str,
    start_line: int,
    end_line: int,
    qualified_name: str | None,
    chunk_type: str,
    manifest_fingerprint: str,
) -> str:
    identity = "\0".join(
        [
            repository,
            commit_sha,
            path,
            str(start_line),
            str(end_line),
            qualified_name or "",
            chunk_type,
            manifest_fingerprint,
        ]
    )
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


def _split_range(lines: list[str], start_line: int, end_line: int) -> list[tuple[int, int, str]]:
    """Split a contiguous line range using both line and character bounds."""

    parts: list[tuple[int, int, str]] = []
    cursor = start_line
    while cursor <= end_line:
        part_end = min(end_line, cursor + MAX_CHUNK_LINES - 1)
        while part_end > cursor:
            text = "\n".join(lines[cursor - 1 : part_end])
            if len(text) <= MAX_CHUNK_CHARS:
                break
            part_end -= 1
        text = "\n".join(lines[cursor - 1 : part_end])
        if len(text) > MAX_CHUNK_CHARS:
            text = text[:MAX_CHUNK_CHARS]
        if text.strip():
            parts.append((cursor, part_end, text))
        cursor = part_end + 1
    return parts


def _language_for_path(path: str) -> str:
    suffix = Path(path).suffix.lower()
    return {
        ".py": "python",
        ".pyi": "python",
        ".js": "javascript",
        ".jsx": "jsx",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
        ".md": "markdown",
        ".rst": "restructuredtext",
        ".sql": "sql",
        ".sh": "shell",
        ".ps1": "powershell",
    }.get(suffix, "text")


def _retrieval_text(
    path: str,
    symbol: str | None,
    qualified_name: str | None,
    chunk_type: str,
    source_text: str,
) -> str:
    metadata = " ".join(
        value for value in [path, symbol, qualified_name, chunk_type] if value
    )
    return f"{metadata}\n{metadata}\n{source_text}"


def _chunk_matches_source(chunk: CodeChunk, source_lines: list[str]) -> bool:
    expected = "\n".join(source_lines[chunk.start_line - 1 : chunk.end_line])
    return chunk.source_text == expected or (
        len(expected) > MAX_CHUNK_CHARS
        and chunk.source_text == expected[:MAX_CHUNK_CHARS]
    )


def _manifest_fingerprint(workspace: ManifestWorkspace) -> str:
    payload = {
        "repository": repository_identity(str(workspace.snapshot.repository_url)),
        "commit_sha": workspace.snapshot.resolved_commit_sha,
        "files": [
            {"path": item.relative_path.as_posix(), "size": item.size_bytes}
            for item in sorted(
                workspace.manifest.files, key=lambda item: item.relative_path.as_posix()
            )
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _direct_children(
    parent: SymbolLocation | None, symbols: Sequence[SymbolLocation], last_line: int
) -> list[SymbolLocation]:
    parent_start = parent.start_line if parent else 1
    parent_end = parent.end_line if parent else last_line
    contained = [
        item
        for item in symbols
        if item is not parent
        and parent_start <= item.start_line
        and item.end_line <= parent_end
        and (parent is None or item.qualified_name.startswith(f"{parent.qualified_name}."))
    ]
    direct: list[SymbolLocation] = []
    for candidate in contained:
        if any(
            other is not candidate
            and other.start_line <= candidate.start_line
            and candidate.end_line <= other.end_line
            and candidate.qualified_name.startswith(f"{other.qualified_name}.")
            for other in contained
        ):
            continue
        direct.append(candidate)
    return sorted(direct, key=lambda item: (item.start_line, item.end_line))


class AstAwareCodeChunker:
    """Create bounded, mostly non-overlapping chunks from manifest-authorized files."""

    def __init__(
        self,
        workspace: ManifestWorkspace,
        ast_service: PythonAstService | None = None,
    ) -> None:
        self.workspace = workspace
        self.ast_service = ast_service or PythonAstService(workspace)
        self.warnings: list[str] = []

    def build(self) -> list[CodeChunk]:
        chunks: list[CodeChunk] = []
        for path in sorted(self.workspace.allowed_paths):
            try:
                normalized, source = self.workspace.read_text(path)
            except WorkspaceAccessError as error:
                self.warnings.append(f"Skipped {path}: {error}")
                continue
            if not source.strip():
                continue
            if normalized.endswith(".py"):
                chunks.extend(self._python_chunks(normalized, source))
            else:
                chunks.extend(self._text_chunks(normalized, source, "text"))
        return chunks

    def _make_chunks(
        self,
        path: str,
        lines: list[str],
        start_line: int,
        end_line: int,
        chunk_type: str,
        symbol: str | None = None,
        qualified_name: str | None = None,
    ) -> list[CodeChunk]:
        made: list[CodeChunk] = []
        repository = repository_identity(str(self.workspace.snapshot.repository_url))
        manifest_fingerprint = _manifest_fingerprint(self.workspace)
        for part_start, part_end, text in _split_range(lines, start_line, end_line):
            made.append(
                CodeChunk(
                    chunk_id=_chunk_id(
                        repository,
                        self.workspace.snapshot.resolved_commit_sha,
                        path,
                        part_start,
                        part_end,
                        qualified_name,
                        chunk_type,
                        manifest_fingerprint,
                    ),
                    repository=repository,
                    snapshot_id=self.workspace.snapshot.snapshot_id,
                    commit_sha=self.workspace.snapshot.resolved_commit_sha,
                    manifest_fingerprint=manifest_fingerprint,
                    relative_path=path,
                    language=_language_for_path(path),
                    symbol=symbol,
                    qualified_name=qualified_name,
                    start_line=part_start,
                    end_line=part_end,
                    chunk_type=chunk_type,
                    source_text=text,
                    retrieval_text=_retrieval_text(
                        path, symbol, qualified_name, chunk_type, text
                    ),
                )
            )
        return made

    def _python_chunks(self, path: str, source: str) -> list[CodeChunk]:
        lines = source.splitlines()
        parsed = self.ast_service.parse_path(path)
        if parsed.error:
            self.warnings.append(f"AST fallback for {path}: {parsed.error}")
            return self._text_chunks(path, source, "python_text")

        symbols = sorted(parsed.symbols, key=lambda item: (item.start_line, item.end_line))
        chunks: list[CodeChunk] = []
        parents: list[SymbolLocation | None] = [None, *symbols]
        for parent in parents:
            start = parent.start_line if parent else 1
            end = parent.end_line if parent else len(lines)
            children = _direct_children(parent, symbols, len(lines))
            ranges: list[tuple[int, int]] = []
            cursor = start
            for child in children:
                if cursor < child.start_line:
                    ranges.append((cursor, child.start_line - 1))
                cursor = max(cursor, child.end_line + 1)
            if cursor <= end:
                ranges.append((cursor, end))

            chunk_type = "module" if parent is None else parent.kind
            for range_start, range_end in ranges:
                chunks.extend(
                    self._make_chunks(
                        path,
                        lines,
                        range_start,
                        range_end,
                        chunk_type,
                        parent.symbol if parent else None,
                        parent.qualified_name if parent else None,
                    )
                )
        return sorted(chunks, key=lambda item: (item.start_line, item.end_line, item.chunk_id))

    def _text_chunks(self, path: str, source: str, chunk_type: str) -> list[CodeChunk]:
        lines = source.splitlines()
        return self._make_chunks(path, lines, 1, len(lines), chunk_type)


class CodeIndexCache:
    """Persist chunks under a commit and manifest-specific cache key."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @staticmethod
    def manifest_fingerprint(workspace: ManifestWorkspace) -> str:
        return _manifest_fingerprint(workspace)

    def path_for(self, workspace: ManifestWorkspace) -> Path:
        fingerprint = self.manifest_fingerprint(workspace)
        return self.root / workspace.snapshot.resolved_commit_sha / f"{fingerprint}.json"

    def index_path_for(self, workspace: ManifestWorkspace) -> Path:
        return self.path_for(workspace).with_suffix(".bm25")

    def load_index(
        self, workspace: ManifestWorkspace, chunks: Sequence[CodeChunk]
    ) -> bm25s.BM25 | None:
        path = self.index_path_for(workspace)
        try:
            metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
            if metadata != {
                "cache_version": CACHE_VERSION,
                "chunking_version": CHUNKING_VERSION,
                "tokenizer_version": TOKENIZER_VERSION,
                "retrieval_text_version": RETRIEVAL_TEXT_VERSION,
                "bm25s_version": bm25s.__version__,
                "chunk_ids": [chunk.chunk_id for chunk in chunks],
            }:
                return None
            index = bm25s.BM25.load(str(path), allow_pickle=False, show_progress=False)
            if index.scores["num_docs"] != len(chunks):
                return None
            return index
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save_index(
        self, workspace: ManifestWorkspace, chunks: Sequence[CodeChunk], index: bm25s.BM25
    ) -> None:
        path = self.index_path_for(workspace)
        temporary = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
        try:
            index.save(str(temporary), allow_pickle=False, show_progress=False)
            (temporary / "metadata.json").write_text(
                json.dumps(
                    {
                        "cache_version": CACHE_VERSION,
                        "chunking_version": CHUNKING_VERSION,
                        "tokenizer_version": TOKENIZER_VERSION,
                        "retrieval_text_version": RETRIEVAL_TEXT_VERSION,
                        "bm25s_version": bm25s.__version__,
                        "chunk_ids": [chunk.chunk_id for chunk in chunks],
                    }
                ),
                encoding="utf-8",
            )
            if path.exists():
                path.rename(path.with_name(f"{path.name}.retired-{uuid4().hex}"))
            temporary.rename(path)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)

    def load(self, workspace: ManifestWorkspace) -> list[CodeChunk] | None:
        path = self.path_for(workspace)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("cache_version") != CACHE_VERSION:
                return None
            if payload.get("chunking_version") != CHUNKING_VERSION:
                return None
            if payload.get("retrieval_text_version") != RETRIEVAL_TEXT_VERSION:
                return None
            if payload.get("commit_sha") != workspace.snapshot.resolved_commit_sha:
                return None
            if payload.get("manifest_fingerprint") != self.manifest_fingerprint(workspace):
                return None
            fingerprint = self.manifest_fingerprint(workspace)
            chunks = [CodeChunk.model_validate(item) for item in payload["chunks"]]
            source_lines_by_path: dict[str, list[str]] = {}
            for chunk in chunks:
                if chunk.relative_path not in source_lines_by_path:
                    normalized, source = workspace.read_text(chunk.relative_path)
                    if normalized != chunk.relative_path:
                        return None
                    source_lines_by_path[chunk.relative_path] = source.splitlines()
            if any(
                chunk.repository
                != repository_identity(str(workspace.snapshot.repository_url))
                or chunk.commit_sha != workspace.snapshot.resolved_commit_sha
                or chunk.manifest_fingerprint != fingerprint
                or chunk.relative_path not in workspace.allowed_paths
                or chunk.language != _language_for_path(chunk.relative_path)
                or chunk.retrieval_text
                != _retrieval_text(
                    chunk.relative_path,
                    chunk.symbol,
                    chunk.qualified_name,
                    chunk.chunk_type,
                    chunk.source_text,
                )
                or chunk.end_line < chunk.start_line
                or chunk.end_line > len(source_lines_by_path[chunk.relative_path])
                or not _chunk_matches_source(chunk, source_lines_by_path[chunk.relative_path])
                or chunk.chunk_id
                != _chunk_id(
                    chunk.repository,
                    chunk.commit_sha,
                    chunk.relative_path,
                    chunk.start_line,
                    chunk.end_line,
                    chunk.qualified_name,
                    chunk.chunk_type,
                    chunk.manifest_fingerprint,
                )
                for chunk in chunks
            ):
                return None
            return [
                item.model_copy(
                    update={
                        "repository": repository_identity(
                            str(workspace.snapshot.repository_url)
                        ),
                        "snapshot_id": workspace.snapshot.snapshot_id,
                    }
                )
                for item in chunks
            ]
        except (OSError, ValueError, KeyError, TypeError, ValidationError):
            return None

    def save(self, workspace: ManifestWorkspace, chunks: Sequence[CodeChunk]) -> Path:
        path = self.path_for(workspace)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "cache_version": CACHE_VERSION,
            "chunking_version": CHUNKING_VERSION,
            "retrieval_text_version": RETRIEVAL_TEXT_VERSION,
            "commit_sha": workspace.snapshot.resolved_commit_sha,
            "manifest_fingerprint": self.manifest_fingerprint(workspace),
            "chunks": [item.model_dump(mode="json") for item in chunks],
        }
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
        return path


@dataclass(frozen=True)
class RerankerConfig:
    enabled: bool = False
    model_name: str = DEFAULT_RERANK_MODEL
    model_revision: str = DEFAULT_RERANK_REVISION
    cache_folder: Path | None = None
    local_files_only: bool = True
    max_length: int = 512
    batch_size: int = 8
    max_candidates: int = 20

    def validate(self) -> None:
        if not 1 <= self.max_length <= 4096:
            raise ValueError("Reranker max_length must be between 1 and 4096")
        if not 1 <= self.batch_size <= 64:
            raise ValueError("Reranker batch_size must be between 1 and 64")
        if not 1 <= self.max_candidates <= 50:
            raise ValueError("Reranker max_candidates must be between 1 and 50")


class CrossEncoderReranker:
    """Lazy optional CrossEncoder with explicit, observable BM25 degradation."""

    _models: dict[tuple[str, str, str, int], Any] = {}
    _model_lock = threading.RLock()

    def __init__(
        self,
        config: RerankerConfig | None = None,
        model_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config or RerankerConfig()
        self.config.validate()
        self.enabled = self.config.enabled
        self._model_factory = model_factory
        self._model: Any = None
        self.last_applied = False
        self.last_elapsed_seconds = 0.0

    def _load(self) -> Any:
        with self._model_lock:
            if self._model is not None:
                return self._model
            key = (
                self.config.model_name,
                self.config.model_revision,
                str(self.config.cache_folder),
                self.config.max_length,
            )
            if self._model_factory is not None:
                self._model = self._model_factory(
                    self.config.model_name,
                    revision=self.config.model_revision,
                    max_length=self.config.max_length,
                    cache_folder=(
                        str(self.config.cache_folder) if self.config.cache_folder else None
                    ),
                    local_files_only=self.config.local_files_only,
                    trust_remote_code=False,
                )
            elif key not in self._models:
                try:
                    from sentence_transformers import CrossEncoder
                except ImportError as error:
                    raise RuntimeError(
                        "sentence-transformers is not installed; install repoevidence[rerank]"
                    ) from error
                self._models[key] = CrossEncoder(
                    self.config.model_name,
                    revision=self.config.model_revision,
                    max_length=self.config.max_length,
                    cache_folder=(
                        str(self.config.cache_folder) if self.config.cache_folder else None
                    ),
                    local_files_only=self.config.local_files_only,
                    trust_remote_code=False,
                )
            else:
                self._model = self._models[key]
            return self._model

    def rerank(
        self, query: str, hits: Sequence[RetrievalHit]
    ) -> tuple[list[RetrievalHit], str | None]:
        started = time.monotonic()
        self.last_applied = False
        if not self.enabled or not hits:
            self.last_elapsed_seconds = time.monotonic() - started
            return list(hits), None
        try:
            with self._model_lock:
                model = self._load()
                selected = list(hits[: self.config.max_candidates])
                remaining = list(hits[self.config.max_candidates :])
                pairs = [
                    [query, _document_text(hit.chunk)[:MAX_CHUNK_CHARS]] for hit in selected
                ]
                raw_scores = model.predict(
                    pairs,
                    batch_size=self.config.batch_size,
                    show_progress_bar=False,
                )
            scored = [
                hit.model_copy(
                    update={
                        "rerank_score": float(score),
                        "final_score": float(score),
                        "retrieval_mode": f"{hit.retrieval_mode}+cross_encoder",
                    }
                )
                for hit, score in zip(selected, raw_scores, strict=True)
            ]
            if not all(math.isfinite(item.final_score) for item in scored):
                raise ValueError("Cross-Encoder returned an invalid score")
            scored.sort(key=lambda item: (-item.final_score, item.chunk.chunk_id))
            ranked = [item.model_copy(update={"rank": rank}) for rank, item in enumerate(scored, 1)]
            tail = [
                item.model_copy(update={"rank": len(ranked) + index})
                for index, item in enumerate(remaining, 1)
            ]
            self.last_applied = bool(scored)
            return ranked + tail, None
        except Exception as error:
            warning = (
                f"Cross-Encoder unavailable; keeping base retrieval order: "
                f"{type(error).__name__}: {error}"
            )
            return list(hits), warning
        finally:
            self.last_elapsed_seconds = time.monotonic() - started


def _document_text(chunk: CodeChunk) -> str:
    return chunk.retrieval_text


def reciprocal_rank_fusion(
    bm25_hits: Sequence[RetrievalHit],
    dense_hits: Sequence[RetrievalHit],
    *,
    k: int = 60,
) -> list[RetrievalHit]:
    if k <= 0:
        raise ValueError("RRF k must be positive")
    combined: dict[str, RetrievalHit] = {}
    scores: dict[str, float] = {}
    for source in (bm25_hits, dense_hits):
        for rank, hit in enumerate(source, 1):
            identifier = hit.chunk.chunk_id
            prior = combined.get(identifier)
            update = {
                "bm25_score": hit.bm25_score
                if hit.bm25_score is not None
                else (prior.bm25_score if prior else None),
                "bm25_rank": rank
                if hit.bm25_score is not None
                else (prior.bm25_rank if prior else None),
                "dense_score": hit.dense_score
                if hit.dense_score is not None
                else (prior.dense_score if prior else None),
                "dense_rank": rank
                if hit.dense_score is not None
                else (prior.dense_rank if prior else None),
            }
            combined[identifier] = hit.model_copy(update=update)
            scores[identifier] = scores.get(identifier, 0) + 1 / (k + rank)
    ranked = sorted(combined, key=lambda identifier: (-scores[identifier], identifier))
    return [
        combined[identifier].model_copy(
            update={
                "rank": rank,
                "rrf_score": scores[identifier],
                "final_score": scores[identifier],
                "retrieval_mode": "hybrid",
            }
        )
        for rank, identifier in enumerate(ranked, 1)
    ]


class CodeRetrievalService:
    """Build a commit-bound BM25 index and serve bounded structured results."""

    def __init__(
        self,
        workspace: ManifestWorkspace,
        *,
        ast_service: PythonAstService | None = None,
        cache_root: Path | None = None,
        candidate_count: int = DEFAULT_CANDIDATES,
        reranker: Reranker | None = None,
        mode: str = "bm25",
        dense_config: DenseConfig | None = None,
        encoder: Encoder | None = None,
        rrf_k: int = 60,
        stop_requested: Callable[[], bool] | None = None,
        progress: Callable[[int, int], None] | None = None,
        model_status: Callable[[str, int | None, str | None], None] | None = None,
    ) -> None:
        if candidate_count <= 0:
            raise ValueError("candidate_count must be positive")
        if rrf_k <= 0 or rrf_k > 1000:
            raise ValueError("rrf_k must be between 1 and 1000")
        self.workspace = workspace
        if mode not in {"bm25", "dense", "hybrid"}:
            raise ValueError("retrieval mode must be bm25, dense, or hybrid")
        self.requested_mode = mode
        self.effective_mode = mode
        self.dense_config = dense_config or DenseConfig()
        self.encoder = encoder
        self.rrf_k = rrf_k
        self.cache_root = cache_root
        self.stop_requested = stop_requested
        self.progress = progress
        self.model_status = model_status
        self.candidate_count = min(candidate_count, HARD_MAX_CANDIDATES)
        self.reranker = reranker or CrossEncoderReranker()
        self.warnings: list[str] = []
        self.rerank_applied_ever = False
        self.rerank_elapsed_seconds = 0.0
        self.dense_query_truncated_count = 0
        self.retrieval_query_count = 0
        self.retrieval_success_count = 0
        self.embedding_model_status = "not_requested" if mode == "bm25" else "not_loaded"
        self.embedding_model_load_ms = 0
        self.chunk_preparation_seconds = 0.0
        self.bm25_preparation_seconds = 0.0
        self.dense_preparation_seconds = 0.0

        cache = CodeIndexCache(cache_root) if cache_root else None
        if cache:
            with cache_lock(cache.path_for(workspace).with_suffix(".lock")):
                self._prepare(cache, ast_service)
        else:
            self._prepare(None, ast_service)

    def _prepare(self, cache: CodeIndexCache | None, ast_service: PythonAstService | None) -> None:
        chunk_started = time.monotonic()
        chunks = cache.load(self.workspace) if cache else None
        self.cache_hit = chunks is not None
        if chunks is None:
            chunker = AstAwareCodeChunker(self.workspace, ast_service)
            chunks = chunker.build()
            self.warnings.extend(chunker.warnings)
            if cache:
                cache.save(self.workspace, chunks)
        self.chunk_preparation_seconds = time.monotonic() - chunk_started
        self.chunks = chunks
        bm25_started = time.monotonic()
        loaded = cache.load_index(self.workspace, chunks) if cache and chunks else None
        self.bm25_index_loaded = loaded is not None
        self._retriever = loaded or bm25s.BM25()
        if chunks and loaded is None:
            self._retriever.index(
                [tokenize_code(_document_text(chunk)) for chunk in chunks],
                show_progress=False,
            )
            if cache:
                cache.save_index(self.workspace, chunks, self._retriever)
        self.bm25_preparation_seconds = time.monotonic() - bm25_started
        self.dense_index = None
        self.dense_index_loaded = False
        if self.requested_mode in {"dense", "hybrid"} and chunks:
            dense_started = time.monotonic()
            try:
                if self.cache_root is None:
                    raise ValueError("Dense retrieval needs an index cache directory")
                config = self.dense_config
                encoder = self.encoder or SentenceTransformerEncoder(
                    config, status_callback=self._on_model_status
                )
                corpus_key = hashlib.sha256(
                    (
                        f"{CACHE_VERSION}:{CHUNKING_VERSION}:{RETRIEVAL_TEXT_VERSION}:"
                        f"{CodeIndexCache.manifest_fingerprint(self.workspace)}"
                    ).encode()
                ).hexdigest()
                self.dense_index, self.dense_index_loaded = DenseIndexCache(
                    self.cache_root, config
                ).prepare(
                    corpus_key,
                    [chunk.chunk_id for chunk in chunks],
                    [_document_text(chunk) for chunk in chunks],
                    encoder,
                    stop=self.stop_requested,
                    progress=self.progress,
                )
                self.encoder = encoder
                truncated = self.dense_index.truncated_document_count
                if truncated:
                    self.warnings.append(
                        f"Dense encoder truncated {truncated} of {len(chunks)} code chunks "
                        f"at max_sequence_length={config.max_sequence_length}; source evidence "
                        "remains the original fixed-commit text."
                    )
            except InvestigationCancelled:
                raise
            except Exception as error:
                self.effective_mode = "bm25"
                self.embedding_model_status = "failed"
                self.warnings.append(
                    f"Dense retrieval unavailable; using BM25: {type(error).__name__}: {error}"
                )
            finally:
                self.dense_preparation_seconds = time.monotonic() - dense_started

    def _on_model_status(
        self, status: str, duration_ms: int | None, error_type: str | None
    ) -> None:
        self.embedding_model_status = status
        if duration_ms is not None:
            self.embedding_model_load_ms = duration_ms
        if self.model_status:
            self.model_status(status, duration_ms, error_type)

    def search(
        self, query: str, top_k: int = 5, *, _count_request: bool = True
    ) -> list[RetrievalHit]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k <= 0:
            raise ValueError("top_k must be a positive integer")
        if _count_request:
            self.retrieval_query_count += 1
        if not self.chunks:
            self.retrieval_success_count += 1
            return []
        requested = min(top_k, HARD_MAX_TOP_K)
        candidate_k = min(max(requested, self.candidate_count), len(self.chunks))
        bm25_hits: list[RetrievalHit] = []
        if self.effective_mode in {"bm25", "hybrid"}:
            query_tokens = tokenize_code(query) or [query.lower()]
            indices, scores = self._retriever.retrieve(
                [query_tokens], k=candidate_k, show_progress=False
            )
            for index, score in zip(indices[0], scores[0], strict=True):
                if not math.isfinite(float(score)) or float(score) <= 0:
                    continue
                rank = len(bm25_hits) + 1
                bm25_hits.append(
                    RetrievalHit(
                        rank=rank,
                        chunk=self.chunks[int(index)],
                        bm25_score=float(score),
                        bm25_rank=rank,
                        final_score=float(score),
                        retrieval_mode="bm25",
                    )
                )
        dense_hits: list[RetrievalHit] = []
        if self.effective_mode in {"dense", "hybrid"} and self.dense_index is not None:
            try:
                vector = self.encoder.encode([query], query=True)
                self.embedding_model_status = "loaded"
                self.embedding_model_load_ms = max(
                    self.embedding_model_load_ms,
                    int(getattr(self.encoder, "last_model_load_ms", 0)),
                )
                truncated_query_count = int(getattr(self.encoder, "last_truncated_count", 0))
                self.dense_query_truncated_count += truncated_query_count
                if truncated_query_count:
                    warning = (
                        "Dense query was truncated to the configured maximum sequence length; "
                        "consider a shorter, focused query."
                    )
                    if warning not in self.warnings:
                        self.warnings.append(warning)
                by_id = {chunk.chunk_id: chunk for chunk in self.chunks}
                for identifier, score, rank in self.dense_index.search(vector[0], candidate_k):
                    dense_hits.append(
                        RetrievalHit(
                            rank=rank,
                            chunk=by_id[identifier],
                            dense_score=score,
                            dense_rank=rank,
                            final_score=score,
                            retrieval_mode="dense",
                        )
                    )
            except Exception as error:
                self.effective_mode = "bm25"
                self.embedding_model_status = "failed"
                self.warnings.append(
                    f"Dense query unavailable; using BM25: {type(error).__name__}: {error}"
                )
                return self.search(query, top_k, _count_request=False)
        if self.effective_mode == "hybrid":
            hits = reciprocal_rank_fusion(bm25_hits, dense_hits, k=self.rrf_k)
        elif self.effective_mode == "dense":
            hits = dense_hits
        else:
            hits = bm25_hits
        reranked, warning = self.reranker.rerank(query, hits)
        self.rerank_applied_ever = self.rerank_applied_ever or self.reranker.last_applied
        self.rerank_elapsed_seconds += self.reranker.last_elapsed_seconds
        if warning and warning not in self.warnings:
            self.warnings.append(warning)
        self.retrieval_success_count += 1
        return reranked[:requested]

    def tool_response(self, query: str, top_k: int = 5) -> dict[str, Any]:
        hits = self.search(query, top_k)
        results: list[dict[str, Any]] = []
        used_chars = 0
        truncated = False
        for hit in hits:
            source = hit.chunk.source_text
            if len(source) > MAX_TOOL_SOURCE_CHARS:
                source = source[:MAX_TOOL_SOURCE_CHARS]
                truncated = True
            remaining = MAX_TOOL_TOTAL_CHARS - used_chars
            if remaining <= 0:
                truncated = True
                break
            if len(source) > remaining:
                source = source[:remaining]
                truncated = True
            used_chars += len(source)
            results.append(
                {
                    "rank": hit.rank,
                    "chunk_id": hit.chunk.chunk_id,
                    "path": hit.chunk.relative_path,
                    "symbol": hit.chunk.qualified_name or hit.chunk.symbol,
                    "start_line": hit.chunk.start_line,
                    "end_line": hit.chunk.end_line,
                    "chunk_type": hit.chunk.chunk_type,
                    "source": source,
                    "bm25_score": hit.bm25_score,
                    "bm25_rank": hit.bm25_rank,
                    "dense_score": hit.dense_score,
                    "dense_rank": hit.dense_rank,
                    "rrf_score": hit.rrf_score,
                    "rerank_score": hit.rerank_score,
                    "final_score": hit.final_score,
                    "retrieval_mode": hit.retrieval_mode,
                    "commit_sha": hit.chunk.commit_sha,
                }
            )
        return {
            "query": query,
            "snapshot_id": self.workspace.snapshot.snapshot_id,
            "commit_sha": self.workspace.snapshot.resolved_commit_sha,
            "requested_retrieval_mode": self.requested_mode,
            "effective_retrieval_mode": self.effective_mode,
            "retrieval_query_count": self.retrieval_query_count,
            "retrieval_success_count": self.retrieval_success_count,
            "rerank_requested": self.reranker.enabled,
            "rerank_applied": any(hit.rerank_score is not None for hit in hits),
            "dense_truncated_chunk_count": (
                self.dense_index.truncated_document_count if self.dense_index else None
            ),
            "embedding_model_status": self.embedding_model_status,
            "embedding_model_load_ms": self.embedding_model_load_ms,
            "dense_query_truncated_count": self.dense_query_truncated_count,
            "results": results,
            "warnings": list(self.warnings),
            "truncated": truncated,
        }

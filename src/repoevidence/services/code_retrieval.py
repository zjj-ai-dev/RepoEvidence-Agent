"""Manifest-bound code chunking, BM25 retrieval, and optional reranking."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import bm25s
from pydantic import BaseModel, ConfigDict, Field

from repoevidence.domain.investigation import SymbolLocation
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.manifest_workspace import ManifestWorkspace, WorkspaceAccessError

CACHE_VERSION = 1
DEFAULT_CANDIDATES = 30
HARD_MAX_CANDIDATES = 100
HARD_MAX_TOP_K = 20
MAX_CHUNK_LINES = 120
MAX_CHUNK_CHARS = 12_000
MAX_TOOL_SOURCE_CHARS = 8_000
MAX_TOOL_TOTAL_CHARS = 36_000
DEFAULT_RERANK_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\W_]+", re.UNICODE)
_CAMEL_BOUNDARY_RE = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
)


class CodeChunk(BaseModel):
    """One immutable, line-addressable unit from a fixed repository snapshot."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    chunk_id: str
    repository: str
    snapshot_id: str
    commit_sha: str
    relative_path: str
    symbol: str | None = None
    qualified_name: str | None = None
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    chunk_type: str
    source_text: str


class RetrievalHit(BaseModel):
    """A ranked chunk with independently visible first- and second-stage scores."""

    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1)
    chunk: CodeChunk
    bm25_score: float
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
    commit_sha: str,
    path: str,
    start_line: int,
    end_line: int,
    qualified_name: str | None,
    chunk_type: str,
) -> str:
    identity = "\0".join(
        [commit_sha, path, str(start_line), str(end_line), qualified_name or "", chunk_type]
    )
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


def _split_range(
    lines: list[str], start_line: int, end_line: int
) -> list[tuple[int, int, str]]:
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
        for part_start, part_end, text in _split_range(lines, start_line, end_line):
            made.append(
                CodeChunk(
                    chunk_id=_chunk_id(
                        self.workspace.snapshot.resolved_commit_sha,
                        path,
                        part_start,
                        part_end,
                        qualified_name,
                        chunk_type,
                    ),
                    repository=str(self.workspace.snapshot.repository_url),
                    snapshot_id=self.workspace.snapshot.snapshot_id,
                    commit_sha=self.workspace.snapshot.resolved_commit_sha,
                    relative_path=path,
                    symbol=symbol,
                    qualified_name=qualified_name,
                    start_line=part_start,
                    end_line=part_end,
                    chunk_type=chunk_type,
                    source_text=text,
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
        payload = {
            "repository": str(workspace.snapshot.repository_url),
            "commit_sha": workspace.snapshot.resolved_commit_sha,
            "files": [
                {
                    "path": item.relative_path.as_posix(),
                    "size": item.size_bytes,
                }
                for item in sorted(
                    workspace.manifest.files, key=lambda item: item.relative_path.as_posix()
                )
            ],
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    def path_for(self, workspace: ManifestWorkspace) -> Path:
        fingerprint = self.manifest_fingerprint(workspace)
        return self.root / workspace.snapshot.resolved_commit_sha / f"{fingerprint}.json"

    def load(self, workspace: ManifestWorkspace) -> list[CodeChunk] | None:
        path = self.path_for(workspace)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("cache_version") != CACHE_VERSION:
                return None
            if payload.get("commit_sha") != workspace.snapshot.resolved_commit_sha:
                return None
            if payload.get("manifest_fingerprint") != self.manifest_fingerprint(workspace):
                return None
            return [
                CodeChunk.model_validate(item).model_copy(
                    update={
                        "repository": str(workspace.snapshot.repository_url),
                        "snapshot_id": workspace.snapshot.snapshot_id,
                    }
                )
                for item in payload["chunks"]
            ]
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, workspace: ManifestWorkspace, chunks: Sequence[CodeChunk]) -> Path:
        path = self.path_for(workspace)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "cache_version": CACHE_VERSION,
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
    cache_folder: Path | None = None
    local_files_only: bool = True
    max_length: int = 512
    batch_size: int = 8


class CrossEncoderReranker:
    """Lazy optional CrossEncoder with explicit, observable BM25 degradation."""

    def __init__(
        self,
        config: RerankerConfig | None = None,
        model_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.config = config or RerankerConfig()
        self.enabled = self.config.enabled
        self._model_factory = model_factory
        self._model: Any = None

    def _load(self) -> Any:
        if self._model is not None:
            return self._model
        factory = self._model_factory
        if factory is None:
            try:
                from sentence_transformers import CrossEncoder
            except ImportError as error:
                raise RuntimeError(
                    "sentence-transformers is not installed; install repoevidence[rerank]"
                ) from error
            factory = CrossEncoder
        self._model = factory(
            self.config.model_name,
            max_length=self.config.max_length,
            cache_folder=(str(self.config.cache_folder) if self.config.cache_folder else None),
            local_files_only=self.config.local_files_only,
        )
        return self._model

    def rerank(
        self, query: str, hits: Sequence[RetrievalHit]
    ) -> tuple[list[RetrievalHit], str | None]:
        if not self.enabled or not hits:
            return list(hits), None
        try:
            model = self._load()
            pairs = [
                [query, _document_text(hit.chunk)[:MAX_CHUNK_CHARS]] for hit in hits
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
                        "retrieval_mode": "bm25+cross_encoder",
                    }
                )
                for hit, score in zip(hits, raw_scores, strict=True)
            ]
            scored.sort(key=lambda item: item.final_score, reverse=True)
            ranked = [
                item.model_copy(update={"rank": rank})
                for rank, item in enumerate(scored, 1)
            ]
            return ranked, None
        except Exception as error:
            warning = (
                "Cross-Encoder unavailable; using BM25 order: "
                f"{type(error).__name__}: {error}"
            )
            return list(hits), warning


def _document_text(chunk: CodeChunk) -> str:
    metadata = " ".join(
        value
        for value in [chunk.relative_path, chunk.symbol, chunk.qualified_name, chunk.chunk_type]
        if value
    )
    return f"{metadata}\n{metadata}\n{chunk.source_text}"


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
    ) -> None:
        if candidate_count <= 0:
            raise ValueError("candidate_count must be positive")
        self.workspace = workspace
        self.candidate_count = min(candidate_count, HARD_MAX_CANDIDATES)
        self.reranker = reranker or CrossEncoderReranker()
        self.warnings: list[str] = []

        cache = CodeIndexCache(cache_root) if cache_root else None
        chunks = cache.load(workspace) if cache else None
        self.cache_hit = chunks is not None
        if chunks is None:
            chunker = AstAwareCodeChunker(workspace, ast_service)
            chunks = chunker.build()
            self.warnings.extend(chunker.warnings)
            if cache:
                try:
                    cache.save(workspace, chunks)
                except OSError as error:
                    self.warnings.append(f"Could not save retrieval cache: {error}")
        self.chunks = chunks
        self._retriever = bm25s.BM25()
        if chunks:
            self._retriever.index(
                [tokenize_code(_document_text(chunk)) for chunk in chunks],
                show_progress=False,
            )

    def search(self, query: str, top_k: int = 5) -> list[RetrievalHit]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if not isinstance(top_k, int) or isinstance(top_k, bool) or top_k <= 0:
            raise ValueError("top_k must be a positive integer")
        if not self.chunks:
            return []
        requested = min(top_k, HARD_MAX_TOP_K)
        candidate_k = min(max(requested, self.candidate_count), len(self.chunks))
        query_tokens = tokenize_code(query)
        if not query_tokens:
            query_tokens = [query.lower()]
        indices, scores = self._retriever.retrieve(
            [query_tokens],
            k=candidate_k,
            show_progress=False,
        )
        hits = [
            RetrievalHit(
                rank=rank,
                chunk=self.chunks[int(index)],
                bm25_score=float(score),
                final_score=float(score),
                retrieval_mode="bm25",
            )
            for rank, (index, score) in enumerate(zip(indices[0], scores[0], strict=True), 1)
        ]
        reranked, warning = self.reranker.rerank(query, hits)
        if warning and warning not in self.warnings:
            self.warnings.append(warning)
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
                    "path": hit.chunk.relative_path,
                    "symbol": hit.chunk.qualified_name or hit.chunk.symbol,
                    "start_line": hit.chunk.start_line,
                    "end_line": hit.chunk.end_line,
                    "chunk_type": hit.chunk.chunk_type,
                    "source": source,
                    "bm25_score": hit.bm25_score,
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
            "results": results,
            "warnings": list(self.warnings),
            "truncated": truncated,
        }

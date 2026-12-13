"""Local, exact code-vector search. No target repository code is executed."""

from __future__ import annotations

import hashlib
import json
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

import numpy as np

from repoevidence.services.cache_lock import cache_lock
from repoevidence.services.execution import InvestigationCancelled

DEFAULT_EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-0.6B"
DEFAULT_EMBEDDING_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
QUERY_INSTRUCTION = (
    "Given a software issue or code investigation question, retrieve source code "
    "snippets relevant to locating and understanding the issue."
)
DENSE_CACHE_VERSION = 2


@dataclass(frozen=True)
class DenseConfig:
    model_id: str = DEFAULT_EMBEDDING_MODEL
    revision: str = DEFAULT_EMBEDDING_REVISION
    dimension: int = 1024
    max_sequence_length: int = 512
    batch_size: int = 2
    device: str = "cpu"
    normalize_embeddings: bool = True
    pooling: str = "model-defined"
    query_instruction: str = QUERY_INSTRUCTION
    max_chunks: int = 20_000
    max_matrix_bytes: int = 160_000_000
    cache_folder: Path | None = None

    def validate(self) -> None:
        if not self.model_id or not self.revision or self.dimension <= 0:
            raise ValueError("Dense model identity and dimension must be configured")
        if not 1 <= self.batch_size <= 64 or not 32 <= self.max_sequence_length <= 8192:
            raise ValueError("Dense batch size or sequence length is outside allowed bounds")
        if self.max_chunks <= 0 or self.max_matrix_bytes <= 0:
            raise ValueError("Dense index limits must be positive")
        if not self.normalize_embeddings or self.pooling != "model-defined":
            raise ValueError("Only normalized vectors with model-defined pooling are supported")
        if not self.query_instruction.strip():
            raise ValueError("Dense query instruction must not be empty")


class Encoder(Protocol):
    def encode(self, texts: list[str], *, query: bool) -> np.ndarray: ...


class SentenceTransformerEncoder:
    """Load only prepared local weights; one model instance is shared by local queries."""

    _models: dict[tuple[str, str, str, str, str], Any] = {}
    _lock = threading.RLock()

    def __init__(
        self,
        config: DenseConfig,
        status_callback: Callable[[str, int | None, str | None], None] | None = None,
    ) -> None:
        config.validate()
        self.config = config
        self.status_callback = status_callback
        self.last_truncated_count = 0
        self.last_model_load_ms = 0

    def _get_model(self) -> Any:
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as error:
            raise RuntimeError("Dense model dependency is not installed") from error
        key = (
            self.config.model_id,
            self.config.revision,
            str(self.config.cache_folder),
            self.config.device,
            str(self.config.max_sequence_length),
        )
        with self._lock:
            if key not in self._models:
                started = time.monotonic()
                if self.status_callback:
                    self.status_callback("loading", None, None)
                try:
                    model = SentenceTransformer(
                        self.config.model_id,
                        revision=self.config.revision,
                        cache_folder=(
                            str(self.config.cache_folder) if self.config.cache_folder else None
                        ),
                        device=self.config.device,
                        trust_remote_code=False,
                        local_files_only=True,
                    )
                    model.max_seq_length = self.config.max_sequence_length
                    self._models[key] = model
                except Exception as error:
                    self.last_model_load_ms = round((time.monotonic() - started) * 1000)
                    if self.status_callback:
                        self.status_callback("error", self.last_model_load_ms, type(error).__name__)
                    raise
                self.last_model_load_ms = round((time.monotonic() - started) * 1000)
                if self.status_callback:
                    self.status_callback("loaded", self.last_model_load_ms, None)
            return self._models[key]

    def load_model(self) -> Any:
        """Explicitly load the pinned local model, for preparation tools and smoke tests."""

        return self._get_model()

    def encode(self, texts: list[str], *, query: bool) -> np.ndarray:
        if not texts:
            return np.empty((0, self.config.dimension), dtype=np.float32)
        with self._lock:
            model = self._get_model()
            prepared = [
                f"Instruct: {self.config.query_instruction}\nQuery: {text}" if query else text
                for text in texts
            ]
            tokenized = model.tokenizer(
                prepared,
                add_special_tokens=True,
                truncation=False,
                padding=False,
            )
            self.last_truncated_count = sum(
                len(token_ids) > self.config.max_sequence_length
                for token_ids in tokenized["input_ids"]
            )
            return np.asarray(
                model.encode(
                    prepared,
                    batch_size=self.config.batch_size,
                    normalize_embeddings=self.config.normalize_embeddings,
                    convert_to_numpy=True,
                    show_progress_bar=False,
                ),
                dtype=np.float32,
            )


def normalize_vectors(matrix: np.ndarray, dimension: int) -> np.ndarray:
    array = np.asarray(matrix, dtype=np.float32)
    if array.ndim != 2 or array.shape[1] != dimension:
        raise ValueError("Dense vector dimension mismatch")
    if not np.all(np.isfinite(array)):
        raise ValueError("Dense vectors contain NaN or infinity")
    norms = np.linalg.norm(array, axis=1)
    if np.any(norms <= 0):
        raise ValueError("Dense vectors contain a zero vector")
    return np.ascontiguousarray(array / norms[:, None], dtype=np.float32)


class DenseIndex:
    def __init__(
        self,
        chunk_ids: list[str],
        matrix: np.ndarray,
        dimension: int,
        truncated_document_count: int = 0,
    ) -> None:
        if len(chunk_ids) != len(set(chunk_ids)) or len(chunk_ids) != len(matrix):
            raise ValueError("Dense index rows must match unique chunk IDs")
        if truncated_document_count < 0 or truncated_document_count > len(chunk_ids):
            raise ValueError("Dense truncation count is outside index bounds")
        self.chunk_ids = chunk_ids
        self.matrix = (
            normalize_vectors(matrix, dimension)
            if len(chunk_ids)
            else np.empty((0, dimension), dtype=np.float32)
        )
        self.dimension = dimension
        self.truncated_document_count = truncated_document_count

    def search(self, query_vector: np.ndarray, top_k: int) -> list[tuple[str, float, int]]:
        if top_k <= 0:
            raise ValueError("top_k must be positive")
        if not self.chunk_ids:
            return []
        query = normalize_vectors(np.asarray(query_vector).reshape(1, -1), self.dimension)[0]
        scores = self.matrix @ query
        positions = sorted(
            range(len(self.chunk_ids)), key=lambda i: (-float(scores[i]), self.chunk_ids[i])
        )[:top_k]
        return [
            (self.chunk_ids[position], float(scores[position]), rank)
            for rank, position in enumerate(positions, 1)
        ]


class DenseIndexCache:
    def __init__(self, root: Path, config: DenseConfig) -> None:
        self.root = root
        self.config = config

    def path_for(self, corpus_key: str) -> Path:
        config_key = hashlib.sha256(
            json.dumps(
                {
                    "model_id": self.config.model_id,
                    "revision": self.config.revision,
                    "dimension": self.config.dimension,
                    "max_sequence_length": self.config.max_sequence_length,
                    "batch_size": self.config.batch_size,
                    "device": self.config.device,
                    "query_instruction": self.config.query_instruction,
                    "normalization": "l2" if self.config.normalize_embeddings else "none",
                    "pooling": self.config.pooling,
                    "cache_version": DENSE_CACHE_VERSION,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        return self.root / "dense" / corpus_key / config_key

    def load(self, corpus_key: str, chunk_ids: list[str]) -> DenseIndex | None:
        path = self.path_for(corpus_key)
        try:
            metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8"))
            if (
                metadata.get("version") != DENSE_CACHE_VERSION
                or metadata.get("chunk_ids") != chunk_ids
                or metadata.get("dimension") != self.config.dimension
                or metadata.get("model_id") != self.config.model_id
                or metadata.get("revision") != self.config.revision
                or metadata.get("max_sequence_length") != self.config.max_sequence_length
                or metadata.get("batch_size") != self.config.batch_size
                or metadata.get("device") != self.config.device
                or metadata.get("normalization")
                != ("l2" if self.config.normalize_embeddings else "none")
                or metadata.get("pooling") != self.config.pooling
                or metadata.get("query_instruction") != self.config.query_instruction
            ):
                return None
            truncated_count = metadata.get("truncated_document_count")
            if (
                not isinstance(truncated_count, int)
                or isinstance(truncated_count, bool)
                or truncated_count < 0
                or truncated_count > len(chunk_ids)
            ):
                return None
            matrix = np.load(path / "embeddings.npy", allow_pickle=False, mmap_mode="r")
            if matrix.shape != (len(chunk_ids), self.config.dimension):
                return None
            digest = hashlib.sha256(np.asarray(matrix).tobytes()).hexdigest()
            if digest != metadata.get("sha256"):
                return None
            return DenseIndex(
                chunk_ids, matrix, self.config.dimension, truncated_document_count=truncated_count
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, corpus_key: str, index: DenseIndex) -> None:
        path = self.path_for(corpus_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
        try:
            temporary.mkdir()
            np.save(temporary / "embeddings.npy", index.matrix, allow_pickle=False)
            (temporary / "metadata.json").write_text(
                json.dumps(
                    {
                        "version": DENSE_CACHE_VERSION,
                        "chunk_ids": index.chunk_ids,
                        "dimension": index.dimension,
                        "model_id": self.config.model_id,
                        "revision": self.config.revision,
                        "max_sequence_length": self.config.max_sequence_length,
                        "batch_size": self.config.batch_size,
                        "device": self.config.device,
                        "normalization": (
                            "l2" if self.config.normalize_embeddings else "none"
                        ),
                        "pooling": self.config.pooling,
                        "query_instruction": self.config.query_instruction,
                        "truncated_document_count": index.truncated_document_count,
                        "sha256": hashlib.sha256(index.matrix.tobytes()).hexdigest(),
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

    def prepare(
        self,
        corpus_key: str,
        chunk_ids: list[str],
        texts: list[str],
        encoder: Encoder,
        *,
        stop: Callable[[], bool] | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> tuple[DenseIndex, bool]:
        self.config.validate()
        if len(chunk_ids) != len(texts):
            raise ValueError("Dense index inputs do not match")
        if (
            len(chunk_ids) > self.config.max_chunks
            or len(chunk_ids) * self.config.dimension * 4 > self.config.max_matrix_bytes
        ):
            raise ValueError("Dense index exceeds configured resource budget")
        path = self.path_for(corpus_key)
        with cache_lock(path.with_suffix(".lock")):
            loaded = self.load(corpus_key, chunk_ids)
            if loaded is not None:
                return loaded, True
            pieces: list[np.ndarray] = []
            truncated_document_count = 0
            group_size = max(self.config.batch_size * 8, 16)
            for start in range(0, len(texts), group_size):
                if stop and stop():
                    raise InvestigationCancelled("Stopped during Dense index preparation")
                pieces.append(encoder.encode(texts[start : start + group_size], query=False))
                truncated_document_count += int(getattr(encoder, "last_truncated_count", 0))
                if progress:
                    progress(min(start + group_size, len(texts)), len(texts))
            if stop and stop():
                raise InvestigationCancelled("Stopped during Dense index preparation")
            matrix = (
                np.concatenate(pieces, axis=0)
                if pieces
                else np.empty((0, self.config.dimension), dtype=np.float32)
            )
            index = DenseIndex(
                chunk_ids,
                matrix,
                self.config.dimension,
                truncated_document_count=truncated_document_count,
            )
            self.save(corpus_key, index)
            return index, False

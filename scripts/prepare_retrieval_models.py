"""Prepare pinned local retrieval models and verify real CPU/GPU inference."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import time
from pathlib import Path
from typing import Any

import numpy as np

from repoevidence.services.code_retrieval import DEFAULT_RERANK_MODEL, DEFAULT_RERANK_REVISION
from repoevidence.services.dense_retrieval import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_REVISION,
    DenseConfig,
    SentenceTransformerEncoder,
    normalize_vectors,
)

MODEL_FILE_PATTERNS = ["*.json", "*.safetensors", "*.txt", "*.model"]


def _model_snapshot(
    model_id: str, revision: str, cache_root: Path, *, local_only: bool
) -> Path:
    try:
        from huggingface_hub import snapshot_download
    except ImportError as error:
        raise RuntimeError(
            "Install repoevidence[hybrid] before preparing retrieval models"
        ) from error
    try:
        location = snapshot_download(
            repo_id=model_id,
            revision=revision,
            cache_dir=str(cache_root),
            allow_patterns=MODEL_FILE_PATTERNS,
            local_files_only=local_only,
        )
    except Exception as error:
        mode = (
            "local model files are missing or incomplete"
            if local_only
            else "model download failed"
        )
        raise RuntimeError(f"{mode} for {model_id}@{revision}: {type(error).__name__}") from error
    return Path(location)


def _snapshot_bytes(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _installed_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _embedding_smoke(config: DenseConfig) -> dict[str, Any]:
    encoder = SentenceTransformerEncoder(config)
    load_started = time.monotonic()
    model = encoder.load_model()
    load_seconds = time.monotonic() - load_started
    documents = [
        "Python function parses an invalid response and raises a clear ValueError.",
        "A renderer lays out a three dimensional mesh using coordinate arrays.",
    ]
    document_started = time.monotonic()
    document_vectors = encoder.encode(documents, query=False)
    document_seconds = time.monotonic() - document_started
    queries = [
        "Where is the function that parses an invalid response and raises ValueError?",
        "如何定位解析无效响应并抛出 ValueError 的函数？",
    ]
    query_started = time.monotonic()
    query_vectors = encoder.encode(queries, query=True)
    query_seconds = time.monotonic() - query_started
    normalized_documents = normalize_vectors(document_vectors, config.dimension)
    normalized_queries = normalize_vectors(query_vectors, config.dimension)
    similarities = normalized_queries @ normalized_documents.T
    tokenizer = model.tokenizer
    document_token_counts = [
        len(item)
        for item in tokenizer(documents, add_special_tokens=True, truncation=False)["input_ids"]
    ]
    query_token_counts = [
        len(item)
        for item in tokenizer(
            [
                f"Instruct: {config.query_instruction}\nQuery: {query}"
                for query in queries
            ],
            add_special_tokens=True,
            truncation=False,
        )["input_ids"]
    ]
    norms = np.concatenate(
        (np.linalg.norm(normalized_documents, axis=1), np.linalg.norm(normalized_queries, axis=1))
    )
    return {
        "model": config.model_id,
        "revision": config.revision,
        "device": config.device,
        "dimension": int(normalized_documents.shape[1]),
        "max_sequence_length": config.max_sequence_length,
        "batch_size": config.batch_size,
        "pooling": config.pooling,
        "normalization": "l2",
        "load_seconds": round(load_seconds, 3),
        "document_encode_seconds": round(document_seconds, 3),
        "query_encode_seconds": round(query_seconds, 3),
        "document_count": len(documents),
        "query_count": len(queries),
        "document_tokens": document_token_counts,
        "query_tokens_with_instruction": query_token_counts,
        "truncated_documents": sum(
            count > config.max_sequence_length for count in document_token_counts
        ),
        "truncated_queries": sum(
            count > config.max_sequence_length for count in query_token_counts
        ),
        "finite": bool(
            np.all(np.isfinite(normalized_documents)) and np.all(np.isfinite(normalized_queries))
        ),
        "non_zero": bool(np.all(norms > 0)),
        "norms": norms.round(4).tolist(),
        "query_document_cosine_scores": similarities.round(4).tolist(),
        "encoder_truncated_inputs_last_batch": encoder.last_truncated_count,
    }


def _reranker_smoke(cache_root: Path, *, local_only: bool) -> dict[str, Any]:
    from sentence_transformers import CrossEncoder

    snapshot = _model_snapshot(
        DEFAULT_RERANK_MODEL,
        DEFAULT_RERANK_REVISION,
        cache_root,
        local_only=local_only,
    )
    load_started = time.monotonic()
    model = CrossEncoder(
        DEFAULT_RERANK_MODEL,
        revision=DEFAULT_RERANK_REVISION,
        cache_folder=str(cache_root),
        local_files_only=True,
        trust_remote_code=False,
        max_length=512,
    )
    load_seconds = time.monotonic() - load_started
    pairs = [
        ["Python error handling", "def handle_error(error): return str(error)"],
        ["Python error handling", "def unrelated(): return 42"],
        ["如何处理 Python 异常", "def handle_error(error): return str(error)"],
        ["如何处理 Python 异常", "def unrelated(): return 42"],
    ]
    predict_started = time.monotonic()
    scores = np.asarray(model.predict(pairs, batch_size=4, show_progress_bar=False))
    predict_seconds = time.monotonic() - predict_started
    if scores.shape != (len(pairs),) or not np.all(np.isfinite(scores)):
        raise RuntimeError("Cross-Encoder smoke inference returned invalid scores")
    return {
        "model": DEFAULT_RERANK_MODEL,
        "revision": DEFAULT_RERANK_REVISION,
        "device": str(model.device),
        "weight_snapshot_bytes": _snapshot_bytes(snapshot),
        "load_seconds": round(load_seconds, 3),
        "predict_seconds": round(predict_seconds, 3),
        "pairs": len(pairs),
        "finite": True,
        "scores": scores.astype(float).round(4).tolist(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-root", type=Path, default=Path(".repoevidence/models"))
    parser.add_argument("--model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--revision", default=DEFAULT_EMBEDDING_REVISION)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--reranker", action="store_true")
    parser.add_argument(
        "--local-only",
        action="store_true",
        help="Do not access the network; fail if the exact pinned weights are not cached.",
    )
    args = parser.parse_args()

    args.cache_root.mkdir(parents=True, exist_ok=True)
    embedding_snapshot = _model_snapshot(
        args.model, args.revision, args.cache_root, local_only=args.local_only
    )
    config = DenseConfig(
        model_id=args.model,
        revision=args.revision,
        device=args.device,
        cache_folder=args.cache_root,
    )
    result: dict[str, Any] = {
        "embedding": _embedding_smoke(config),
        "embedding_weight_snapshot_bytes": _snapshot_bytes(embedding_snapshot),
        "dependency_versions": {
            name: _installed_version(name)
            for name in ("sentence-transformers", "transformers", "torch", "numpy")
        },
    }
    if args.reranker:
        result["reranker"] = _reranker_smoke(args.cache_root, local_only=args.local_only)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

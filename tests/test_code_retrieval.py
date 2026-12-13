from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from repoevidence.agent.readonly_tools import build_readonly_registry
from repoevidence.domain.models import RepositorySnapshot, SnapshotManifest
from repoevidence.services.code_retrieval import (
    AstAwareCodeChunker,
    CodeIndexCache,
    CodeRetrievalService,
    CrossEncoderReranker,
    RerankerConfig,
    reciprocal_rank_fusion,
    tokenize_code,
)
from repoevidence.services.dense_retrieval import DenseConfig, DenseIndex, DenseIndexCache
from repoevidence.services.execution import InvestigationCancelled
from repoevidence.services.manifest_workspace import ManifestWorkspace


def _at_commit(workspace: ManifestWorkspace, sha: str) -> ManifestWorkspace:
    snapshot = RepositorySnapshot(
        snapshot_id=f"snapshot-{sha[:8]}",
        repository_url=workspace.snapshot.repository_url,
        requested_revision=sha,
        resolved_commit_sha=sha,
        local_path=workspace.snapshot.local_path,
        created_at=datetime.now(UTC),
    )
    manifest = SnapshotManifest(
        snapshot_id=snapshot.snapshot_id,
        resolved_commit_sha=sha,
        tracked_file_count=workspace.manifest.tracked_file_count,
        files=workspace.manifest.files,
        skipped_by_reason=workspace.manifest.skipped_by_reason,
    )
    return ManifestWorkspace(snapshot, manifest)


def test_code_tokenizer_keeps_identifiers_and_splits_code_conventions() -> None:
    tokens = tokenize_code("src/http_client.py HTTPClient parse_error NotFoundError")
    assert {"http_client", "http", "client", "parse_error", "parse", "error"} <= set(tokens)
    assert {"not", "found"} <= set(tokens)


def test_ast_chunks_are_bounded_manifest_only_and_non_overlapping(
    manifest_workspace: ManifestWorkspace,
) -> None:
    chunks = AstAwareCodeChunker(manifest_workspace).build()
    paths = {item.relative_path for item in chunks}
    assert ".env" not in paths
    assert paths == {"src/sample.py", "src/broken.py", "docs/guide.md"}
    assert all(len(item.source_text) <= 12_000 for item in chunks)

    sample = [item for item in chunks if item.relative_path == "src/sample.py"]
    assert any(item.qualified_name == "Loader.load" for item in sample)
    assert all(item.language == "python" for item in sample)
    assert all(item.manifest_fingerprint for item in sample)
    assert all(item.source_text in item.retrieval_text for item in sample)
    assert any(item.qualified_name == "Loader.duplicate" for item in sample)
    covered: set[int] = set()
    for item in sample:
        item_lines = set(range(item.start_line, item.end_line + 1))
        assert covered.isdisjoint(item_lines)
        covered.update(item_lines)


def test_chunker_handles_decorated_nested_and_long_functions_without_overlap(
    manifest_workspace: ManifestWorkspace,
) -> None:
    source = "\n".join(
        [
            "@decorate",
            "def outer():",
            "    value = 1",
            "    def inner():",
            "        return value",
            *[f"    value += {index}" for index in range(180)],
            "    return inner()",
        ]
    )
    sample_path = manifest_workspace.root / "src" / "sample.py"
    sample_path.write_text(source, encoding="utf-8")

    chunks = [
        item
        for item in AstAwareCodeChunker(manifest_workspace).build()
        if item.relative_path == "src/sample.py"
    ]
    outer = [item for item in chunks if item.qualified_name == "outer"]
    inner = [item for item in chunks if item.qualified_name == "outer.inner"]
    assert outer and inner
    assert min(item.start_line for item in outer) == 1
    assert all(item.end_line - item.start_line + 1 <= 120 for item in chunks)
    outer_lines = {line for item in outer for line in range(item.start_line, item.end_line + 1)}
    inner_lines = {line for item in inner for line in range(item.start_line, item.end_line + 1)}
    assert outer_lines.isdisjoint(inner_lines)


def test_bm25_retrieval_returns_structured_commit_bound_code(
    manifest_workspace: ManifestWorkspace,
) -> None:
    service = CodeRetrievalService(manifest_workspace, candidate_count=10)
    hits = service.search("Loader classmethod returns loaded marker", top_k=3)
    assert hits
    assert hits[0].chunk.relative_path == "src/sample.py"
    assert hits[0].chunk.qualified_name == "Loader.load"
    assert hits[0].chunk.commit_sha == "a" * 40
    assert hits[0].bm25_score > 0

    result = service.tool_response("Loader classmethod returns loaded marker", top_k=1)
    assert result["commit_sha"] == "a" * 40
    assert result["results"][0]["path"] == "src/sample.py"
    assert 'return "loaded"' in result["results"][0]["source"]


def test_retrieve_code_tool_is_registered_and_manifest_bound(
    manifest_workspace: ManifestWorkspace,
) -> None:
    registry = build_readonly_registry(manifest_workspace)
    definition = registry["retrieve_code"].definition["function"]
    assert definition["parameters"]["additionalProperties"] is False
    result = registry["retrieve_code"].execute({"query": "needle guide", "top_k": 2})
    assert result["results"]
    assert all(item["path"] != ".env" for item in result["results"])


def test_cache_is_reused_only_for_matching_commit_and_manifest(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    cache_root = tmp_path / "indexes"
    first = CodeRetrievalService(manifest_workspace, cache_root=cache_root)
    repeated = CodeRetrievalService(manifest_workspace, cache_root=cache_root)
    same_commit_new_snapshot = _at_commit(manifest_workspace, "a" * 40)
    rebound = CodeRetrievalService(same_commit_new_snapshot, cache_root=cache_root)
    other_workspace = _at_commit(manifest_workspace, "b" * 40)
    other = CodeRetrievalService(other_workspace, cache_root=cache_root)

    assert first.cache_hit is False
    assert repeated.cache_hit is True
    assert rebound.cache_hit is True
    assert {item.snapshot_id for item in rebound.chunks} == {
        same_commit_new_snapshot.snapshot.snapshot_id
    }
    assert other.cache_hit is False
    assert CodeIndexCache(cache_root).path_for(manifest_workspace) != CodeIndexCache(
        cache_root
    ).path_for(other_workspace)
    assert {item.commit_sha for item in other.chunks} == {"b" * 40}
    assert {item.manifest_fingerprint for item in rebound.chunks} == {
        CodeIndexCache(cache_root).manifest_fingerprint(same_commit_new_snapshot)
    }
    assert {item.repository for item in rebound.chunks} == {"https://github.com/example/project"}


def test_corrupt_chunk_cache_cannot_inject_unmanifested_path(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    cache = CodeIndexCache(tmp_path / "indexes")
    CodeRetrievalService(manifest_workspace, cache_root=cache.root)
    path = cache.path_for(manifest_workspace)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["chunks"][0]["relative_path"] = ".env"
    path.write_text(json.dumps(payload), encoding="utf-8")

    rebuilt = CodeRetrievalService(manifest_workspace, cache_root=cache.root)
    assert rebuilt.cache_hit is False
    assert all(chunk.relative_path in manifest_workspace.allowed_paths for chunk in rebuilt.chunks)


def test_corrupt_chunk_cache_cannot_replace_fixed_snapshot_source(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    cache = CodeIndexCache(tmp_path / "indexes")
    CodeRetrievalService(manifest_workspace, cache_root=cache.root)
    path = cache.path_for(manifest_workspace)
    payload = json.loads(path.read_text(encoding="utf-8"))
    original_source = payload["chunks"][0]["source_text"]
    payload["chunks"][0]["source_text"] = "invented source = True"
    payload["chunks"][0]["retrieval_text"] = payload["chunks"][0]["retrieval_text"].replace(
        original_source, "invented source = True"
    )
    path.write_text(json.dumps(payload), encoding="utf-8")

    rebuilt = CodeRetrievalService(manifest_workspace, cache_root=cache.root)
    assert rebuilt.cache_hit is False
    assert all("invented source" not in chunk.source_text for chunk in rebuilt.chunks)


def test_reranker_load_failure_warns_and_preserves_real_bm25_scores(
    manifest_workspace: ManifestWorkspace,
) -> None:
    def fail_factory(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise OSError("model cache is unavailable")

    reranker = CrossEncoderReranker(RerankerConfig(enabled=True), model_factory=fail_factory)
    service = CodeRetrievalService(manifest_workspace, reranker=reranker)
    hits = service.search("Loader loaded", top_k=3)

    assert hits
    assert all(item.retrieval_mode == "bm25" for item in hits)
    assert all(item.rerank_score is None for item in hits)
    assert any("keeping base retrieval order" in warning for warning in service.warnings)


def test_reranker_scores_only_its_bounded_candidate_prefix(
    manifest_workspace: ManifestWorkspace,
) -> None:
    class RecordingCrossEncoder:
        pairs: list[list[str]] = []

        def predict(
            self,
            pairs: list[list[str]],
            *,
            batch_size: int,
            show_progress_bar: bool,
        ) -> np.ndarray:
            del batch_size, show_progress_bar
            self.pairs = pairs
            return np.arange(len(pairs), dtype=np.float32)

    model = RecordingCrossEncoder()
    service = CodeRetrievalService(manifest_workspace)
    hits = service.search("Loader loaded", top_k=10)
    reranker = CrossEncoderReranker(
        RerankerConfig(enabled=True, max_candidates=1), model_factory=lambda *_a, **_k: model
    )
    reranked, warning = reranker.rerank("Loader loaded", hits)
    assert warning is None
    assert len(model.pairs) == 1
    assert len(reranked) == len(hits)
    assert sum(hit.rerank_score is not None for hit in reranked) == 1
    assert reranker.last_applied


def test_reranker_invalid_scores_fall_back_to_base_order(
    manifest_workspace: ManifestWorkspace,
) -> None:
    class InvalidCrossEncoder:
        def predict(
            self,
            pairs: list[list[str]],
            *,
            batch_size: int,
            show_progress_bar: bool,
        ) -> np.ndarray:
            del batch_size, show_progress_bar
            return np.full(len(pairs), np.nan, dtype=np.float32)

    service = CodeRetrievalService(manifest_workspace)
    hits = service.search("Loader loaded", top_k=3)
    before = [item.chunk.chunk_id for item in hits]
    reranker = CrossEncoderReranker(
        RerankerConfig(enabled=True), model_factory=lambda *_args, **_kwargs: InvalidCrossEncoder()
    )
    result, warning = reranker.rerank("Loader loaded", hits)
    assert warning and "invalid score" in warning
    assert [item.chunk.chunk_id for item in result] == before
    assert all(item.rerank_score is None for item in result)
    assert not reranker.last_applied


def test_complete_bm25_index_loads_without_reindexing(
    manifest_workspace: ManifestWorkspace, tmp_path: Path, monkeypatch: Any
) -> None:
    first = CodeRetrievalService(manifest_workspace, cache_root=tmp_path / "indexes")
    query = "Loader classmethod returns loaded marker"
    expected = [(hit.chunk.chunk_id, hit.bm25_score) for hit in first.search(query)]

    def reject_rebuild(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("BM25 index was rebuilt")

    monkeypatch.setattr("bm25s.BM25.index", reject_rebuild)
    second = CodeRetrievalService(manifest_workspace, cache_root=tmp_path / "indexes")
    assert second.cache_hit and second.bm25_index_loaded
    assert [(hit.chunk.chunk_id, hit.bm25_score) for hit in second.search(query)] == expected


def test_dense_matrix_search_cache_and_hybrid_rrf(
    manifest_workspace: ManifestWorkspace, tmp_path: Path
) -> None:
    class Encoder:
        document_calls = 0

        def encode(self, texts: list[str], *, query: bool) -> np.ndarray:
            if query:
                return np.array([[1.0, 0.0]], dtype=np.float32)
            self.document_calls += 1
            return np.array(
                [[1.0, 0.0] if "sample.py" in text else [0.0, 1.0] for text in texts],
                dtype=np.float32,
            )

    encoder = Encoder()
    config = DenseConfig(dimension=2, cache_folder=tmp_path / "models")
    first = CodeRetrievalService(
        manifest_workspace,
        cache_root=tmp_path / "indexes",
        mode="hybrid",
        dense_config=config,
        encoder=encoder,
    )
    hits = first.search("Loader loaded", top_k=5)
    assert first.effective_mode == "hybrid"
    assert hits and any(hit.rrf_score is not None for hit in hits)
    assert any(hit.bm25_rank is not None and hit.dense_rank is not None for hit in hits)
    response = first.tool_response("Loader loaded")
    assert response["effective_retrieval_mode"] == "hybrid"
    assert response["results"][0]["chunk_id"]
    assert encoder.document_calls == 1

    second = CodeRetrievalService(
        manifest_workspace,
        cache_root=tmp_path / "indexes",
        mode="hybrid",
        dense_config=config,
        encoder=encoder,
    )
    assert second.dense_index_loaded
    assert encoder.document_calls == 1

    ranked = DenseIndex(["a", "b"], np.array([[1.0, 0.0], [0.0, 1.0]]), 2).search(
        np.array([1.0, 0.0]), 2
    )
    assert [item[0] for item in ranked] == ["a", "b"]
    assert ranked[0][1] == 1.0
    assert DenseIndexCache(tmp_path / "indexes", config).path_for("x") != (
        DenseIndexCache(tmp_path / "indexes", DenseConfig(dimension=3)).path_for("x")
    )


def test_dense_truncation_is_observable_and_persisted(
    manifest_workspace: ManifestWorkspace, tmp_path: Path
) -> None:
    class TruncatingEncoder:
        last_truncated_count = 0
        document_calls = 0

        def encode(self, texts: list[str], *, query: bool) -> np.ndarray:
            if query:
                self.last_truncated_count = 1
                return np.array([[1.0, 0.0]], dtype=np.float32)
            self.document_calls += 1
            self.last_truncated_count = 1 if self.document_calls == 1 else 0
            return np.tile(np.array([[1.0, 0.0]], dtype=np.float32), (len(texts), 1))

    encoder = TruncatingEncoder()
    cache_root = tmp_path / "indexes"
    first = CodeRetrievalService(
        manifest_workspace,
        cache_root=cache_root,
        mode="dense",
        dense_config=DenseConfig(dimension=2),
        encoder=encoder,
    )
    assert first.dense_index is not None
    assert first.dense_index.truncated_document_count == 1
    assert any("truncated 1 of" in warning for warning in first.warnings)
    response = first.tool_response("Loader")
    assert response["dense_query_truncated_count"] == 1
    assert any("Dense query was truncated" in warning for warning in response["warnings"])

    class RejectEncoder:
        def encode(self, texts: list[str], *, query: bool) -> np.ndarray:
            raise AssertionError("A valid persistent Dense index should be reused")

    second = CodeRetrievalService(
        manifest_workspace,
        cache_root=cache_root,
        mode="dense",
        dense_config=DenseConfig(dimension=2),
        encoder=RejectEncoder(),
    )
    assert second.dense_index_loaded
    assert second.dense_index is not None
    assert second.dense_index.truncated_document_count == 1


def test_dense_configuration_is_part_of_cache_identity(tmp_path: Path) -> None:
    root = tmp_path / "indexes"
    base = DenseConfig(dimension=4)
    assert DenseIndexCache(root, base).path_for("corpus") != DenseIndexCache(
        root, DenseConfig(dimension=4, max_sequence_length=256)
    ).path_for("corpus")
    assert DenseIndexCache(root, base).path_for("corpus") != DenseIndexCache(
        root, DenseConfig(dimension=4, batch_size=4)
    ).path_for("corpus")
    assert DenseIndexCache(root, base).path_for("corpus") != DenseIndexCache(
        root, DenseConfig(dimension=4, device="cuda")
    ).path_for("corpus")
    with pytest.raises(ValueError, match="normalized vectors"):
        DenseConfig(dimension=4, normalize_embeddings=False).validate()


def test_corrupt_dense_matrix_is_rebuilt_without_pickle(
    manifest_workspace: ManifestWorkspace, tmp_path: Path
) -> None:
    class Encoder:
        document_calls = 0

        def encode(self, texts: list[str], *, query: bool) -> np.ndarray:
            if query:
                return np.array([[1.0, 0.0]], dtype=np.float32)
            self.document_calls += 1
            return np.tile(np.array([[1.0, 0.0]], dtype=np.float32), (len(texts), 1))

    root = tmp_path / "indexes"
    encoder = Encoder()
    config = DenseConfig(dimension=2)
    first = CodeRetrievalService(
        manifest_workspace,
        cache_root=root,
        mode="dense",
        dense_config=config,
        encoder=encoder,
    )
    assert first.dense_index is not None
    matrix_path = next((root / "dense").rglob("embeddings.npy"))
    np.save(matrix_path, np.array([[1.0, 0.0]], dtype=np.float32), allow_pickle=False)

    rebuilt = CodeRetrievalService(
        manifest_workspace,
        cache_root=root,
        mode="dense",
        dense_config=config,
        encoder=encoder,
    )
    assert rebuilt.dense_index is not None
    assert not rebuilt.dense_index_loaded
    assert encoder.document_calls == 2


def test_rrf_rank_one_has_correct_score_and_one_sided_candidates(
    manifest_workspace: ManifestWorkspace,
) -> None:
    service = CodeRetrievalService(manifest_workspace)
    hits = service.search("Loader loaded", top_k=2)
    first = hits[0]
    second = hits[1]
    merged = reciprocal_rank_fusion([first, second], [first], k=60)
    assert merged[0].chunk.chunk_id == first.chunk.chunk_id
    assert merged[0].rrf_score == 2 / 61
    assert merged[1].rrf_score == 1 / 62
    assert merged[1].dense_rank is None


def test_dense_rejects_invalid_vectors_and_cancel_does_not_publish(
    manifest_workspace: ManifestWorkspace, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="zero vector"):
        DenseIndex(["a"], np.array([[0.0, 0.0]]), 2)
    with pytest.raises(ValueError, match="NaN"):
        DenseIndex(["a"], np.array([[float("nan"), 1.0]]), 2)
    with pytest.raises(ValueError, match="dimension"):
        DenseIndex(["a"], np.array([[1.0, 0.0]]), 3)

    class NeverEncode:
        def encode(self, texts: list[str], *, query: bool) -> np.ndarray:
            raise AssertionError("Cancelled build must not encode")

    with pytest.raises(InvestigationCancelled):
        CodeRetrievalService(
            manifest_workspace,
            cache_root=tmp_path / "indexes",
            mode="hybrid",
            dense_config=DenseConfig(dimension=2),
            encoder=NeverEncode(),
            stop_requested=lambda: True,
        )
    assert not list((tmp_path / "indexes" / "dense").rglob("embeddings.npy"))


def test_hybrid_reports_real_bm25_fallback_when_encoder_fails(
    manifest_workspace: ManifestWorkspace, tmp_path: Path
) -> None:
    class BrokenEncoder:
        def encode(self, texts: list[str], *, query: bool) -> np.ndarray:
            raise RuntimeError("prepared weights missing")

    service = CodeRetrievalService(
        manifest_workspace,
        cache_root=tmp_path / "indexes",
        mode="hybrid",
        dense_config=DenseConfig(dimension=2),
        encoder=BrokenEncoder(),
    )
    result = service.tool_response("Loader loaded")
    assert result["requested_retrieval_mode"] == "hybrid"
    assert result["effective_retrieval_mode"] == "bm25"
    assert result["results"]
    assert all(hit["dense_score"] is None for hit in result["results"])
    assert any("Dense retrieval unavailable" in warning for warning in result["warnings"])

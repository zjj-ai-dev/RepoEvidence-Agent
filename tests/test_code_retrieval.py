from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repoevidence.agent.readonly_tools import build_readonly_registry
from repoevidence.domain.models import RepositorySnapshot, SnapshotManifest
from repoevidence.services.code_retrieval import (
    AstAwareCodeChunker,
    CodeIndexCache,
    CodeRetrievalService,
    CrossEncoderReranker,
    RerankerConfig,
    tokenize_code,
)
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
    assert {"http_client", "http", "client", "parse_error", "parse", "error"} <= set(
        tokens
    )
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
    outer_lines = {
        line for item in outer for line in range(item.start_line, item.end_line + 1)
    }
    inner_lines = {
        line for item in inner for line in range(item.start_line, item.end_line + 1)
    }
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
    assert "return \"loaded\"" in result["results"][0]["source"]


def test_retrieve_code_tool_is_registered_and_manifest_bound(
    manifest_workspace: ManifestWorkspace,
) -> None:
    registry = build_readonly_registry(manifest_workspace)
    definition = registry["retrieve_code"].definition["function"]
    assert definition["parameters"]["additionalProperties"] is False
    result = registry["retrieve_code"].execute(
        {"query": "needle guide", "top_k": 2}
    )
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


def test_reranker_load_failure_warns_and_preserves_real_bm25_scores(
    manifest_workspace: ManifestWorkspace,
) -> None:
    def fail_factory(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise OSError("model cache is unavailable")

    reranker = CrossEncoderReranker(
        RerankerConfig(enabled=True), model_factory=fail_factory
    )
    service = CodeRetrievalService(manifest_workspace, reranker=reranker)
    hits = service.search("Loader loaded", top_k=3)

    assert hits
    assert all(item.retrieval_mode == "bm25" for item in hits)
    assert all(item.rerank_score is None for item in hits)
    assert any("using BM25 order" in warning for warning in service.warnings)

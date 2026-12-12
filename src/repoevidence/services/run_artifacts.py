"""Persistence helpers for snapshot metadata used by the Web read-only API."""

from __future__ import annotations

from pathlib import Path

from repoevidence.domain.models import RepositorySnapshot, SnapshotManifest


def write_snapshot_artifacts(
    snapshot: RepositorySnapshot,
    manifest: SnapshotManifest,
    output_dir: Path,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "snapshot.json").write_text(
        snapshot.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )
    (output_dir / "manifest.json").write_text(
        manifest.model_dump_json(indent=2), encoding="utf-8", newline="\n"
    )

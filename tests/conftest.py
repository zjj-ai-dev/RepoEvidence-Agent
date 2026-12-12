from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from repoevidence.domain.models import (
    FileKind,
    RepositoryFile,
    RepositorySnapshot,
    SnapshotManifest,
)
from repoevidence.services.manifest_workspace import ManifestWorkspace

PYTHON_SOURCE = """def duplicate():
    return "top"

async def async_load():
    return 1

class Loader:
    @classmethod
    def load(cls):
        return "loaded"

    def duplicate(self):
        return "method"
"""


@pytest.fixture()
def manifest_workspace(tmp_path: Path) -> ManifestWorkspace:
    root = tmp_path / "snapshot"
    (root / "src").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "src" / "sample.py").write_text(PYTHON_SOURCE, encoding="utf-8")
    (root / "src" / "broken.py").write_text("def broken(:\n", encoding="utf-8")
    (root / "docs" / "guide.md").write_text("# Guide\nneedle here\n", encoding="utf-8")
    (root / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
    snapshot = RepositorySnapshot(
        snapshot_id="snapshot-fixture",
        repository_url="https://github.com/example/project.git",
        requested_revision="a" * 40,
        resolved_commit_sha="a" * 40,
        local_path=root,
        created_at=datetime.now(UTC),
    )
    files = [
        RepositoryFile(
            relative_path="src/sample.py",
            kind=FileKind.SOURCE,
            language="python",
            size_bytes=(root / "src" / "sample.py").stat().st_size,
        ),
        RepositoryFile(
            relative_path="src/broken.py",
            kind=FileKind.SOURCE,
            language="python",
            size_bytes=(root / "src" / "broken.py").stat().st_size,
        ),
        RepositoryFile(
            relative_path="docs/guide.md",
            kind=FileKind.DOCUMENTATION,
            size_bytes=(root / "docs" / "guide.md").stat().st_size,
        ),
    ]
    manifest = SnapshotManifest(
        snapshot_id=snapshot.snapshot_id,
        resolved_commit_sha=snapshot.resolved_commit_sha,
        tracked_file_count=4,
        files=files,
        skipped_by_reason={"sensitive": 1},
    )
    return ManifestWorkspace(snapshot, manifest)


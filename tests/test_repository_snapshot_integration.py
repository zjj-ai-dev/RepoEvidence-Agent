from pathlib import Path

import pytest

from repoevidence.domain.models import RepositorySpec
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.services.repository_snapshot_service import (
    RepositorySnapshotService,
)


@pytest.mark.network
def test_create_repository_snapshot_from_public_repository(
    tmp_path: Path,
) -> None:
    git_client = GitClient()

    service = RepositorySnapshotService(
        git_client=git_client,
        snapshot_root=tmp_path / "snapshots",
    )

    spec = RepositorySpec(
        repository_url="https://github.com/octocat/Hello-World.git",
        revision="master",
    )

    snapshot = service.create_snapshot(spec)

    assert snapshot.requested_revision == "master"
    assert snapshot.local_path.exists()
    assert (snapshot.local_path / ".git").exists()
    assert (snapshot.local_path / "README").exists()

    actual_head = git_client.run(
        ["rev-parse", "HEAD"],
        cwd=snapshot.local_path,
    )

    assert actual_head == snapshot.resolved_commit_sha

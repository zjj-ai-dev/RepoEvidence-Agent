import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from repoevidence.domain.models import RepositorySnapshot, RepositorySpec
from repoevidence.infrastructure.git_client import GitClient


class RepositorySnapshotService:
    """Create fixed local snapshots of Git repositories."""

    def __init__(
        self,
        git_client: GitClient,
        snapshot_root: Path,
    ) -> None:
        self.git_client = git_client
        self.snapshot_root = snapshot_root

    def create_snapshot(
        self,
        spec: RepositorySpec,
    ) -> RepositorySnapshot:
        """Clone a repository and materialize the requested revision at a fixed commit."""

        snapshot_id = uuid4().hex
        local_path = self.snapshot_root / snapshot_id

        try:
            self.git_client.clone_repository(
                repository_url=str(spec.repository_url),
                destination=local_path,
            )

            revision = spec.revision or "HEAD"

            commit_sha = self.git_client.resolve_revision(
                repository_path=local_path,
                revision=revision,
            )

            self.git_client.checkout_commit(
                repository_path=local_path,
                commit_sha=commit_sha,
            )

        except Exception:
            if local_path.exists():
                shutil.rmtree(local_path, ignore_errors=True)
            raise

        return RepositorySnapshot(
            snapshot_id=snapshot_id,
            repository_url=spec.repository_url,
            requested_revision=spec.revision,
            resolved_commit_sha=commit_sha,
            local_path=local_path,
            created_at=datetime.now(UTC),
        )
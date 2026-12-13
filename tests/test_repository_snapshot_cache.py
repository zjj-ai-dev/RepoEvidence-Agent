from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from repoevidence.domain.models import RepositorySpec
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.services.execution import InvestigationCancelled
from repoevidence.services.repository_snapshot_service import RepositorySnapshotService


class LocalFixtureGit(GitClient):
    def __init__(self, origin: Path) -> None:
        super().__init__()
        self.origin = origin
        self.clones = 0
        self.counter_lock = threading.Lock()

    def clone_repository(self, repository_url: str, destination: Path) -> None:
        with self.counter_lock:
            self.clones += 1
        super().clone_repository(str(self.origin), destination)
        self.run(["remote", "set-url", "origin", repository_url], cwd=destination)


def _origin(tmp_path: Path) -> tuple[Path, str, str]:
    origin = tmp_path / "origin"
    git = GitClient()
    git.run(["init", str(origin)])
    source = origin / "module.py"
    source.write_text("value = 1\n", encoding="utf-8")
    git.run(["add", "."], cwd=origin)
    git.run(
        ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "first"],
        cwd=origin,
    )
    first = git.run(["rev-parse", "HEAD"], cwd=origin)
    source.write_text("value = 2\n", encoding="utf-8")
    git.run(["add", "."], cwd=origin)
    git.run(
        ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "second"],
        cwd=origin,
    )
    second = git.run(["rev-parse", "HEAD"], cwd=origin)
    return origin, first, second


def test_snapshot_cache_reuses_only_same_repository_and_commit(tmp_path: Path) -> None:
    origin, first_sha, second_sha = _origin(tmp_path)
    git = LocalFixtureGit(origin)
    service = RepositorySnapshotService(git, tmp_path / "snapshots")
    first_spec = RepositorySpec(
        repository_url="https://github.com/example/project.git", revision=first_sha
    )
    first = service.create_snapshot(first_spec)
    assert service.last_cache_status == "snapshot_cache_miss"
    repeated = service.create_snapshot(first_spec)
    assert service.last_cache_status == "snapshot_cache_hit"
    assert repeated.local_path == first.local_path
    assert repeated.snapshot_id != first.snapshot_id
    assert git.clones == 1

    second = service.create_snapshot(first_spec.model_copy(update={"revision": second_sha}))
    assert second.local_path != first.local_path
    other = service.create_snapshot(
        first_spec.model_copy(update={"repository_url": "https://github.com/other/project.git"})
    )
    assert other.local_path != first.local_path
    assert git.clones == 3
    assert (first.local_path / "module.py").read_text(encoding="utf-8") == "value = 1\n"


def test_snapshot_cache_detects_changed_worktree_and_parallel_build(tmp_path: Path) -> None:
    origin, first_sha, _ = _origin(tmp_path)
    git = LocalFixtureGit(origin)
    service = RepositorySnapshotService(git, tmp_path / "snapshots")
    spec = RepositorySpec(
        repository_url="https://github.com/example/project.git", revision=first_sha
    )
    with ThreadPoolExecutor(max_workers=4) as pool:
        snapshots = list(pool.map(service.create_snapshot, [spec] * 4))
    assert git.clones == 1
    assert len({item.local_path for item in snapshots}) == 1

    path = snapshots[0].local_path / "module.py"
    path.write_text("value = 'corrupt'\n", encoding="utf-8")
    rebuilt = service.create_snapshot(spec)
    assert service.last_cache_status == "snapshot_rebuilt"
    assert rebuilt.local_path != snapshots[0].local_path
    assert git.clones == 2
    assert (rebuilt.local_path / "module.py").read_text(encoding="utf-8") == "value = 1\n"


def test_snapshot_cache_uses_canonical_github_identity(tmp_path: Path) -> None:
    origin, sha, _ = _origin(tmp_path)
    git = LocalFixtureGit(origin)
    service = RepositorySnapshotService(git, tmp_path / "snapshots")
    first = service.create_snapshot(
        RepositorySpec(repository_url="https://github.com/Example/Project.git", revision=sha)
    )
    alias = service.create_snapshot(
        RepositorySpec(repository_url="https://github.com/example/project", revision=sha)
    )
    assert first.local_path == alias.local_path
    assert service.last_cache_status == "snapshot_cache_hit"
    assert git.clones == 1


def test_cancelled_snapshot_build_removes_temporary_checkout_and_can_retry(
    tmp_path: Path,
) -> None:
    origin, sha, _ = _origin(tmp_path)
    git = LocalFixtureGit(origin)
    root = tmp_path / "snapshots"
    service = RepositorySnapshotService(git, root)
    spec = RepositorySpec(repository_url="https://github.com/example/project.git", revision=sha)
    stop_checks = 0

    def stop_after_clone() -> bool:
        nonlocal stop_checks
        stop_checks += 1
        return stop_checks == 2

    with pytest.raises(InvestigationCancelled):
        service.create_snapshot(spec, stop_requested=stop_after_clone)
    assert not list((root / "shared").rglob("current.json"))
    assert not list((root / "shared").rglob(".building-*"))

    recovered = service.create_snapshot(spec)
    assert recovered.resolved_commit_sha == sha
    assert service.last_cache_status == "snapshot_cache_miss"
    assert git.clones == 2


def test_snapshot_clone_failure_does_not_publish_a_partial_cache(tmp_path: Path) -> None:
    origin, sha, _ = _origin(tmp_path)

    class FailingGit(LocalFixtureGit):
        def clone_repository(self, repository_url: str, destination: Path) -> None:
            super().clone_repository(repository_url, destination)
            raise OSError("simulated clone interruption")

    root = tmp_path / "snapshots"
    service = RepositorySnapshotService(FailingGit(origin), root)
    spec = RepositorySpec(repository_url="https://github.com/example/project.git", revision=sha)
    with pytest.raises(OSError, match="simulated clone interruption"):
        service.create_snapshot(spec)
    assert not list((root / "shared").rglob("current.json"))
    assert not list((root / "shared").rglob(".building-*"))

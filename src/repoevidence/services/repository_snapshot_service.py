"""Fixed Git snapshots with validated, immutable shared checkouts."""

import hashlib
import json
import re
import shutil
import stat
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from repoevidence.domain.models import RepositorySnapshot, RepositorySpec
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.services.cache_lock import cache_lock
from repoevidence.services.repository_identity import repository_identity

SNAPSHOT_CACHE_VERSION = 1
SHA40 = re.compile(r"[0-9a-fA-F]{40}\Z")


class RepositorySnapshotService:
    """Reuse a checkout after checking its repository, commit and worktree."""

    def __init__(self, git_client: GitClient, snapshot_root: Path) -> None:
        self.git_client = git_client
        self.snapshot_root = snapshot_root
        self.last_cache_status = "uncached"
        self.last_prepare_seconds = 0.0

    def _valid(self, path: Path, identity: str, sha: str) -> bool:
        if not path.is_dir() or path.is_symlink():
            return False
        try:
            origin = self.git_client.run(["remote", "get-url", "origin"], cwd=path)
            head = self.git_client.run(["rev-parse", "HEAD"], cwd=path)
            self.git_client.run(["cat-file", "-e", "HEAD^{tree}"], cwd=path)
            changed = self.git_client.run(
                ["status", "--porcelain", "--untracked-files=all"], cwd=path
            )
            return repository_identity(origin) == identity and head.lower() == sha and not changed
        except Exception:
            return False

    def _check_stop(self, stop_requested: Callable[[], bool] | None) -> None:
        if stop_requested and stop_requested():
            from repoevidence.services.execution import InvestigationCancelled

            raise InvestigationCancelled("Stopped during repository snapshot preparation")

    @staticmethod
    def _remove_temporary_tree(path: Path) -> None:
        """Remove only a private build directory, including read-only Git object files."""

        def make_writable_and_retry(function, target: str, error: OSError) -> None:
            if isinstance(error, PermissionError):
                try:
                    Path(target).chmod(stat.S_IWRITE | stat.S_IREAD)
                    function(target)
                    return
                except OSError:
                    pass
            raise error

        if path.exists():
            shutil.rmtree(path, onexc=make_writable_and_retry)

    def _clone(
        self,
        url: str,
        revision: str,
        destination: Path,
        stop_requested: Callable[[], bool] | None = None,
    ) -> str:
        try:
            self._check_stop(stop_requested)
            self.git_client.clone_repository(url, destination)
            self._check_stop(stop_requested)
            sha = self.git_client.resolve_revision(destination, revision)
            self._check_stop(stop_requested)
            self.git_client.checkout_commit(destination, sha)
            self._check_stop(stop_requested)
            if self.git_client.run(["rev-parse", "HEAD"], cwd=destination).lower() != sha.lower():
                raise ValueError("Git HEAD did not match resolved commit")
            return sha.lower()
        except Exception:
            if destination.exists():
                self._remove_temporary_tree(destination)
            raise

    def create_snapshot(
        self, spec: RepositorySpec, *, stop_requested: Callable[[], bool] | None = None
    ) -> RepositorySnapshot:
        started = time.monotonic()
        url = str(spec.repository_url)
        revision = spec.revision or "HEAD"
        identity = repository_identity(url)
        self.last_cache_status = "uncached"
        if SHA40.fullmatch(revision):
            sha = revision.lower()
            key = hashlib.sha256(
                f"{SNAPSHOT_CACHE_VERSION}\0{identity}\0{sha}".encode()
            ).hexdigest()[:24]
            cache_dir = self.snapshot_root / "shared" / key
            with cache_lock(self.snapshot_root / "locks" / f"{key}.lock"):
                pointer = cache_dir / "current.json"
                local_path = None
                damaged = False
                if pointer.is_file():
                    try:
                        metadata = json.loads(pointer.read_text(encoding="utf-8"))
                        generation = metadata["generation"]
                        if (
                            metadata.get("version") == SNAPSHOT_CACHE_VERSION
                            and metadata.get("repository") == identity
                            and metadata.get("commit_sha") == sha
                            and re.fullmatch(r"[0-9a-f]{24}", generation)
                        ):
                            candidate = cache_dir / generation
                            if self._valid(candidate, identity, sha):
                                local_path = candidate
                        if local_path is None:
                            damaged = True
                    except (OSError, ValueError, KeyError, TypeError):
                        damaged = True
                if local_path is None:
                    cache_dir.mkdir(parents=True, exist_ok=True)
                    generation = uuid4().hex[:24]
                    temporary = cache_dir / f".building-{generation}"
                    try:
                        resolved = self._clone(url, revision, temporary, stop_requested)
                        if resolved != sha or not self._valid(temporary, identity, sha):
                            raise ValueError(
                                "Shared snapshot failed commit or worktree validation"
                            )
                        self._check_stop(stop_requested)
                    except BaseException:
                        if temporary.exists():
                            self._remove_temporary_tree(temporary)
                        raise
                    local_path = cache_dir / generation
                    temporary.rename(local_path)
                    new_pointer = cache_dir / f".current-{generation}.tmp"
                    new_pointer.write_text(
                        json.dumps(
                            {
                                "version": SNAPSHOT_CACHE_VERSION,
                                "repository": identity,
                                "commit_sha": sha,
                                "generation": generation,
                            }
                        ),
                        encoding="utf-8",
                    )
                    new_pointer.replace(pointer)
                    self.last_cache_status = (
                        "snapshot_rebuilt" if damaged else "snapshot_cache_miss"
                    )
                else:
                    self.last_cache_status = "snapshot_cache_hit"
        else:
            local_path = self.snapshot_root / uuid4().hex
            sha = self._clone(url, revision, local_path, stop_requested)

        self.last_prepare_seconds = time.monotonic() - started
        return RepositorySnapshot(
            snapshot_id=uuid4().hex,
            repository_url=spec.repository_url,
            requested_revision=spec.revision,
            resolved_commit_sha=sha,
            local_path=local_path,
            created_at=datetime.now(UTC),
        )

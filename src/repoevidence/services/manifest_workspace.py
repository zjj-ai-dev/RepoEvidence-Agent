"""Read-only, manifest-bound access to one fixed repository snapshot."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath

from repoevidence.domain.models import RepositorySnapshot, SnapshotManifest


class WorkspaceAccessError(ValueError):
    """A path is invalid, outside the snapshot, or absent from the manifest."""


class ManifestWorkspace:
    """Authorize reads against the scanner-produced manifest.

    This is a narrow containment layer, not an operating-system sandbox. The
    production registry exposes no code execution or write primitives.
    """

    def __init__(
        self,
        snapshot: RepositorySnapshot,
        manifest: SnapshotManifest,
    ) -> None:
        if manifest.snapshot_id != snapshot.snapshot_id:
            raise ValueError("Manifest snapshot_id does not match the snapshot")
        if manifest.resolved_commit_sha != snapshot.resolved_commit_sha:
            raise ValueError("Manifest commit does not match the snapshot")
        self.snapshot = snapshot
        self.manifest = manifest
        self.root = snapshot.local_path.resolve(strict=True)
        self.real_root = Path(os.path.realpath(self.root))
        self.allowed_paths = frozenset(
            file.relative_path.as_posix() for file in manifest.files
        )

    @staticmethod
    def _normalize(relative_path: object, *, allow_root: bool = False) -> str:
        if relative_path is None and allow_root:
            return ""
        if not isinstance(relative_path, str):
            raise WorkspaceAccessError("Path must be a string")
        if "\x00" in relative_path:
            raise WorkspaceAccessError("Path contains a NUL byte")
        if allow_root and relative_path in ("", "."):
            return ""
        if not relative_path:
            raise WorkspaceAccessError("Path must be a non-empty string")
        if Path(relative_path).is_absolute() or PureWindowsPath(relative_path).is_absolute():
            raise WorkspaceAccessError("Only snapshot-relative paths are allowed")
        normalized = relative_path.replace("\\", "/")
        parsed = PurePosixPath(normalized)
        if parsed.is_absolute() or ".." in parsed.parts:
            raise WorkspaceAccessError("Path traversal is not allowed")
        parts = tuple(part for part in parsed.parts if part not in ("", "."))
        if not parts:
            if allow_root:
                return ""
            raise WorkspaceAccessError("Path must name a file")
        return PurePosixPath(*parts).as_posix()

    def _physical_path(self, normalized: str, *, directory: bool = False) -> Path:
        candidate = self.root.joinpath(*PurePosixPath(normalized).parts)
        try:
            resolved = candidate.resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError) as error:
            raise WorkspaceAccessError(f"Path does not exist: {normalized}") from error
        if not resolved.is_relative_to(self.real_root):
            raise WorkspaceAccessError(f"Path resolves outside snapshot: {normalized}")

        current = self.root
        for part in PurePosixPath(normalized).parts:
            current = current / part
            if current.is_symlink():
                raise WorkspaceAccessError(f"Symbolic links are not authorized: {normalized}")

        if directory and not candidate.is_dir():
            raise WorkspaceAccessError(f"Path is not a directory: {normalized}")
        if not directory and not candidate.is_file():
            raise WorkspaceAccessError(f"Path is not a regular file: {normalized}")
        return candidate

    def resolve_file(self, relative_path: object) -> tuple[str, Path]:
        normalized = self._normalize(relative_path)
        if normalized not in self.allowed_paths:
            raise WorkspaceAccessError(f"Path is not authorized by manifest: {normalized}")
        return normalized, self._physical_path(normalized)

    def validate_scope(self, relative_path: object = None) -> str:
        normalized = self._normalize(relative_path, allow_root=True)
        if not normalized:
            return ""
        if normalized in self.allowed_paths:
            raise WorkspaceAccessError(f"Path is a file, not a directory: {normalized}")
        prefix = f"{normalized}/"
        if not any(path.startswith(prefix) for path in self.allowed_paths):
            raise WorkspaceAccessError(
                f"Directory has no manifest-authorized files: {normalized}"
            )
        self._physical_path(normalized, directory=True)
        return normalized

    def paths_in_scope(self, relative_path: object = None) -> list[str]:
        scope = self.validate_scope(relative_path)
        if not scope:
            return sorted(self.allowed_paths)
        prefix = f"{scope}/"
        return sorted(path for path in self.allowed_paths if path.startswith(prefix))

    def paths_for_search(self, relative_path: object = None) -> list[str]:
        """Return authorized search targets for a repository, directory, or file."""
        normalized = self._normalize(relative_path, allow_root=True)
        if not normalized:
            return sorted(self.allowed_paths)
        if normalized in self.allowed_paths:
            authorized, _ = self.resolve_file(normalized)
            return [authorized]

        prefix = f"{normalized}/"
        if not any(path.startswith(prefix) for path in self.allowed_paths):
            raise WorkspaceAccessError(
                f"Path does not exist or is not authorized by manifest: {normalized}"
            )

        scope = self.validate_scope(normalized)
        prefix = f"{scope}/"
        return sorted(path for path in self.allowed_paths if path.startswith(prefix))

    def read_text(self, relative_path: object) -> tuple[str, str]:
        normalized, path = self.resolve_file(relative_path)
        try:
            return normalized, path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise WorkspaceAccessError(f"Cannot read UTF-8 text file: {normalized}") from error

    def python_paths(self) -> list[str]:
        return sorted(path for path in self.allowed_paths if path.endswith(".py"))


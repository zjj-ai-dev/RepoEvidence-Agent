"""
Git command adapter used by RepoEvidence.

This module provides a small, explicit wrapper around the Git CLI.
It is responsible only for low-level Git operations such as cloning a
repository, resolving a revision to a commit SHA, and checking out a
specific commit.

Higher-level repository snapshot orchestration belongs to the service layer.
"""

import subprocess
from pathlib import Path


class GitCommandError(RuntimeError):
    """Raised when a Git command cannot be executed successfully."""


class GitClient:
    """Execute Git operations required by repository snapshot creation."""

    def __init__(self, timeout_seconds: int = 120) -> None:
        self.timeout_seconds = timeout_seconds

    def run(
        self,
        args: list[str],
        cwd: Path | None = None,
    ) -> str:
        """Run a Git command and return its standard output."""

        try:
            result = subprocess.run(
                ["git", *args],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitCommandError(
                "Git executable was not found. Ensure Git is installed and available in PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise GitCommandError(
                f"Git command timed out after {self.timeout_seconds} seconds."
            ) from exc

        if result.returncode != 0:
            message = result.stderr.strip() or "Git command failed without an error message."
            raise GitCommandError(message)

        return result.stdout.strip()

    def clone_repository(
        self,
        repository_url: str,
        destination: Path,
    ) -> None:
        """Clone repository Git data without checking out a working tree."""

        if destination.exists():
            raise FileExistsError(
                f"Clone destination already exists: {destination}"
            )

        destination.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self.run(
            [
                "clone",
                "--no-checkout",
                repository_url,
                str(destination),
            ]
        )

    def resolve_revision(
        self,
        repository_path: Path,
        revision: str,
    ) -> str:
        """Resolve a branch, tag, or commit-like revision to a full commit SHA."""

        candidates = [
            revision,
            f"refs/remotes/origin/{revision}",
        ]

        for candidate in candidates:
            try:
                return self.run(
                    [
                        "rev-parse",
                        "--verify",
                        f"{candidate}^{{commit}}",
                    ],
                    cwd=repository_path,
                )
            except GitCommandError:
                continue

        raise GitCommandError(
            f"Unable to resolve revision to a commit: {revision}"
        )

    def checkout_commit(
        self,
        repository_path: Path,
        commit_sha: str,
    ) -> None:
        """Materialize a specific commit in detached HEAD state."""

        self.run(
            [
                "checkout",
                "--detach",
                commit_sha,
            ],
            cwd=repository_path,
        )

    def list_tracked_files(
        self,
        repository_path: Path,
    ) -> list[Path]:
        """Return files tracked by Git in the current repository snapshot."""

        output = self.run(
            ["ls-files", "-z"],
            cwd=repository_path,
        )

        if not output:
            return []

        return [
            Path(file_path)
            for file_path in output.split("\0")
            if file_path
        ]
"""Index eligibility rules (separate from Git-tracked file discovery)."""

from collections.abc import Sequence
from pathlib import Path

from pathspec import GitIgnoreSpec

# Safety rules cannot be undone through extra_ignored_patterns.
SENSITIVE_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "id_rsa",
    "id_ed25519",
    ".ssh/",
    ".aws/",
    "secrets/",
    ".secrets/",
)

# Git can track build outputs and dependencies. Do not index them by default.
DEFAULT_IGNORED_PATTERNS = (
    ".git/",
    ".venv/",
    "venv/",
    "node_modules/",
    "vendor/",
    "dist/",
    "build/",
    "target/",
    "coverage/",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    "__pycache__/",
    "*.pyc",
    "*.min.js",
    "*.map",
)


class FileScanPolicy:
    """Decide whether a tracked file is eligible for evidence indexing."""

    def __init__(
        self,
        extra_ignored_patterns: Sequence[str] = (),
        max_file_size_bytes: int = 1024 * 1024,
    ) -> None:
        if max_file_size_bytes <= 0:
            raise ValueError("max_file_size_bytes must be positive")

        self.max_file_size_bytes = max_file_size_bytes
        self._sensitive = GitIgnoreSpec.from_lines(SENSITIVE_PATTERNS)
        self._ignored = GitIgnoreSpec.from_lines(
            [*DEFAULT_IGNORED_PATTERNS, *extra_ignored_patterns]
        )

    def exclusion_reason(self, relative_path: Path, size_bytes: int) -> str | None:
        """Return a reason to skip a file; None means it is eligible."""
        if size_bytes < 0:
            raise ValueError("size_bytes cannot be negative")

        path = relative_path.as_posix()
        if self._sensitive.match_file(path):
            return "sensitive"
        if self._ignored.match_file(path):
            return "ignored_pattern"
        if size_bytes > self.max_file_size_bytes:
            return "too_large"
        return None

    def should_include(self, relative_path: Path, size_bytes: int) -> bool:
        """Keep the simple boolean API for other callers."""
        return self.exclusion_reason(relative_path, size_bytes) is None

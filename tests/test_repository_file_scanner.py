"""Local Git integration: no GitHub network access required."""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

from repoevidence.domain.models import FileKind, RepositorySnapshot
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.services.repository_file_scanner import RepositoryFileScanner


def test_scan_fixed_snapshot(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()

    content = {
        "src/app.py": "def hello():\n    return 'hi'\n",
        "tests/test_app.py": "def test_hello():\n    assert True\n",
        "README.md": "# Sample repo\n",
        "pyproject.toml": "[project]\nname = 'sample'\n",
        "dist/bundle.js": "console.log('generated')\n",
        ".env": "SECRET=do-not-index\n",
    }
    for name, body in content.items():
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(body, encoding="utf-8")
    (root / "blob.bin").write_bytes(b"\x00\xff\x00")

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, check=True
        )
        return result.stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
    sha = git("rev-parse", "HEAD")

    snapshot = RepositorySnapshot(
        snapshot_id="fixture",
        repository_url="https://github.com/example/repo.git",
        requested_revision="HEAD",
        resolved_commit_sha=sha,
        local_path=root,
        created_at=datetime.now(UTC),
    )
    manifest = RepositoryFileScanner(GitClient()).scan(snapshot)
    files = {file.relative_path.as_posix(): file for file in manifest.files}

    assert files["src/app.py"].language == "python"
    assert files["src/app.py"].kind == FileKind.SOURCE
    assert files["tests/test_app.py"].kind == FileKind.TEST
    assert files["README.md"].kind == FileKind.DOCUMENTATION
    assert files["pyproject.toml"].kind == FileKind.CONFIG
    assert "dist/bundle.js" not in files
    assert ".env" not in files
    assert "blob.bin" not in files
    assert manifest.tracked_file_count == 7
    assert sum(manifest.skipped_by_reason.values()) == 3

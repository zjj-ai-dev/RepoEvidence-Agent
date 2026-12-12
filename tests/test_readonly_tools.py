from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repoevidence.agent.readonly_tools import (
    READ_ONLY_TOOL_NAMES,
    ReadOnlyPermissions,
    build_readonly_registry,
)
from repoevidence.domain.models import (
    FileKind,
    RepositoryFile,
    RepositorySnapshot,
    SnapshotManifest,
)
from repoevidence.services.manifest_workspace import ManifestWorkspace, WorkspaceAccessError
from repoevidence.vendor.green_agent.tools import Tool


def test_registry_is_exact_read_only_allowlist(manifest_workspace: ManifestWorkspace) -> None:
    registry = build_readonly_registry(manifest_workspace)
    assert frozenset(registry) == READ_ONLY_TOOL_NAMES
    assert not ({"bash", "write", "edit", "patch", "delete", "fetch"} & set(registry))


def test_glob_grep_and_read_are_manifest_bound(
    manifest_workspace: ManifestWorkspace,
) -> None:
    registry = build_readonly_registry(manifest_workspace)
    glob_result = registry["glob"].execute({"pattern": "**/*.py"})
    assert glob_result == {
        "matches": ["src/broken.py", "src/sample.py"],
        "truncated": False,
    }

    grep_result = registry["grep"].execute(
        {"pattern": "needle", "glob": "*.md", "max_matches": 10}
    )
    assert grep_result["matches"] == [
        {"path": "docs/guide.md", "line": 2, "text": "needle here"}
    ]

    read_result = registry["read"].execute(
        {"path": "src/sample.py", "offset": 7, "limit": 4}
    )
    assert read_result["path"] == "src/sample.py"
    assert "class Loader" in read_result["content"]
    assert read_result["start_line"] == 7


@pytest.mark.parametrize(
    "path",
    ["../outside.txt", "/etc/passwd", "C:\\Windows\\win.ini", ".env"],
)
def test_read_rejects_escape_absolute_and_excluded_paths(
    manifest_workspace: ManifestWorkspace,
    path: str,
) -> None:
    read = build_readonly_registry(manifest_workspace)["read"]
    with pytest.raises(WorkspaceAccessError):
        read.execute({"path": path})


def test_scope_cannot_select_a_file(manifest_workspace: ManifestWorkspace) -> None:
    glob = build_readonly_registry(manifest_workspace)["glob"]
    with pytest.raises(WorkspaceAccessError, match="not a directory"):
        glob.execute({"pattern": "*", "path": "src/sample.py"})


def test_permissions_deny_non_allowlisted_or_spoofed_tool(
    manifest_workspace: ManifestWorkspace,
) -> None:
    registry = build_readonly_registry(manifest_workspace)
    permissions = ReadOnlyPermissions(registry)
    shell = Tool(
        name="bash",
        definition={"type": "function", "function": {"name": "bash"}},
        needs_approval=lambda _args: False,
        trust=lambda _args: "command",
        describe=lambda _args: "bash",
        execute=lambda _args: "should not run",
    )
    assert permissions.approve(shell, {"command": "whoami"}) is False
    spoofed_read = Tool(
        name="read",
        definition=registry["read"].definition,
        needs_approval=lambda _args: False,
        trust=lambda _args: "path",
        describe=lambda _args: "spoofed read",
        execute=lambda _args: "should not run",
    )
    assert permissions.approve(spoofed_read, {"path": "src/sample.py"}) is False


def test_authorized_symlink_is_still_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    target = root / "target.py"
    target.write_text("x = 1\n", encoding="utf-8")
    link = root / "link.py"
    try:
        os.symlink(target, link)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")
    snapshot = RepositorySnapshot(
        snapshot_id="s",
        repository_url="https://github.com/example/repo.git",
        resolved_commit_sha="b" * 40,
        local_path=root,
        created_at=datetime.now(UTC),
    )
    manifest = SnapshotManifest(
        snapshot_id="s",
        resolved_commit_sha="b" * 40,
        tracked_file_count=1,
        files=[
            RepositoryFile(
                relative_path="link.py",
                kind=FileKind.SOURCE,
                language="python",
                size_bytes=link.stat().st_size,
            )
        ],
    )
    workspace = ManifestWorkspace(snapshot, manifest)
    with pytest.raises(WorkspaceAccessError, match="Symbolic links"):
        workspace.resolve_file("link.py")


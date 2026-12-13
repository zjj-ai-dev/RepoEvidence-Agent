from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repoevidence.agent.readonly_tools import (
    MAX_TOOL_CHARS,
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


def test_grep_accepts_repository_directory_and_authorized_file_scopes(
    manifest_workspace: ManifestWorkspace,
) -> None:
    grep = build_readonly_registry(manifest_workspace)["grep"]

    repository = grep.execute({"pattern": "needle"})
    assert repository["matches"] == [
        {"path": "docs/guide.md", "line": 2, "text": "needle here"}
    ]
    assert repository["files_scanned"] == 3

    directory = grep.execute({"pattern": "duplicate", "path": "src"})
    assert [(item["path"], item["line"]) for item in directory["matches"]] == [
        ("src/sample.py", 1),
        ("src/sample.py", 12),
    ]

    file_result = grep.execute(
        {"pattern": "duplicate", "path": "src/sample.py"}
    )
    assert [(item["path"], item["line"]) for item in file_result["matches"]] == [
        ("src/sample.py", 1),
        ("src/sample.py", 12),
    ]
    assert file_result["files_scanned"] == 1


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ({"pattern": "needle", "path": "missing.py"}, "does not exist or is not authorized"),
        ({"pattern": "needle", "path": "../docs"}, "Path traversal"),
        ({"pattern": "needle", "path": "C:\\Windows\\win.ini"}, "snapshot-relative"),
        ({"pattern": "needle", "path": ".env"}, "does not exist or is not authorized"),
        ({"pattern": "["}, "Invalid regex pattern"),
        ({"pattern": "needle", "max_matches": "10"}, "max_matches must be a positive integer"),
        ({"pattern": "needle", "ignore_case": "true"}, "ignore_case must be a boolean"),
    ],
)
def test_grep_rejects_invalid_or_unauthorized_arguments(
    manifest_workspace: ManifestWorkspace,
    args: dict[str, object],
    error: str,
) -> None:
    grep = build_readonly_registry(manifest_workspace)["grep"]
    with pytest.raises(ValueError, match=error):
        grep.execute(args)


def test_grep_json_schema_describes_scope_and_typed_limits(
    manifest_workspace: ManifestWorkspace,
) -> None:
    registry = build_readonly_registry(manifest_workspace)
    definition = registry["grep"].definition["function"]["parameters"]
    assert "file path" in definition["properties"]["path"]["description"]
    assert definition["properties"]["max_matches"]["type"] == "integer"
    assert definition["properties"]["max_matches"]["maximum"] == 200
    assert definition["properties"]["ignore_case"]["type"] == "boolean"
    find_kind = registry["find_symbol"].definition["function"]["parameters"][
        "properties"
    ]["kind"]
    assert "attribute" in find_kind["enum"]
    read_symbol_description = registry["read_symbol"].definition["function"][
        "description"
    ]
    assert "resolved_symbol" in read_symbol_description
    assert "candidates" in read_symbol_description


def test_grep_result_is_bounded_and_marks_long_lines(tmp_path: Path) -> None:
    root = tmp_path / "snapshot"
    root.mkdir()
    source = root / "large.txt"
    source.write_text(("needle " + "x" * 2_000 + "\n") * 80, encoding="utf-8")
    snapshot = RepositorySnapshot(
        snapshot_id="large-snapshot",
        repository_url="https://github.com/example/repo.git",
        resolved_commit_sha="c" * 40,
        local_path=root,
        created_at=datetime.now(UTC),
    )
    manifest = SnapshotManifest(
        snapshot_id="large-snapshot",
        resolved_commit_sha=snapshot.resolved_commit_sha,
        tracked_file_count=1,
        files=[
            RepositoryFile(
                relative_path="large.txt",
                kind=FileKind.SOURCE,
                language=None,
                size_bytes=source.stat().st_size,
            )
        ],
    )
    result = build_readonly_registry(ManifestWorkspace(snapshot, manifest))["grep"].execute(
        {"pattern": "needle", "path": "large.txt", "max_matches": 200}
    )
    assert result["matches"]
    assert result["matches"][0]["text_truncated"] is True
    assert result["truncated"] is True
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) <= MAX_TOOL_CHARS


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


def test_manifest_authorized_symlink_escape_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "target.py"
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
    with pytest.raises(WorkspaceAccessError, match="outside snapshot"):
        workspace.resolve_file("link.py")

    grep = build_readonly_registry(workspace)["grep"]
    with pytest.raises(WorkspaceAccessError, match="outside snapshot"):
        grep.execute({"pattern": "x", "path": "link.py"})


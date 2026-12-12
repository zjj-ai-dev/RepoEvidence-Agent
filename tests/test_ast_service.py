from __future__ import annotations

import pytest

from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.manifest_workspace import ManifestWorkspace


def test_find_function_class_method_async_and_duplicates(
    manifest_workspace: ManifestWorkspace,
) -> None:
    service = PythonAstService(manifest_workspace)
    assert service.find_symbol("async_load")["matches"][0]["kind"] == "function"
    assert service.find_symbol("Loader", kind="class")["matches"][0]["start_line"] == 7
    method = service.find_symbol("load", kind="method")["matches"][0]
    assert method["qualified_name"] == "Loader.load"
    assert method["start_line"] == 8  # decorator is part of the source range

    duplicate = service.find_symbol("duplicate")["matches"]
    assert {item["qualified_name"] for item in duplicate} == {
        "duplicate",
        "Loader.duplicate",
    }


def test_read_symbol_requires_qualification_when_ambiguous(
    manifest_workspace: ManifestWorkspace,
) -> None:
    service = PythonAstService(manifest_workspace)
    with pytest.raises(ValueError, match="Ambiguous symbol"):
        service.read_symbol("src/sample.py", "duplicate")
    result = service.read_symbol("src/sample.py", "Loader.duplicate")
    assert result["start_line"] == 12
    assert "def duplicate(self)" in result["source"]


def test_syntax_error_is_reported_without_aborting_other_files(
    manifest_workspace: ManifestWorkspace,
) -> None:
    result = PythonAstService(manifest_workspace).find_symbol("Loader")
    assert result["matches"]
    assert result["errors"][0]["path"] == "src/broken.py"
    assert "SyntaxError" in result["errors"][0]["error"]


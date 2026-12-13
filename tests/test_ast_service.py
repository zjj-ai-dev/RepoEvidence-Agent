from __future__ import annotations

from repoevidence.domain.models import FileKind, RepositoryFile
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.manifest_workspace import ManifestWorkspace


def _workspace_with_python_file(
    workspace: ManifestWorkspace,
    path: str,
    source: str,
) -> ManifestWorkspace:
    physical_path = workspace.root / path
    physical_path.parent.mkdir(parents=True, exist_ok=True)
    physical_path.write_text(source, encoding="utf-8")
    manifest = workspace.manifest.model_copy(deep=True)
    manifest.files.append(
        RepositoryFile(
            relative_path=path,
            kind=FileKind.SOURCE,
            language="python",
            size_bytes=physical_path.stat().st_size,
        )
    )
    manifest.tracked_file_count += 1
    return ManifestWorkspace(workspace.snapshot, manifest)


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


def test_read_symbol_returns_candidates_when_ambiguous(
    manifest_workspace: ManifestWorkspace,
) -> None:
    service = PythonAstService(manifest_workspace)
    ambiguous = service.read_symbol("src/sample.py", "duplicate")
    assert ambiguous["found"] is False
    assert ambiguous["requested_symbol"] == "duplicate"
    assert ambiguous["resolved_symbol"] is None
    assert ambiguous["resolution"] == "ambiguous"
    assert {item["qualified_name"] for item in ambiguous["candidates"]} == {
        "duplicate",
        "Loader.duplicate",
    }

    result = service.read_symbol("src/sample.py", "Loader.duplicate")
    assert result["found"] is True
    assert result["requested_symbol"] == "Loader.duplicate"
    assert result["resolved_symbol"] == "Loader.duplicate"
    assert result["resolution"] == "exact"
    assert result["start_line"] == 12
    assert "def duplicate(self)" in result["source"]


def test_read_symbol_resolves_simple_single_inheritance_to_definition_owner(
    manifest_workspace: ManifestWorkspace,
) -> None:
    source = """class Mapping:
    def _bind_to_schema(self, field_name, schema):
        self.parent = schema

class Dict(Mapping):
    pass

class BaseSchema:
    def _bind_field(self, field_name, field):
        field.name = field_name

class Schema(BaseSchema):
    pass

class DateTime:
    SCHEMA_OPTS_VAR_NAME = "datetimeformat"
"""
    workspace = _workspace_with_python_file(
        manifest_workspace,
        "src/inheritance.py",
        source,
    )
    service = PythonAstService(workspace)

    mapping_method = service.read_symbol("src/inheritance.py", "Dict._bind_to_schema")
    assert mapping_method["found"] is True
    assert mapping_method["requested_symbol"] == "Dict._bind_to_schema"
    assert mapping_method["resolved_symbol"] == "Mapping._bind_to_schema"
    assert mapping_method["resolution"] == "inherited"
    assert mapping_method["start_line"] == 2

    schema_method = service.read_symbol("src/inheritance.py", "Schema._bind_field")
    assert schema_method["resolved_symbol"] == "BaseSchema._bind_field"
    assert schema_method["resolution"] == "inherited"

    attribute = service.read_symbol(
        "src/inheritance.py",
        "DateTime.SCHEMA_OPTS_VAR_NAME",
    )
    assert attribute["found"] is True
    assert attribute["resolved_symbol"] == "DateTime.SCHEMA_OPTS_VAR_NAME"
    assert attribute["kind"] == "attribute"
    assert attribute["start_line"] == 16
    assert service.find_symbol(
        "SCHEMA_OPTS_VAR_NAME",
        kind="attribute",
    )["matches"][0]["qualified_name"] == "DateTime.SCHEMA_OPTS_VAR_NAME"


def test_read_symbol_suggests_nearby_names_without_guessing(
    manifest_workspace: ManifestWorkspace,
) -> None:
    service = PythonAstService(manifest_workspace)
    result = service.read_symbol("src/sample.py", "Loader.loadd")
    assert result["found"] is False
    assert result["resolution"] == "not_found"
    assert result["resolved_symbol"] is None
    assert any(item["qualified_name"] == "Loader.load" for item in result["candidates"])


def test_read_symbol_does_not_guess_across_multiple_inheritance(
    manifest_workspace: ManifestWorkspace,
) -> None:
    source = """class First:
    def run(self):
        return 1

class Second:
    def run(self):
        return 2

class Combined(First, Second):
    pass
"""
    workspace = _workspace_with_python_file(
        manifest_workspace,
        "src/multiple_inheritance.py",
        source,
    )
    result = PythonAstService(workspace).read_symbol(
        "src/multiple_inheritance.py",
        "Combined.run",
    )
    assert result["found"] is False
    assert result["resolution"] == "not_found"
    assert {item["qualified_name"] for item in result["candidates"]} == {
        "First.run",
        "Second.run",
    }


def test_syntax_error_is_reported_without_aborting_other_files(
    manifest_workspace: ManifestWorkspace,
) -> None:
    result = PythonAstService(manifest_workspace).find_symbol("Loader")
    assert result["matches"]
    assert result["errors"][0]["path"] == "src/broken.py"
    assert "SyntaxError" in result["errors"][0]["error"]


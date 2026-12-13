"""Explicit read-only tool registry for one manifest-bound snapshot."""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any

from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.code_retrieval import CodeRetrievalService
from repoevidence.services.manifest_workspace import ManifestWorkspace, WorkspaceAccessError
from repoevidence.vendor.green_agent.tools import Args, Tool

READ_ONLY_TOOL_NAMES = frozenset(
    {"glob", "grep", "read", "find_symbol", "read_symbol", "retrieve_code"}
)
MAX_GLOB_MATCHES = 200
MAX_GREP_MATCHES = 200
MAX_GREP_FILES = 5_000
DEFAULT_GREP_MATCHES = 50
MAX_GREP_LINE_CHARS = 1_000
MAX_READ_LINES = 400
MAX_TOOL_CHARS = 40_000


def _reject_unknown(args: Args, allowed: set[str]) -> None:
    unknown = set(args) - allowed
    if unknown:
        raise ValueError(f"Unknown arguments: {', '.join(sorted(unknown))}")


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _positive_int(value: object, name: str, default: int) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _matches_glob(path: str, pattern: str) -> bool:
    candidate = PurePosixPath(path)
    try:
        return candidate.match(pattern) or (
            pattern.startswith("**/") and candidate.match(pattern[3:])
        )
    except ValueError as error:
        raise ValueError(f"Invalid glob pattern: {pattern}") from error


def _definition(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str],
) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


def _tool(name: str, definition: dict[str, Any], execute: Any) -> Tool:
    return Tool(
        name=name,
        definition=definition,
        needs_approval=lambda _args: False,
        trust=lambda _args: "path",
        describe=lambda args: f"{name} {args}",
        execute=execute,
    )


class ReadOnlyPermissions:
    """Approve only the exact Tool objects from one immutable registry."""

    def __init__(self, registry: dict[str, Tool]) -> None:
        if frozenset(registry) != READ_ONLY_TOOL_NAMES:
            raise ValueError("Permission registry does not match the read-only allowlist")
        self._registry = registry

    def approve(self, tool: Tool, args: Args) -> bool:
        return (
            tool.name in READ_ONLY_TOOL_NAMES
            and self._registry.get(tool.name) is tool
            and not tool.needs_approval(args)
        )


def build_readonly_registry(
    workspace: ManifestWorkspace,
    ast_service: PythonAstService | None = None,
    retrieval_service: CodeRetrievalService | None = None,
) -> dict[str, Tool]:
    """Construct the exact read-only tool allowlist; no dynamic discovery occurs."""

    ast_service = ast_service or PythonAstService(workspace)
    retrieval = retrieval_service

    def glob_execute(args: Args) -> dict[str, Any]:
        _reject_unknown(args, {"pattern", "path", "max_results"})
        pattern = _required_text(args.get("pattern"), "pattern")
        limit = min(
            _positive_int(args.get("max_results"), "max_results", MAX_GLOB_MATCHES),
            MAX_GLOB_MATCHES,
        )
        matches: list[str] = []
        for path in workspace.paths_in_scope(args.get("path")):
            if _matches_glob(path, pattern):
                matches.append(path)
                if len(matches) >= limit:
                    return {"matches": matches, "truncated": True}
        return {"matches": matches, "truncated": False}

    def grep_execute(args: Args) -> dict[str, Any]:
        _reject_unknown(args, {"pattern", "path", "glob", "ignore_case", "max_matches"})
        pattern = _required_text(args.get("pattern"), "pattern")
        ignore_case = args.get("ignore_case", False)
        if not isinstance(ignore_case, bool):
            raise ValueError("ignore_case must be a boolean")
        flags = re.IGNORECASE if ignore_case else 0
        try:
            regex = re.compile(pattern, flags)
        except re.error as error:
            raise ValueError(f"Invalid regex pattern: {error}") from error
        glob_filter = args.get("glob")
        if glob_filter is not None:
            glob_filter = _required_text(glob_filter, "glob")
        limit = min(
            _positive_int(args.get("max_matches"), "max_matches", DEFAULT_GREP_MATCHES),
            MAX_GREP_MATCHES,
        )
        matches: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        paths = workspace.paths_for_search(args.get("path"))
        files_scanned = 0

        def response(truncated: bool) -> dict[str, Any]:
            return {
                "matches": matches,
                "errors": errors,
                "truncated": truncated,
                "files_scanned": files_scanned,
            }

        def within_result_limit() -> bool:
            return len(
                json.dumps(response(False), ensure_ascii=False, separators=(",", ":"))
            ) <= MAX_TOOL_CHARS

        for path in paths:
            if glob_filter and not _matches_glob(path, glob_filter):
                continue
            if files_scanned >= MAX_GREP_FILES:
                return response(True)
            files_scanned += 1
            try:
                _, content = workspace.read_text(path)
            except WorkspaceAccessError as error:
                if len(errors) < 20:
                    errors.append({"path": path[:1_000], "error": str(error)[:500]})
                    if not within_result_limit():
                        errors.pop()
                        return response(True)
                continue
            for line_number, line in enumerate(content.splitlines(), start=1):
                if regex.search(line):
                    match: dict[str, Any] = {
                        "path": path,
                        "line": line_number,
                        "text": line[:MAX_GREP_LINE_CHARS],
                    }
                    if len(line) > MAX_GREP_LINE_CHARS:
                        match["text_truncated"] = True
                    matches.append(match)
                    if not within_result_limit():
                        matches.pop()
                        return response(True)
                    if len(matches) >= limit:
                        return response(True)
        return response(False)

    def read_execute(args: Args) -> dict[str, Any]:
        _reject_unknown(args, {"path", "offset", "limit"})
        path = _required_text(args.get("path"), "path")
        offset = _positive_int(args.get("offset"), "offset", 1)
        limit = min(_positive_int(args.get("limit"), "limit", 200), MAX_READ_LINES)
        normalized, content = workspace.read_text(path)
        lines = content.splitlines()
        selected = lines[offset - 1 : offset - 1 + limit]
        raw = "\n".join(selected)
        char_truncated = len(raw) > MAX_TOOL_CHARS
        if char_truncated:
            raw = raw[:MAX_TOOL_CHARS]
        end_line = offset + len(selected) - 1 if selected else None
        return {
            "path": normalized,
            "start_line": offset,
            "end_line": end_line,
            "total_lines": len(lines),
            "content": raw,
            "truncated": offset - 1 + len(selected) < len(lines) or char_truncated,
        }

    def find_symbol_execute(args: Args) -> dict[str, Any]:
        _reject_unknown(args, {"name", "kind", "max_results"})
        name = _required_text(args.get("name"), "name")
        kind = args.get("kind", "any")
        if not isinstance(kind, str):
            raise ValueError("kind must be a string")
        max_results = _positive_int(args.get("max_results"), "max_results", 20)
        return ast_service.find_symbol(name, kind=kind, max_results=max_results)

    def read_symbol_execute(args: Args) -> dict[str, Any]:
        _reject_unknown(args, {"path", "symbol"})
        return ast_service.read_symbol(
            _required_text(args.get("path"), "path"),
            _required_text(args.get("symbol"), "symbol"),
        )

    def retrieve_code_execute(args: Args) -> dict[str, Any]:
        nonlocal retrieval
        _reject_unknown(args, {"query", "top_k"})
        if retrieval is None:
            retrieval = CodeRetrievalService(workspace, ast_service=ast_service)
        return retrieval.tool_response(
            _required_text(args.get("query"), "query"),
            _positive_int(args.get("top_k"), "top_k", 5),
        )

    string = {"type": "string"}
    positive_integer = {"type": "integer", "minimum": 1}
    optional_search_path = {
        "type": "string",
        "description": (
            "Optional snapshot-relative scope: omit it (or use an empty string) to search all "
            "Manifest-authorized files, provide an authorized directory to search within it, "
            "or provide one authorized file path to search only that file."
        ),
    }
    registry = {
        "glob": _tool(
            "glob",
            _definition(
                "glob",
                "List manifest-authorized repository files matching a glob pattern.",
                {"pattern": string, "path": string, "max_results": positive_integer},
                ["pattern"],
            ),
            glob_execute,
        ),
        "grep": _tool(
            "grep",
            _definition(
                "grep",
                (
                    "Search Manifest-authorized UTF-8 text with a Python regular expression. "
                    "The optional path may be omitted to search the repository, set to an "
                    "authorized directory, or set to one authorized file path. Absolute paths, "
                    "traversal, and non-Manifest paths are rejected. Results are bounded and "
                    "may indicate truncation."
                ),
                {
                    "pattern": string,
                    "path": optional_search_path,
                    "glob": string,
                    "ignore_case": {"type": "boolean"},
                    "max_matches": {
                        **positive_integer,
                        "maximum": MAX_GREP_MATCHES,
                    },
                },
                ["pattern"],
            ),
            grep_execute,
        ),
        "read": _tool(
            "read",
            _definition(
                "read",
                "Read a bounded line range from one manifest-authorized file.",
                {"path": string, "offset": positive_integer, "limit": positive_integer},
                ["path"],
            ),
            read_execute,
        ),
        "find_symbol": _tool(
            "find_symbol",
            _definition(
                "find_symbol",
            (
                "Find Python functions, async functions, classes, methods, or simple class "
                "attributes by name. Use this after read_symbol returns candidates or cannot "
                "resolve an inherited/dynamic symbol."
            ),
                {
                    "name": string,
                    "kind": {
                        "type": "string",
                    "enum": [
                        "any",
                        "function",
                        "class",
                        "method",
                        "attribute",
                    ],
                    },
                    "max_results": positive_integer,
                },
                ["name"],
            ),
            find_symbol_execute,
        ),
        "read_symbol": _tool(
            "read_symbol",
            _definition(
                "read_symbol",
            (
                "Read one Python symbol from an authorized file. Prefer an exact qualified "
                "name. A uniquely resolvable, simple single-inheritance method may resolve "
                "to its actual defining class; the result separates requested_symbol from "
                "resolved_symbol. If unresolved or ambiguous, inspect the returned candidates "
                "and continue with find_symbol or grep instead of guessing."
            ),
                {"path": string, "symbol": string},
                ["path", "symbol"],
            ),
            read_symbol_execute,
        ),
        "retrieve_code": _tool(
            "retrieve_code",
            _definition(
                "retrieve_code",
                (
                    "Retrieve AST-aware code chunks from manifest-authorized files with BM25 "
                    "and optional Cross-Encoder reranking. Use read/read_symbol to verify exact "
                    "citation ranges."
                ),
                {"query": string, "top_k": positive_integer},
                ["query"],
            ),
            retrieve_code_execute,
        ),
    }
    if frozenset(registry) != READ_ONLY_TOOL_NAMES:
        raise RuntimeError("Read-only registry does not match the immutable allowlist")
    return registry


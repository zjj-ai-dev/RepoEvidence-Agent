"""Python AST symbol navigation independent of the agent harness."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any

from repoevidence.domain.investigation import SymbolLocation
from repoevidence.services.manifest_workspace import ManifestWorkspace

ALLOWED_KINDS = frozenset({"any", "function", "class", "method"})
HARD_MAX_RESULTS = 100
MAX_SOURCE_CHARS = 40_000


@dataclass(frozen=True)
class ParsedSymbols:
    symbols: list[SymbolLocation]
    error: str | None = None


class _SymbolVisitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.scope: list[tuple[str, str]] = []
        self.symbols: list[SymbolLocation] = []

    @staticmethod
    def _start_line(node: ast.AST) -> int:
        line = int(getattr(node, "lineno", 1))
        decorators = getattr(node, "decorator_list", [])
        decorator_lines = [int(item.lineno) for item in decorators if hasattr(item, "lineno")]
        return min([line, *decorator_lines])

    def _record(self, node: ast.AST, name: str, kind: str) -> None:
        qualified = ".".join([*(item[0] for item in self.scope), name])
        self.symbols.append(
            SymbolLocation(
                path=self.path,
                symbol=name,
                qualified_name=qualified,
                kind=kind,
                start_line=self._start_line(node),
                end_line=int(getattr(node, "end_lineno", getattr(node, "lineno", 1))),
            )
        )

    def visit_ClassDef(self, node: ast.ClassDef) -> Any:
        self._record(node, node.name, "class")
        self.scope.append((node.name, "class"))
        self.generic_visit(node)
        self.scope.pop()

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        kind = (
            "method"
            if any(scope_kind == "class" for _, scope_kind in self.scope)
            else "function"
        )
        self._record(node, node.name, kind)
        self.scope.append((node.name, "function"))
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> Any:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> Any:
        self._visit_function(node)


class PythonAstService:
    def __init__(self, workspace: ManifestWorkspace) -> None:
        self.workspace = workspace
        self._cache: dict[str, ParsedSymbols] = {}

    def parse_path(self, path: str) -> ParsedSymbols:
        cached = self._cache.get(path)
        if cached is not None:
            return cached
        try:
            normalized, source = self.workspace.read_text(path)
            tree = ast.parse(source, filename=normalized)
        except (OSError, UnicodeError, SyntaxError, ValueError) as error:
            result = ParsedSymbols([], f"{type(error).__name__}: {error}")
            self._cache[path] = result
            return result
        visitor = _SymbolVisitor(normalized)
        visitor.visit(tree)
        result = ParsedSymbols(visitor.symbols)
        self._cache[path] = result
        return result

    def symbols_in_file(self, path: str) -> ParsedSymbols:
        normalized, _ = self.workspace.resolve_file(path)
        if not normalized.endswith(".py"):
            return ParsedSymbols([], "UnsupportedLanguage: only Python files are supported")
        return self.parse_path(normalized)

    def find_symbol(
        self,
        name: str,
        *,
        kind: str = "any",
        max_results: int = 20,
    ) -> dict[str, Any]:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("name must be a non-empty string")
        if kind not in ALLOWED_KINDS:
            raise ValueError(f"kind must be one of: {', '.join(sorted(ALLOWED_KINDS))}")
        if not isinstance(max_results, int) or isinstance(max_results, bool) or max_results <= 0:
            raise ValueError("max_results must be a positive integer")
        limit = min(max_results, HARD_MAX_RESULTS)
        matches: list[SymbolLocation] = []
        errors: list[dict[str, str]] = []
        for path in self.workspace.python_paths():
            parsed = self.parse_path(path)
            if parsed.error:
                errors.append({"path": path, "error": parsed.error})
                continue
            for symbol in parsed.symbols:
                name_matches = symbol.symbol == name or symbol.qualified_name == name
                if name_matches and (kind == "any" or symbol.kind == kind):
                    matches.append(symbol)
                    if len(matches) >= limit:
                        return {
                            "matches": [item.model_dump() for item in matches],
                            "errors": errors,
                            "truncated": True,
                        }
        return {
            "matches": [item.model_dump() for item in matches],
            "errors": errors,
            "truncated": False,
        }

    def read_symbol(self, path: str, symbol: str) -> dict[str, Any]:
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol must be a non-empty string")
        normalized, source = self.workspace.read_text(path)
        if not normalized.endswith(".py"):
            raise ValueError("read_symbol supports Python files only")
        parsed = self.parse_path(normalized)
        if parsed.error:
            raise ValueError(f"Cannot parse {normalized}: {parsed.error}")
        if "." in symbol:
            candidates = [item for item in parsed.symbols if item.qualified_name == symbol]
        else:
            candidates = [item for item in parsed.symbols if item.symbol == symbol]
        if not candidates:
            raise ValueError(f"Symbol not found in {normalized}: {symbol}")
        if len(candidates) > 1:
            names = ", ".join(item.qualified_name for item in candidates[:10])
            raise ValueError(f"Ambiguous symbol {symbol!r}; use a qualified name: {names}")
        location = candidates[0]
        lines = source.splitlines()
        extracted = "\n".join(lines[location.start_line - 1 : location.end_line])
        truncated = len(extracted) > MAX_SOURCE_CHARS
        if truncated:
            extracted = extracted[:MAX_SOURCE_CHARS]
        return {
            **location.model_dump(),
            "source": extracted,
            "truncated": truncated,
        }


"""Python AST symbol navigation independent of the agent harness."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Any

from repoevidence.domain.investigation import SymbolLocation
from repoevidence.services.manifest_workspace import ManifestWorkspace

ALLOWED_KINDS = frozenset({"any", "function", "class", "method", "attribute"})
HARD_MAX_RESULTS = 100
MAX_SYMBOL_CANDIDATES = 10
MAX_SOURCE_CHARS = 40_000


@dataclass(frozen=True)
class ParsedSymbols:
    symbols: list[SymbolLocation]
    error: str | None = None
    class_bases: dict[str, tuple[str | None, ...]] = field(default_factory=dict)


class _SymbolVisitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.scope: list[tuple[str, str]] = []
        self.symbols: list[SymbolLocation] = []
        self.class_bases: dict[str, tuple[str | None, ...]] = {}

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
        qualified = ".".join([*(item[0] for item in self.scope), node.name])
        self.class_bases[qualified] = tuple(
            base.id if isinstance(base, ast.Name) else None for base in node.bases
        )
        self.scope.append((node.name, "class"))
        self.generic_visit(node)
        self.scope.pop()

    def _record_class_assignment(self, node: ast.AST, target: ast.AST) -> None:
        if not self.scope or self.scope[-1][1] != "class":
            return
        if isinstance(target, ast.Name):
            self._record(node, target.id, "attribute")

    def visit_Assign(self, node: ast.Assign) -> Any:
        for target in node.targets:
            self._record_class_assignment(node, target)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> Any:
        self._record_class_assignment(node, node.target)
        self.generic_visit(node)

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
        result = ParsedSymbols(visitor.symbols, class_bases=visitor.class_bases)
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
        if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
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
        requested = symbol.strip()
        normalized, source = self.workspace.read_text(path)
        if not normalized.endswith(".py"):
            raise ValueError("read_symbol supports Python files only")
        parsed = self.parse_path(normalized)
        if parsed.error:
            raise ValueError(f"Cannot parse {normalized}: {parsed.error}")

        if "." in requested:
            matches = [
                item for item in parsed.symbols if item.qualified_name == requested
            ]
        else:
            matches = [item for item in parsed.symbols if item.symbol == requested]

        resolution = "exact" if "." in requested else "unique_name"
        if not matches and "." in requested:
            inherited = self._resolve_simple_inheritance(requested, parsed)
            if inherited:
                matches = inherited
                resolution = "inherited"

        if len(matches) != 1:
            ambiguous = len(matches) > 1
            candidates = matches or self._symbol_candidates(requested, parsed)
            return {
                "found": False,
                "requested_symbol": requested,
                "resolved_symbol": None,
                "resolution": "ambiguous" if ambiguous else "not_found",
                "message": (
                    "Multiple symbols match; use a qualified name."
                    if ambiguous
                    else "No exact or unambiguous inherited symbol was found. "
                    "Use find_symbol or grep to continue locating it."
                ),
                "candidates": [item.model_dump() for item in candidates],
            }

        location = matches[0]
        lines = source.splitlines()
        extracted = "\n".join(lines[location.start_line - 1 : location.end_line])
        truncated = len(extracted) > MAX_SOURCE_CHARS
        if truncated:
            extracted = extracted[:MAX_SOURCE_CHARS]
        return {
            "found": True,
            "requested_symbol": requested,
            "resolved_symbol": location.qualified_name,
            "resolution": resolution,
            "candidates": [],
            **location.model_dump(),
            "source": extracted,
            "truncated": truncated,
        }

    @staticmethod
    def _symbol_candidates(
        requested: str,
        parsed: ParsedSymbols,
    ) -> list[SymbolLocation]:
        member = requested.rsplit(".", 1)[-1]
        direct = [item for item in parsed.symbols if item.symbol == member]
        if direct:
            return direct[:MAX_SYMBOL_CANDIDATES]

        names = list(dict.fromkeys(item.symbol for item in parsed.symbols))
        close_names = set(get_close_matches(member, names, n=5, cutoff=0.45))
        return [
            item for item in parsed.symbols if item.symbol in close_names
        ][:MAX_SYMBOL_CANDIDATES]

    @staticmethod
    def _resolve_simple_inheritance(
        requested: str,
        parsed: ParsedSymbols,
    ) -> list[SymbolLocation]:
        owner, member = requested.rsplit(".", 1)
        class_names = list(parsed.class_bases)
        owners = [
            name
            for name in class_names
            if name == owner or ("." not in owner and name.rsplit(".", 1)[-1] == owner)
        ]
        if len(owners) != 1:
            return []

        def resolve(owner_name: str, seen: set[str]) -> list[SymbolLocation]:
            if owner_name in seen:
                return []
            seen.add(owner_name)
            bases = parsed.class_bases.get(owner_name, ())
            # Multiple inheritance and non-name bases can involve dynamic MRO
            # or imported symbols; keep those unresolved rather than guessing.
            if len(bases) != 1 or not bases[0]:
                return []
            base_name = bases[0]
            parent_scope = owner_name.rpartition(".")[0]
            scoped_base = f"{parent_scope}.{base_name}" if parent_scope else base_name
            if scoped_base in parsed.class_bases:
                base_owner = scoped_base
            else:
                possible = [
                    name
                    for name in parsed.class_bases
                    if name.rsplit(".", 1)[-1] == base_name
                ]
                if len(possible) != 1:
                    return []
                base_owner = possible[0]

            defined = [
                item
                for item in parsed.symbols
                if item.qualified_name == f"{base_owner}.{member}"
            ]
            if defined:
                return defined
            return resolve(base_owner, seen)

        return resolve(owners[0], set())


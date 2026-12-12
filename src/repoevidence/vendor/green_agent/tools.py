"""Green-Agent Tool data structures (MIT; selectively vendored).

Derived from ``agent/tools.py`` at Green-Agent commit
``c829587716280cda6f98417f4fbc878acf86418b``. The upstream dynamic directory
loader is deliberately omitted: RepoEvidence must construct an explicit
read-only whitelist and must never discover arbitrary repository tools.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

Args = dict[str, Any]
TrustKind = str


@dataclass(frozen=True)
class Tool:
    name: str
    definition: dict[str, Any]
    needs_approval: Callable[[Args], bool]
    trust: Callable[[Args], TrustKind]
    describe: Callable[[Args], str]
    execute: Callable[[Args], object]


def definitions(registry: dict[str, Tool]) -> list[dict[str, Any]]:
    """Return OpenAI-compatible function definitions in registry order."""

    return [tool.definition for tool in registry.values()]


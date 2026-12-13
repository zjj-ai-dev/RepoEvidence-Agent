"""Canonical repository identity used by immutable snapshot and index caches."""

from __future__ import annotations

from urllib.parse import urlsplit


def repository_identity(repository_url: str) -> str:
    parsed = urlsplit(str(repository_url))
    host = (parsed.hostname or "").lower()
    path = parsed.path.rstrip("/").removesuffix(".git").strip("/").lower()
    return f"{parsed.scheme.lower()}://{host}/{path}"

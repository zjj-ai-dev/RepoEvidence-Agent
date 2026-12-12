"""Small, honest single-keyword retrieval baseline for case comparison."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from repoevidence.domain.investigation import IssueDetails
from repoevidence.services.manifest_workspace import ManifestWorkspace, WorkspaceAccessError

STOP_WORDS = frozenset(
    {
        "about",
        "after",
        "before",
        "could",
        "error",
        "expected",
        "field",
        "from",
        "should",
        "their",
        "there",
        "these",
        "this",
        "using",
        "when",
        "with",
    }
)
MAX_BASELINE_HITS = 50


def select_keyword(issue: IssueDetails) -> str:
    """Pick one deterministic search token; this is not semantic retrieval."""

    text = f"{issue.title}\n{issue.body}"
    code_tokens = re.findall(r"`([A-Za-z_][A-Za-z0-9_.]{2,})`", text)
    if code_tokens:
        return code_tokens[0]
    identifiers = re.findall(r"[A-Za-z_][A-Za-z0-9_]{3,}", text)
    counts = Counter(token for token in identifiers if token.lower() not in STOP_WORDS)
    if not counts:
        raise ValueError("Issue contains no usable baseline keyword")
    return counts.most_common(1)[0][0]


def single_keyword_search(
    issue: IssueDetails,
    workspace: ManifestWorkspace,
    *,
    max_hits: int = MAX_BASELINE_HITS,
) -> dict[str, Any]:
    keyword = select_keyword(issue)
    hits: list[dict[str, Any]] = []
    errors: list[str] = []
    for path in workspace.paths_in_scope():
        try:
            _, content = workspace.read_text(path)
        except WorkspaceAccessError as error:
            errors.append(f"{path}: {error}")
            continue
        for line_number, line in enumerate(content.splitlines(), start=1):
            if keyword.lower() in line.lower():
                hits.append({"path": path, "line": line_number, "text": line[:500]})
                if len(hits) >= max_hits:
                    return {
                        "keyword": keyword,
                        "hits": hits,
                        "errors": errors,
                        "truncated": True,
                    }
    return {"keyword": keyword, "hits": hits, "errors": errors, "truncated": False}


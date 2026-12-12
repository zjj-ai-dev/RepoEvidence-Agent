from __future__ import annotations

import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from repoevidence.infrastructure.github_issue_client import (
    GitHubIssueClient,
    GitHubRateLimitError,
    IssueFetchError,
    parse_issue_url,
    read_issue_file,
)


def test_parse_github_issue_url_and_derive_repository() -> None:
    reference = parse_issue_url("https://github.com/pallets/flask/issues/123")
    assert reference.api_url == "https://api.github.com/repos/pallets/flask/issues/123"
    assert reference.repository_url == "https://github.com/pallets/flask.git"


def test_invalid_issue_url_is_rejected() -> None:
    with pytest.raises(ValueError):
        parse_issue_url("https://github.com/pallets/flask/pull/123")


def test_offline_issue_file_uses_first_line_as_title(tmp_path: Path) -> None:
    path = tmp_path / "issue.md"
    path.write_text("# Loader fails\n\nObserved on startup.\n", encoding="utf-8")
    issue = read_issue_file(path)
    assert issue.title == "Loader fails"
    assert issue.body == "Observed on startup."


def test_github_rate_limit_error_preserves_safe_diagnostic_metadata(monkeypatch) -> None:
    headers = Message()
    headers["X-RateLimit-Resource"] = "core"
    headers["X-RateLimit-Limit"] = "60"
    headers["X-RateLimit-Remaining"] = "0"
    headers["X-RateLimit-Reset"] = "1797064298"
    error = urllib.error.HTTPError(
        "https://api.github.com/repos/example/repo/issues/1",
        403,
        "rate limited",
        headers,
        None,
    )
    def raise_rate_limit(*_args, **_kwargs):
        raise error

    monkeypatch.setattr("urllib.request.urlopen", raise_rate_limit)

    with pytest.raises(GitHubRateLimitError) as caught:
        GitHubIssueClient(token=None).fetch("https://github.com/example/repo/issues/1")

    message = str(caught.value)
    assert "HTTP 403" in message
    assert "resource=core" in message
    assert "limit=60" in message
    assert "remaining=0" in message
    assert "reset=2026-12-12" in message


def test_github_forbidden_is_not_misreported_as_exhausted_quota(monkeypatch) -> None:
    headers = Message()
    headers["X-RateLimit-Resource"] = "core"
    headers["X-RateLimit-Remaining"] = "12"
    error = urllib.error.HTTPError(
        "https://api.github.com/repos/example/repo/issues/1",
        403,
        "forbidden",
        headers,
        None,
    )

    def raise_forbidden(*_args, **_kwargs):
        raise error

    monkeypatch.setattr("urllib.request.urlopen", raise_forbidden)
    with pytest.raises(IssueFetchError) as caught:
        GitHubIssueClient(token=None).fetch("https://github.com/example/repo/issues/1")

    assert caught.value.failure_code == "github_forbidden"
    assert "remaining=12" in str(caught.value)


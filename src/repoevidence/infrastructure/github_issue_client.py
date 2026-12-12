"""Small GitHub public-Issue API client with explicit failure messages."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from repoevidence.domain.investigation import IssueDetails

ISSUE_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/issues/(?P<number>[1-9]\d*)/?$"
)


class IssueFetchError(RuntimeError):
    """The public GitHub Issue could not be retrieved or decoded."""

    failure_code = "github_issue_fetch_failed"

    def __init__(self, message: str, *, failure_code: str | None = None) -> None:
        self.failure_code = failure_code or type(self).failure_code
        super().__init__(message)


class GitHubRateLimitError(IssueFetchError):
    """GitHub refused an Issue request because an API rate limit was reached."""

    failure_code = "github_rate_limit"


@dataclass(frozen=True)
class GitHubIssueReference:
    owner: str
    repository: str
    number: int

    @property
    def repository_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repository}.git"

    @property
    def api_url(self) -> str:
        return (
            f"https://api.github.com/repos/{self.owner}/"
            f"{self.repository}/issues/{self.number}"
        )


def parse_issue_url(url: str) -> GitHubIssueReference:
    match = ISSUE_URL_RE.fullmatch(url.strip())
    if match is None:
        raise ValueError("Issue URL must look like https://github.com/owner/repo/issues/123")
    return GitHubIssueReference(
        owner=match.group("owner"),
        repository=match.group("repo"),
        number=int(match.group("number")),
    )


class GitHubIssueClient:
    def __init__(self, timeout_seconds: float = 20.0, token: str | None = None) -> None:
        self.timeout_seconds = timeout_seconds
        self.token = token if token is not None else os.getenv("GITHUB_TOKEN")

    def fetch(self, issue_url: str) -> tuple[IssueDetails, str]:
        reference = parse_issue_url(issue_url)
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "RepoEvidence-Agent/1.0",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(reference.api_url, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            remaining = error.headers.get("X-RateLimit-Remaining")
            resource = error.headers.get("X-RateLimit-Resource", "unknown")
            limit = error.headers.get("X-RateLimit-Limit", "unknown")
            reset = error.headers.get("X-RateLimit-Reset")
            retry_after = error.headers.get("Retry-After")
            if error.code == 429 or (error.code == 403 and remaining == "0"):
                reset_text = "unknown"
                if reset and reset.isdigit():
                    reset_text = datetime.fromtimestamp(
                        int(reset), tz=UTC
                    ).strftime("%Y-%m-%d %H:%M:%S UTC")
                message = (
                    "GitHub API rate limit exceeded "
                    f"(HTTP {error.code}; resource={resource}; limit={limit}; "
                    f"remaining={remaining or 'unknown'}; reset={reset_text})"
                )
                if retry_after and retry_after.isdigit():
                    message += f"; retry-after={retry_after}s"
                message += ". Configure your own GITHUB_TOKEN or retry after the reset."
                raise GitHubRateLimitError(message) from error
            if error.code == 403:
                raise IssueFetchError(
                    "GitHub API denied access to this Issue "
                    f"(HTTP 403; resource={resource}; "
                    f"remaining={remaining or 'unknown'}).",
                    failure_code="github_forbidden",
                ) from error
            if error.code == 401:
                raise IssueFetchError(
                    "GitHub API authentication failed (HTTP 401). Check your own GITHUB_TOKEN.",
                    failure_code="github_auth_failed",
                ) from error
            if error.code == 404:
                raise IssueFetchError(
                    "GitHub Issue not found or not publicly accessible (HTTP 404).",
                    failure_code="github_issue_not_found",
                ) from error
            raise IssueFetchError(
                f"GitHub API returned HTTP {error.code}.",
                failure_code="github_http_error",
            ) from error
        except (urllib.error.URLError, TimeoutError) as error:
            reason = getattr(error, "reason", None)
            reason_type = type(reason).__name__ if reason is not None else type(error).__name__
            raise IssueFetchError(
                "GitHub API network request failed "
                f"({reason_type}; DNS, TLS, connection, or timeout).",
                failure_code="github_network_error",
            ) from error
        except (UnicodeError, json.JSONDecodeError) as error:
            raise IssueFetchError(
                "GitHub API returned an invalid JSON response.",
                failure_code="github_invalid_response",
            ) from error

        if "pull_request" in payload:
            raise IssueFetchError(
                "The URL identifies a pull request, not an Issue.",
                failure_code="issue_url_is_pull_request",
            )
        title = payload.get("title")
        body = payload.get("body") or ""
        html_url = payload.get("html_url") or issue_url
        if not isinstance(title, str) or not title.strip() or not isinstance(body, str):
            raise IssueFetchError(
                "GitHub API response is missing Issue title/body fields.",
                failure_code="github_invalid_response",
            )
        return IssueDetails(title=title, body=body, url=html_url), reference.repository_url


def read_issue_file(path: Path, title: str | None = None) -> IssueDetails:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValueError(f"Cannot read UTF-8 issue file: {path}") from error
    if not text.strip():
        raise ValueError("Issue file is empty")
    lines = text.splitlines()
    first_nonempty = next((index for index, line in enumerate(lines) if line.strip()), 0)
    if title is None:
        inferred = lines[first_nonempty].strip()
        title = inferred[2:].strip() if inferred.startswith("# ") else inferred
        body_lines = lines[first_nonempty + 1 :]
        body = "\n".join(body_lines).strip()
    else:
        body = text.strip()
    return IssueDetails(title=title, body=body)


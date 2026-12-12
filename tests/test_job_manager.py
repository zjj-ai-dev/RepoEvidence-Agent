from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repoevidence.api.artifacts import ArtifactStore
from repoevidence.api.job_manager import (
    JobCapacityError,
    JobManager,
    _report_end_reason,
    safe_error,
)
from repoevidence.api.schemas import (
    CreateInvestigationRequest,
    InvestigationRun,
    RunPhase,
    RunState,
)
from repoevidence.domain.investigation import InvestigationStatus
from repoevidence.infrastructure.github_issue_client import GitHubRateLimitError


class BlockingService:
    def __init__(self, started: threading.Event) -> None:
        self.started = started

    def investigate(self, request: Any, *, context: Any) -> Any:
        del request
        self.started.set()
        while not context.should_stop():
            time.sleep(0.005)
        return type(
            "Report",
            (),
            {"status": InvestigationStatus.CANCELLED, "error": "Stopped by user."},
        )()


def _submission() -> CreateInvestigationRequest:
    return CreateInvestigationRequest.model_validate(
        {
            "repository_url": "https://github.com/example/project.git",
            "commit": "a" * 40,
            "issue": {"kind": "text", "title": "Issue", "body": "Body"},
        }
    )


def test_job_manager_cancel_transitions_through_cancelling(tmp_path: Path) -> None:
    started = threading.Event()
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    manager = JobManager(
        store=store,
        service_factory=lambda _request: BlockingService(started),  # type: ignore[arg-type]
    )
    job = manager.submit(_submission())
    assert started.wait(1)
    cancelling = manager.cancel(job.run_id)
    assert cancelling.state == RunState.CANCELLING
    for _ in range(100):
        current = manager.get(job.run_id)
        if current.state == RunState.CANCELLED:
            break
        time.sleep(0.01)
    manager.close()
    assert current.state == RunState.CANCELLED
    assert current.outcome == "cancelled"


def test_job_manager_enforces_bounded_capacity(tmp_path: Path) -> None:
    started = threading.Event()
    manager = JobManager(
        store=ArtifactStore(tmp_path / "results", tmp_path / "snapshots"),
        service_factory=lambda _request: BlockingService(started),  # type: ignore[arg-type]
        max_workers=1,
        max_pending=0,
    )
    first = manager.submit(_submission())
    assert started.wait(1)
    try:
        manager.submit(_submission())
        raise AssertionError("queue capacity should have been enforced")
    except JobCapacityError:
        pass
    manager.cancel(first.run_id)
    manager.close()


def test_restart_marks_incomplete_job_interrupted(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    now = datetime.now(UTC)
    store.write_job(
        InvestigationRun(
            run_id="20261211T000000Z-aaaaaaaaaa",
            state=RunState.RUNNING,
            phase=RunPhase.AGENT,
            created_at=now,
            updated_at=now,
            repository_url="https://github.com/example/project.git",
            commit="a" * 40,
            issue_kind="text",
            issue_reference="Issue",
        )
    )
    manager = JobManager(store=store, service_factory=lambda _request: None)  # type: ignore[arg-type]
    recovered = manager.get("20261211T000000Z-aaaaaaaaaa")
    manager.close()
    assert recovered.state == RunState.INTERRUPTED
    assert recovered.end_reason == "service_restart"


def test_issue_fetch_failure_persists_trace_and_distinguishes_rate_limit(
    tmp_path: Path,
) -> None:
    class RateLimitedIssueClient:
        def fetch(self, _url: str) -> Any:
            raise GitHubRateLimitError(
                "GitHub API rate limit exceeded (HTTP 403; resource=core; "
                "limit=60; remaining=0; reset=2026-12-12 08:31:38 UTC)."
            )

    submission = CreateInvestigationRequest.model_validate(
        {
            "repository_url": "https://github.com/example/project.git",
            "commit": "a" * 40,
            "issue": {"kind": "url", "url": "https://github.com/example/project/issues/12"},
        }
    )
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    manager = JobManager(
        store=store,
        service_factory=lambda _request: (_ for _ in ()).throw(
            AssertionError("Agent service must not start before Issue retrieval")
        ),  # type: ignore[arg-type]
        issue_client=RateLimitedIssueClient(),  # type: ignore[arg-type]
    )
    job = manager.submit(submission)
    for _ in range(100):
        current = manager.get(job.run_id)
        if current.state == RunState.FAILED:
            break
        time.sleep(0.01)
    events = store.trace_events(job.run_id)
    manager.close()

    assert current.state == RunState.FAILED
    assert current.end_reason == "github_rate_limit"
    assert current.report_available is False
    assert current.last_sequence == 2
    assert [event["sequence"] for event in events] == [1, 2]
    assert events[0]["event_type"] == "phase"
    assert events[0]["message"] == "fetching_issue"
    assert events[1]["event_type"] == "run_error"
    assert "HTTP 403" in events[1]["message"]
    assert "remaining=0" in events[1]["message"]


def test_snapshot_errors_get_specific_end_reasons() -> None:
    class Report:
        status = InvestigationStatus.TOOL_ERROR

        def __init__(self, error: str) -> None:
            self.error = error

    assert _report_end_reason(
        Report("GitCommandError: Unable to resolve revision to a commit: deadbeef")
    ) == "commit_not_found"
    assert _report_end_reason(
        Report("GitCommandError: fatal: unable to access repository")
    ) == "repository_clone_failed"
    assert _report_end_reason(
        type("ModelReport", (), {"status": InvestigationStatus.MODEL_ERROR, "error": "timeout"})()
    ) == "model_error"


def test_safe_error_redacts_provider_and_github_credentials(monkeypatch) -> None:
    monkeypatch.setenv("REPOEVIDENCE_API_KEY", "model-secret-sentinel")
    monkeypatch.setenv("GITHUB_TOKEN", "github-secret-sentinel")

    safe = safe_error(
        "failure api_key=model-secret-sentinel authorization=Bearer github-secret-sentinel"
    )

    assert "model-secret-sentinel" not in safe
    assert "github-secret-sentinel" not in safe
    assert "[REDACTED]" in safe

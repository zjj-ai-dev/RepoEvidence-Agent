"""Bounded, single-process execution for synchronous investigation runs."""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from repoevidence.api.artifacts import ArtifactNotFoundError, ArtifactStore
from repoevidence.api.schemas import (
    CreateInvestigationRequest,
    InvestigationRun,
    RunPhase,
    RunState,
)
from repoevidence.domain.investigation import (
    InvestigationRequest,
    InvestigationStatus,
    IssueDetails,
)
from repoevidence.infrastructure.github_issue_client import GitHubIssueClient, IssueFetchError
from repoevidence.services.execution import InvestigationExecutionContext
from repoevidence.services.investigation_service import InvestigationService

ServiceFactory = Callable[[CreateInvestigationRequest], InvestigationService]
CompletionCallback = Callable[[InvestigationRun], None]
_SECRET_PATTERN = re.compile(
    r"(?i)(authorization|api[_-]?key|access[_-]?token|password)(\s*[:=]\s*)([^\s,;}]+)"
)
_TERMINAL_STATES = {
    RunState.SUCCEEDED,
    RunState.FAILED,
    RunState.CANCELLED,
    RunState.INTERRUPTED,
}


class JobCapacityError(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def new_run_id() -> str:
    return f"{_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:10]}"


def safe_error(message: str) -> str:
    redacted = _SECRET_PATTERN.sub(r"\1\2[REDACTED]", message)
    for name in ("REPOEVIDENCE_API_KEY", "GITHUB_TOKEN"):
        secret = os.getenv(name)
        if secret:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted[:500]


def _safe_error(error: BaseException) -> str:
    return safe_error(f"{type(error).__name__}: {error}")


def _failure_reason(error: BaseException) -> str:
    issue_code = getattr(error, "failure_code", None)
    if isinstance(issue_code, str):
        return issue_code
    if isinstance(error, ValueError) and "Issue URL and repository URL" in str(error):
        return "issue_repository_mismatch"
    if isinstance(error, TimeoutError):
        return "request_timeout"
    if isinstance(error, IssueFetchError):
        return "github_issue_fetch_failed"
    return "worker_error"


def _report_end_reason(report: Any) -> str:
    status = (
        report.status.value
        if isinstance(report.status, InvestigationStatus)
        else str(report.status)
    )
    error = str(report.error or "")
    lower = error.lower()
    if status == InvestigationStatus.MODEL_ERROR.value:
        return "model_error"
    if status == InvestigationStatus.TOOL_ERROR.value:
        if "unable to resolve revision to a commit" in lower:
            return "commit_not_found"
        if "gitcommanderror" in lower or "git command timed out" in lower:
            return "repository_clone_failed"
    return status


def _repository_identity(url: str) -> tuple[str, str]:
    parts = [part for part in urlparse(url).path.split("/") if part]
    owner = parts[0].lower()
    repository = parts[1].removesuffix(".git").lower()
    return owner, repository


class JobManager:
    def __init__(
        self,
        *,
        store: ArtifactStore,
        service_factory: ServiceFactory,
        max_workers: int = 1,
        max_pending: int = 8,
        max_run_seconds: int = 900,
        issue_client: GitHubIssueClient | None = None,
        completion_callback: CompletionCallback | None = None,
    ) -> None:
        if max_workers <= 0 or max_pending < 0:
            raise ValueError("Job capacity values must be non-negative and include one worker")
        self.store = store
        self.service_factory = service_factory
        self.max_workers = max_workers
        self.max_pending = max_pending
        self.max_run_seconds = max_run_seconds
        self.issue_client = issue_client or GitHubIssueClient()
        self.completion_callback = completion_callback
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="repoevidence-investigation",
        )
        self._capacity = threading.BoundedSemaphore(max_workers + max_pending)
        self._lock = threading.RLock()
        self._jobs: dict[str, InvestigationRun] = {}
        self._submissions: dict[str, CreateInvestigationRequest] = {}
        self._stops: dict[str, threading.Event] = {}
        self._futures: dict[str, Future[None]] = {}
        self._recover_jobs()

    def _recover_jobs(self) -> None:
        for job in self.store.list_jobs():
            if job.state not in _TERMINAL_STATES:
                job.state = RunState.INTERRUPTED
                job.phase = RunPhase.FINISHED
                job.outcome = None
                job.end_reason = "service_restart"
                job.error = "The local service restarted before this run completed."
                job.finished_at = _now()
                job.updated_at = job.finished_at
                job.report_available = (
                    self.store.run_dir(job.run_id) / "report.json"
                ).is_file()
                self.store.write_job(job)
            self._jobs[job.run_id] = job

    def submit(
        self, submission: CreateInvestigationRequest, *, run_id: str | None = None
    ) -> InvestigationRun:
        if not self._capacity.acquire(blocking=False):
            raise JobCapacityError("Investigation queue is full")
        run_id = run_id or new_run_id()
        if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{10}", run_id):
            self._capacity.release()
            raise ValueError("Invalid run id")
        reference = (
            str(submission.issue.url)
            if submission.issue.kind == "url"
            else submission.issue.title
        )
        job = InvestigationRun(
            run_id=run_id,
            state=RunState.QUEUED,
            phase=RunPhase.ACCEPTED,
            created_at=_now(),
            updated_at=_now(),
            repository_url=str(submission.repository_url),
            commit=submission.commit,
            issue_kind=submission.issue.kind,
            issue_reference=reference,
        )
        stop = threading.Event()
        job_file_created = False
        try:
            with self._lock:
                if run_id in self._jobs or (self.store.run_dir(run_id) / "job.json").exists():
                    raise ValueError("Run id already exists")
                self._jobs[run_id] = job
                self._submissions[run_id] = submission
                self._stops[run_id] = stop
                self.store.write_job(job)
                job_file_created = True
                self._futures[run_id] = self._executor.submit(self._execute, run_id)
        except Exception:
            with self._lock:
                self._jobs.pop(run_id, None)
                self._submissions.pop(run_id, None)
                self._stops.pop(run_id, None)
                self._futures.pop(run_id, None)
                if job_file_created:
                    try:
                        self.store.remove_unstarted_job(run_id)
                    except OSError:
                        pass
            self._capacity.release()
            raise
        return job.model_copy(deep=True)

    def _execute(self, run_id: str) -> None:
        timer = threading.Timer(self.max_run_seconds, self._timeout, args=(run_id,))
        timer.daemon = True
        timer.start()
        try:
            self._update(
                run_id,
                state=RunState.RUNNING,
                phase=RunPhase.FETCHING_ISSUE,
                started_at=_now(),
            )
            submission = self._submissions[run_id]
            stop = self._stops[run_id]
            self._record_event(
                run_id,
                {
                    "event_type": "phase",
                    "result_status": "started",
                    "message": RunPhase.FETCHING_ISSUE.value,
                },
            )
            if stop.is_set():
                self._finish_cancelled(run_id, "cancelled_before_start")
                return
            if submission.issue.kind == "url":
                issue, derived_repository = self.issue_client.fetch(str(submission.issue.url))
                if _repository_identity(derived_repository) != _repository_identity(
                    str(submission.repository_url)
                ):
                    raise ValueError(
                        "Issue URL and repository URL must identify the same repository"
                    )
            else:
                issue = IssueDetails(
                    title=submission.issue.title,
                    body=submission.issue.body,
                )
            self._record_event(
                run_id,
                {
                    "event_type": "phase",
                    "result_status": "completed",
                    "message": RunPhase.FETCHING_ISSUE.value,
                },
            )
            request = InvestigationRequest(
                issue=issue,
                repository_url=submission.repository_url,
                requested_revision=submission.commit,
            )
            service = self.service_factory(submission)
            report = service.investigate(
                request,
                context=InvestigationExecutionContext(
                    run_id=run_id,
                    stop_requested=stop.is_set,
                    event_sink=lambda event: self._handle_event(run_id, event),
                ),
            )
            if report.status == InvestigationStatus.CANCELLED:
                state = RunState.CANCELLED
            elif report.status in {
                InvestigationStatus.COMPLETED,
                InvestigationStatus.INSUFFICIENT_EVIDENCE,
            }:
                state = RunState.SUCCEEDED
            else:
                state = RunState.FAILED
            self._update(
                run_id,
                state=state,
                phase=RunPhase.FINISHED,
                outcome=report.status,
                end_reason=_report_end_reason(report),
                error=safe_error(report.error) if report.error else None,
                report_available=True,
                finished_at=_now(),
            )
        except Exception as error:
            if self._stops[run_id].is_set():
                self._finish_cancelled(run_id, "cancelled_during_setup")
            else:
                reason = _failure_reason(error)
                self._record_event(
                    run_id,
                    {
                        "event_type": "run_error",
                        "result_status": "error",
                        "error_type": type(error).__name__,
                        "message": _safe_error(error),
                    },
                )
                self._update(
                    run_id,
                    state=RunState.FAILED,
                    phase=RunPhase.FINISHED,
                    end_reason=reason,
                    error=_safe_error(error),
                    report_available=False,
                    finished_at=_now(),
                )
        finally:
            timer.cancel()
            callback = self.completion_callback
            if callback is not None:
                try:
                    callback(self.get(run_id))
                except Exception:
                    # Metadata promotion must not turn a completed agent run into a worker error.
                    logging.getLogger(__name__).exception(
                        "post-run metadata callback failed for %s", run_id
                    )
            with self._lock:
                self._submissions.pop(run_id, None)
                self._stops.pop(run_id, None)
            self._capacity.release()

    def set_completion_callback(self, callback: CompletionCallback | None) -> None:
        self.completion_callback = callback

    def _handle_event(self, run_id: str, event: dict[str, Any]) -> None:
        changes: dict[str, Any] = {"last_sequence": int(event.get("sequence") or 0)}
        if event.get("event_type") == "phase":
            phase = event.get("message")
            if phase in {item.value for item in RunPhase}:
                changes["phase"] = RunPhase(phase)
        self._update(run_id, **changes)

    def _record_event(self, run_id: str, event: dict[str, Any]) -> None:
        try:
            record = self.store.append_trace_event(run_id, event)
        except (OSError, ValueError):
            # The job state must still be finalized if disk tracing itself fails.
            return
        self._handle_event(run_id, record)

    def _timeout(self, run_id: str) -> None:
        with self._lock:
            stop = self._stops.get(run_id)
            job = self._jobs.get(run_id)
            if stop is None or job is None or job.state in _TERMINAL_STATES:
                return
            stop.set()
        self._update(
            run_id,
            state=RunState.CANCELLING,
            end_reason="run_timeout",
            error=f"Run exceeded the {self.max_run_seconds}-second wall-clock budget.",
        )

    def _finish_cancelled(self, run_id: str, reason: str) -> None:
        self._update(
            run_id,
            state=RunState.CANCELLED,
            phase=RunPhase.FINISHED,
            outcome=InvestigationStatus.CANCELLED,
            end_reason=reason,
            finished_at=_now(),
        )

    def _update(self, run_id: str, **changes: Any) -> InvestigationRun:
        with self._lock:
            job = self._jobs[run_id]
            for name, value in changes.items():
                setattr(job, name, value)
            job.updated_at = _now()
            self.store.write_job(job)
            return job.model_copy(deep=True)

    def get(self, run_id: str) -> InvestigationRun:
        with self._lock:
            job = self._jobs.get(run_id)
            if job is None:
                try:
                    job = self.store.read_job(run_id)
                except ArtifactNotFoundError:
                    raise
                self._jobs[run_id] = job
            return job.model_copy(deep=True)

    def list(self, limit: int = 50) -> list[InvestigationRun]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda item: item.created_at, reverse=True)
            return [job.model_copy(deep=True) for job in jobs[:limit]]

    def cancel(self, run_id: str) -> InvestigationRun:
        with self._lock:
            job = self.get(run_id)
            if job.state in _TERMINAL_STATES:
                return job
            stop = self._stops.get(run_id)
            if stop is None:
                raise ArtifactNotFoundError("Run is not active")
            stop.set()
            future = self._futures.get(run_id)
            if job.state == RunState.QUEUED and future is not None and future.cancel():
                self._capacity.release()
                self._submissions.pop(run_id, None)
                self._stops.pop(run_id, None)
                return self._update(
                    run_id,
                    state=RunState.CANCELLED,
                    phase=RunPhase.FINISHED,
                    end_reason="cancelled_while_queued",
                    finished_at=_now(),
                )
        return self._update(run_id, state=RunState.CANCELLING, end_reason="user_cancelled")

    def counts(self) -> tuple[int, int]:
        with self._lock:
            active = sum(
                job.state in {RunState.RUNNING, RunState.CANCELLING}
                for job in self._jobs.values()
            )
            queued = sum(job.state == RunState.QUEUED for job in self._jobs.values())
            return active, queued

    def close(self) -> None:
        with self._lock:
            for stop in self._stops.values():
                stop.set()
        self._executor.shutdown(wait=False, cancel_futures=True)

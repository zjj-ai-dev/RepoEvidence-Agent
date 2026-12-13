"""REST and SSE endpoints for the local investigation workbench."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse

from repoevidence.api.artifacts import ArtifactNotFoundError, ArtifactStore
from repoevidence.api.job_manager import JobCapacityError, JobManager, safe_error
from repoevidence.api.schemas import (
    CancelResponse,
    CreateInvestigationRequest,
    CreateInvestigationResponse,
    HealthResponse,
    InvestigationRun,
    InvestigationRunList,
    RunState,
    SourceResponse,
)
from repoevidence.config import Settings
from repoevidence.domain.investigation import InvestigationReport
from repoevidence.services.manifest_workspace import WorkspaceAccessError
from repoevidence.services.reporting import render_markdown
from repoevidence.services.workspace_service import InvestigationNotFound

router = APIRouter(prefix="/api/v1")
_TERMINAL = {
    RunState.SUCCEEDED,
    RunState.FAILED,
    RunState.CANCELLED,
    RunState.INTERRUPTED,
}


def _services(request: Request) -> tuple[JobManager, ArtifactStore, Settings]:
    return request.app.state.jobs, request.app.state.artifacts, request.app.state.settings


def _ensure_visible(request: Request, run_id: str) -> None:
    try:
        request.app.state.workspaces.ensure_visible(run_id)
    except InvestigationNotFound as error:
        raise HTTPException(status_code=404, detail="Investigation not found") from error


@router.post(
    "/investigations",
    response_model=CreateInvestigationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_investigation(
    payload: CreateInvestigationRequest,
    request: Request,
) -> CreateInvestigationResponse:
    jobs, _, settings = _services(request)
    try:
        settings.validate()
    except ValueError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    try:
        job = jobs.submit(payload)
    except JobCapacityError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error
    return CreateInvestigationResponse(
        run_id=job.run_id,
        state=job.state,
        status_url=f"/api/v1/investigations/{job.run_id}",
        events_url=f"/api/v1/investigations/{job.run_id}/events",
    )


@router.get("/investigations", response_model=InvestigationRunList)
def list_investigations(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> InvestigationRunList:
    jobs, _, _ = _services(request)
    visible = [
        job
        for job in jobs.list(10_000)
        if not request.app.state.workspace_database.is_deleted_or_inactive(job.run_id)
    ]
    return InvestigationRunList(items=visible[:limit])


@router.get("/investigations/{run_id}", response_model=InvestigationRun)
def get_investigation(run_id: str, request: Request) -> InvestigationRun:
    jobs, _, _ = _services(request)
    _ensure_visible(request, run_id)
    try:
        return jobs.get(run_id)
    except ArtifactNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post("/investigations/{run_id}/cancel", response_model=CancelResponse)
def cancel_investigation(run_id: str, request: Request) -> CancelResponse:
    jobs, _, _ = _services(request)
    _ensure_visible(request, run_id)
    try:
        job = jobs.cancel(run_id)
    except ArtifactNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return CancelResponse(run_id=run_id, state=job.state)


@router.get("/investigations/{run_id}/report", response_model=InvestigationReport)
def get_report(run_id: str, request: Request) -> InvestigationReport:
    _, artifacts, _ = _services(request)
    _ensure_visible(request, run_id)
    try:
        report = artifacts.read_report(run_id)
        return report.model_copy(
            update={"error": safe_error(report.error) if report.error else None}
        )
    except ArtifactNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


def _report_filename(report: InvestigationReport, extension: str) -> str:
    repository = PurePosixPath(report.repository_url.path or "").name.removesuffix(".git")
    repository = re.sub(r"[^a-z0-9-]+", "-", repository.lower()).strip("-") or "repository"
    issue = re.search(r"/issues/(\d+)(?:/|$)", str(report.issue.url or ""))
    label = f"issue-{issue.group(1)}" if issue else "investigation"
    return f"{repository}-{label}-{report.run_id}-report.{extension}"


@router.get("/investigations/{run_id}/report.md", response_class=Response)
def get_markdown_report(run_id: str, request: Request) -> Response:
    _, artifacts, _ = _services(request)
    _ensure_visible(request, run_id)
    try:
        report = artifacts.read_report(run_id)
    except ArtifactNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return Response(
        content=render_markdown(report),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{_report_filename(report, "md")}"'},
    )


@router.get("/investigations/{run_id}/report.json", response_class=Response)
def download_json_report(run_id: str, request: Request) -> Response:
    report = get_report(run_id, request)
    return Response(
        content=report.model_dump_json(indent=2),
        media_type="application/json; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{_report_filename(report, "json")}"'
        },
    )


@router.get("/investigations/{run_id}/source", response_model=SourceResponse)
def get_source(
    run_id: str,
    request: Request,
    path: Annotated[str, Query(min_length=1, max_length=500)],
    start_line: Annotated[int, Query(ge=1)] = 1,
    end_line: Annotated[int, Query(ge=1)] = 200,
) -> SourceResponse:
    _, artifacts, _ = _services(request)
    _ensure_visible(request, run_id)
    try:
        return SourceResponse.model_validate(
            artifacts.read_source(run_id, path, start_line, end_line)
        )
    except ArtifactNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except WorkspaceAccessError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


def _sse(event: str, data: dict[str, object], *, event_id: int | None = None) -> str:
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}")
    return "\n".join(lines) + "\n\n"


@router.get("/investigations/{run_id}/events")
async def investigation_events(
    run_id: str,
    request: Request,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    after: Annotated[int, Query(ge=0)] = 0,
) -> StreamingResponse:
    jobs, artifacts, _ = _services(request)
    _ensure_visible(request, run_id)
    try:
        jobs.get(run_id)
    except ArtifactNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    cursor = after
    if last_event_id:
        try:
            cursor = max(cursor, int(last_event_id))
        except ValueError as error:
            raise HTTPException(
                status_code=400,
                detail="Last-Event-ID must be an integer",
            ) from error

    async def stream():
        nonlocal cursor
        last_heartbeat = time.monotonic()
        terminal_empty_polls = 0
        while True:
            if await request.is_disconnected():
                return
            events = artifacts.trace_events(run_id, cursor)
            if events:
                terminal_empty_polls = 0
                for event in events:
                    sequence = int(event["sequence"])
                    cursor = max(cursor, sequence)
                    yield _sse("trace", event, event_id=sequence)
            job = jobs.get(run_id)
            if job.state in _TERMINAL and not events:
                terminal_empty_polls += 1
                if terminal_empty_polls >= 2:
                    yield _sse(
                        "end",
                        {"run_id": run_id, "state": job.state.value, "outcome": job.outcome},
                    )
                    return
            if time.monotonic() - last_heartbeat >= 15:
                yield ": heartbeat\n\n"
                last_heartbeat = time.monotonic()
            await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/health", response_model=HealthResponse)
def health(request: Request, response: Response) -> HealthResponse:
    jobs, _, settings = _services(request)
    configured = bool(settings.api_key and settings.base_url and settings.model)
    active, queued = jobs.counts()
    state = "ok" if configured else "degraded"
    if not configured:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(
        status=state,
        model_configured=configured,
        active_runs=active,
        queued_runs=queued,
    )

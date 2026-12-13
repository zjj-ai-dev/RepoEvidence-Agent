"""HTTP endpoints for persistent workspaces and owned investigations."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request, status

from repoevidence.api.job_manager import JobCapacityError, JobManager
from repoevidence.api.schemas import (
    CreateInvestigationResponse,
    CreateWorkspaceRequest,
    DeleteResponse,
    InvestigationParameters,
    InvestigationRun,
    MigrationStatus,
    RenameRequest,
    Workspace,
    WorkspaceInvestigation,
    WorkspaceInvestigationList,
    WorkspaceInvestigationRequest,
    WorkspaceList,
)
from repoevidence.services.workspace_service import (
    ActiveInvestigationsError,
    InvestigationNotFound,
    WorkspaceNotFound,
)

router = APIRouter(prefix="/api/v1")


def _state(request: Request) -> tuple[JobManager, Any]:
    return request.app.state.jobs, request.app.state.workspaces


def _workspace_model(row: dict[str, Any]) -> Workspace:
    return Workspace(
        id=row["id"],
        name=row["name"],
        repository_url=row["repo_url"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        investigation_count=int(row.get("investigation_count", 0)),
        origin=row["origin"],
    )


def _workspace_run_model(job: InvestigationRun, row: dict[str, Any]) -> WorkspaceInvestigation:
    values = job.model_dump()
    values["report_available"] = bool(row.get("current_report_run_id"))
    return WorkspaceInvestigation(
        **values,
        investigation_id=row["investigation_id"],
        latest_attempt_run_id=row["latest_attempt_run_id"],
        current_report_run_id=row.get("current_report_run_id"),
        name=row["name"],
        workspace_id=row["workspace_id"],
        name_updated_at=row["updated_at"],
        parameters_source=row["parameters_source"],
    )


@router.get("/workspaces/migration-status", response_model=MigrationStatus)
def migration_status(request: Request) -> MigrationStatus:
    _, workspaces = _state(request)
    return MigrationStatus(**workspaces.database.migration_stats())


@router.get("/workspaces", response_model=WorkspaceList)
def list_workspaces(request: Request) -> WorkspaceList:
    _, workspaces = _state(request)
    return WorkspaceList(
        items=[_workspace_model(row) for row in workspaces.database.list_workspaces()]
    )


@router.post("/workspaces", response_model=Workspace, status_code=status.HTTP_201_CREATED)
def create_workspace(payload: CreateWorkspaceRequest, request: Request) -> Workspace:
    _, workspaces = _state(request)
    try:
        row = workspaces.create_workspace(payload.name, str(payload.repository_url))
        full = workspaces.database.get_workspace(row["id"])
        assert full is not None
        return _workspace_model(full)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/workspaces/{workspace_id}", response_model=Workspace)
def get_workspace(workspace_id: str, request: Request) -> Workspace:
    _, workspaces = _state(request)
    row = workspaces.database.get_workspace(workspace_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return _workspace_model(row)


@router.patch("/workspaces/{workspace_id}", response_model=Workspace)
def rename_workspace(workspace_id: str, payload: RenameRequest, request: Request) -> Workspace:
    _, workspaces = _state(request)
    name = payload.name.strip()
    if not name or len(name) > 120:
        raise HTTPException(
            status_code=422, detail="Workspace name must contain 1 to 120 characters"
        )
    row = workspaces.database.rename_workspace(workspace_id, name)
    if row is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return _workspace_model(row)


@router.delete("/workspaces/{workspace_id}", response_model=DeleteResponse)
def delete_workspace(workspace_id: str, request: Request) -> DeleteResponse:
    jobs, workspaces = _state(request)
    try:
        if not workspaces.delete_workspace(workspace_id, jobs):
            raise HTTPException(status_code=404, detail="Workspace not found")
    except ActiveInvestigationsError as error:
        raise HTTPException(
            status_code=409,
            detail=f"工作区仍有 {error.count} 个运行中的调查，请先取消并等待结束。",
        ) from error
    return DeleteResponse(deleted=True, message="工作区及其调查已从列表中移除，文件产物保留。")


@router.get(
    "/workspaces/{workspace_id}/investigations",
    response_model=WorkspaceInvestigationList,
)
def list_workspace_investigations(
    workspace_id: str,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> WorkspaceInvestigationList:
    jobs, workspaces = _state(request)
    if workspaces.database.get_workspace(workspace_id) is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    items = []
    for row in workspaces.database.list_investigations(workspace_id)[:limit]:
        try:
            items.append(_workspace_run_model(jobs.get(row["latest_attempt_run_id"]), row))
        except FileNotFoundError as error:
            raise HTTPException(status_code=409, detail="Run metadata is inconsistent") from error
    return WorkspaceInvestigationList(items=items)


@router.post(
    "/workspaces/{workspace_id}/investigations",
    response_model=CreateInvestigationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_workspace_investigation(
    workspace_id: str, payload: WorkspaceInvestigationRequest, request: Request
) -> CreateInvestigationResponse:
    jobs, workspaces = _state(request)
    try:
        job, record = workspaces.create_investigation(workspace_id, payload, jobs)
    except WorkspaceNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except JobCapacityError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(
            status_code=503,
            detail="Investigation could not be accepted; no worker was started.",
        ) from error
    return CreateInvestigationResponse(
        run_id=job.run_id,
        investigation_id=record["investigation_id"],
        state=job.state,
        status_url=f"/api/v1/investigations/{job.run_id}",
        events_url=f"/api/v1/investigations/{job.run_id}/events",
    )


@router.get(
    "/workspaces/{workspace_id}/investigations/{investigation_id}",
    response_model=WorkspaceInvestigation,
)
def get_workspace_investigation(
    workspace_id: str, investigation_id: str, request: Request
) -> WorkspaceInvestigation:
    jobs, workspaces = _state(request)
    row = workspaces.database.get_investigation(investigation_id)
    if row is None or row["workspace_id"] != workspace_id:
        raise HTTPException(status_code=404, detail="Investigation not found")
    try:
        return _workspace_run_model(jobs.get(row["latest_attempt_run_id"]), row)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail="Investigation not found") from error


@router.get(
    "/workspaces/{workspace_id}/investigations/{investigation_id}/parameters",
    response_model=InvestigationParameters,
)
def record_parameters(
    workspace_id: str, investigation_id: str, request: Request
) -> InvestigationParameters:
    _, workspaces = _state(request)
    row = workspaces.database.get_investigation(investigation_id)
    if row is None or row["workspace_id"] != workspace_id:
        raise HTTPException(status_code=404, detail="Investigation not found")
    try:
        return InvestigationParameters(**workspaces.record_parameters(investigation_id))
    except InvestigationNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.post(
    "/workspaces/{workspace_id}/investigations/{investigation_id}/reruns",
    response_model=CreateInvestigationResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def rerun_workspace_investigation(
    workspace_id: str,
    investigation_id: str,
    payload: WorkspaceInvestigationRequest,
    request: Request,
) -> CreateInvestigationResponse:
    jobs, workspaces = _state(request)
    try:
        job, record = workspaces.rerun_investigation(
            workspace_id, investigation_id, payload, jobs
        )
    except (WorkspaceNotFound, InvestigationNotFound) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ActiveInvestigationsError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except JobCapacityError as error:
        raise HTTPException(status_code=429, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(
            status_code=503,
            detail="Investigation could not be accepted; no worker was started.",
        ) from error
    return CreateInvestigationResponse(
        run_id=job.run_id,
        investigation_id=record["investigation_id"],
        state=job.state,
        status_url=f"/api/v1/investigations/{job.run_id}",
        events_url=f"/api/v1/investigations/{job.run_id}/events",
    )


@router.get("/investigations/{run_id}/parameters", response_model=InvestigationParameters)
def investigation_parameters(run_id: str, request: Request) -> InvestigationParameters:
    _, workspaces = _state(request)
    try:
        return InvestigationParameters(**workspaces.run_parameters(run_id))
    except InvestigationNotFound as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.patch("/investigations/{run_id}", response_model=WorkspaceInvestigation)
def rename_investigation(
    run_id: str, payload: RenameRequest, request: Request
) -> WorkspaceInvestigation:
    jobs, workspaces = _state(request)
    name = payload.name.strip()
    if not name or len(name) > 160:
        raise HTTPException(
            status_code=422, detail="Investigation name must contain 1 to 160 characters"
        )
    row = workspaces.database.rename_investigation(run_id, name)
    if row is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    try:
        return _workspace_run_model(jobs.get(row["latest_attempt_run_id"]), row)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail="Investigation not found") from error


@router.delete("/investigations/{run_id}", response_model=DeleteResponse)
def delete_investigation(run_id: str, request: Request) -> DeleteResponse:
    jobs, workspaces = _state(request)
    try:
        if not workspaces.delete_investigation(run_id, jobs):
            raise HTTPException(status_code=404, detail="Investigation not found")
    except ActiveInvestigationsError as error:
        raise HTTPException(
            status_code=409,
            detail="运行中的调查不能删除；请先取消并等待任务结束。",
        ) from error
    return DeleteResponse(deleted=True, message="调查已从历史列表移除，报告和快照文件保留。")

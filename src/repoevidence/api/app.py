"""FastAPI application factory for the local RepoEvidence workbench."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from repoevidence.api.artifacts import ArtifactStore
from repoevidence.api.job_manager import JobManager
from repoevidence.api.routes import router
from repoevidence.api.workspace_routes import router as workspace_router
from repoevidence.bootstrap import RuntimePaths, build_online_investigation_service
from repoevidence.config import Settings
from repoevidence.infrastructure.workspace_database import WorkspaceDatabase
from repoevidence.services.code_retrieval import DEFAULT_RERANK_MODEL
from repoevidence.services.workspace_service import WorkspaceService


def create_app(
    *,
    settings: Settings | None = None,
    job_manager: JobManager | None = None,
    paths: RuntimePaths | None = None,
) -> FastAPI:
    runtime_paths = paths or RuntimePaths.from_environment()
    runtime_settings = settings or Settings.from_environment()
    artifacts = (
        job_manager.store
        if job_manager is not None
        else ArtifactStore(runtime_paths.results_root, runtime_paths.snapshots_root)
    )
    database_root = runtime_paths.results_root.parent
    if job_manager is not None and paths is None:
        database_root = job_manager.store.results_root.parent
    database_path = runtime_paths.database_path or (
        database_root / ".repoevidence" / "db" / "repoevidence.db"
    )
    workspace_database = WorkspaceDatabase(database_path)
    workspaces = WorkspaceService(workspace_database, artifacts)
    jobs = job_manager or JobManager(
        store=artifacts,
        service_factory=lambda submission: build_online_investigation_service(
            settings=runtime_settings,
            paths=runtime_paths,
            max_steps=submission.max_steps,
            format_retries=submission.format_retries,
            max_model_requests=submission.max_model_requests,
            rerank_enabled=submission.rerank,
            retrieval_mode=submission.retrieval_mode,
            initial_retrieval=submission.initial_retrieval,
            rerank_model=os.getenv("REPOEVIDENCE_RERANK_MODEL", DEFAULT_RERANK_MODEL),
        ),
    )
    jobs.set_completion_callback(workspaces.on_run_completed)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        stats = workspaces.migrate_legacy_history()
        _app.state.workspace_migration = stats
        yield
        jobs.close()

    app = FastAPI(
        title="RepoEvidence API",
        version="1.1.0",
        description="Local, read-only repository workspaces and Issue investigation API.",
        lifespan=lifespan,
    )
    app.state.settings = runtime_settings
    app.state.artifacts = artifacts
    app.state.jobs = jobs
    app.state.workspace_database = workspace_database
    app.state.workspaces = workspaces
    app.state.workspace_migration = {"workspaces": 0, "investigations": 0, "warnings": 0}

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
        # FastAPI's default 422 embeds the original input, including pasted Issue text.
        details = [
            {"loc": item.get("loc"), "type": item.get("type"), "msg": item.get("msg")}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    @app.exception_handler(sqlite3.Error)
    async def database_error(_request: Request, _error: sqlite3.Error) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "Workspace metadata storage is temporarily unavailable."},
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Last-Event-ID"],
    )
    app.include_router(router)
    app.include_router(workspace_router)
    return app


app = create_app()

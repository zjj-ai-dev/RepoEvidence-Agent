"""FastAPI application factory for the local RepoEvidence workbench."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from repoevidence.api.artifacts import ArtifactStore
from repoevidence.api.job_manager import JobManager
from repoevidence.api.routes import router
from repoevidence.bootstrap import RuntimePaths, build_online_investigation_service
from repoevidence.config import Settings
from repoevidence.services.code_retrieval import DEFAULT_RERANK_MODEL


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
    jobs = job_manager or JobManager(
        store=artifacts,
        service_factory=lambda submission: build_online_investigation_service(
            settings=runtime_settings,
            paths=runtime_paths,
            max_steps=submission.max_steps,
            format_retries=submission.format_retries,
            max_model_requests=submission.max_model_requests,
            rerank_enabled=submission.rerank,
            rerank_model=DEFAULT_RERANK_MODEL,
        ),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        jobs.close()

    app = FastAPI(
        title="RepoEvidence API",
        version="1.0.0",
        description="Local, read-only Issue investigation API over fixed Git snapshots.",
        lifespan=lifespan,
    )
    app.state.settings = runtime_settings
    app.state.artifacts = artifacts
    app.state.jobs = jobs
    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
        # FastAPI's default 422 embeds the original input, including pasted Issue text.
        details = [
            {"loc": item.get("loc"), "type": item.get("type"), "msg": item.get("msg")}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Last-Event-ID"],
    )
    app.include_router(router)
    return app


app = create_app()

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from repoevidence.api.app import create_app
from repoevidence.api.artifacts import ArtifactStore
from repoevidence.api.job_manager import JobManager
from repoevidence.api.routes import _report_filename
from repoevidence.api.schemas import CreateInvestigationRequest
from repoevidence.bootstrap import RuntimePaths
from repoevidence.config import Settings
from repoevidence.domain.investigation import (
    ExecutionMode,
    InvestigationReport,
    InvestigationStatus,
    IssueDetails,
)
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.investigation_service import InvestigationService
from repoevidence.services.manifest_workspace import ManifestWorkspace


def _tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": f"call-{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _response(content: str | None = None, calls: list[dict[str, Any]] | None = None) -> dict:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


class FakeProvider:
    model = "offline-api-fake-provider"

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = responses

    def respond(self, messages: list[dict], tools: list[dict]) -> dict:
        del messages, tools
        return self.responses.pop(0)


class ExistingSnapshotService:
    def __init__(self, workspace: ManifestWorkspace) -> None:
        self.workspace = workspace

    def create_snapshot(
        self, spec: Any, *, stop_requested: Any | None = None
    ) -> Any:
        del spec
        del stop_requested
        return self.workspace.snapshot


class ExistingScanner:
    def __init__(self, workspace: ManifestWorkspace) -> None:
        self.workspace = workspace

    def scan(self, snapshot: Any) -> Any:
        assert snapshot == self.workspace.snapshot
        return self.workspace.manifest


def _service_factory(
    workspace: ManifestWorkspace,
    results_root: Path,
):
    symbol = PythonAstService(workspace).read_symbol("src/sample.py", "Loader.load")
    draft = {
        "status": "completed",
        "summary": "Loader.load returns a fixed marker.",
        "relevant_files": [
            {
                "path": "src/sample.py",
                "symbol": "Loader.load",
                "reason": "Directly relevant.",
            }
        ],
        "evidence": [
            {
                "path": "src/sample.py",
                "start_line": symbol["start_line"],
                "end_line": symbol["end_line"],
                "symbol": "Loader.load",
                "claim": "The method returns the marker.",
                "quoted_code": symbol["source"],
            }
        ],
        "findings": [{"text": "The marker is literal.", "evidence_indices": [0]}],
        "root_cause_hypotheses": [],
        "missing_information": [],
        "suggested_verification_steps": [],
    }

    def create(_submission: CreateInvestigationRequest) -> InvestigationService:
        return InvestigationService(
            snapshot_service=ExistingSnapshotService(workspace),
            scanner=ExistingScanner(workspace),
            provider=FakeProvider(
                [
                    _response(
                        calls=[
                            _tool_call(
                                "read_symbol",
                                {"path": "src/sample.py", "symbol": "Loader.load"},
                            )
                        ]
                    ),
                    _response(json.dumps(draft)),
                ]
            ),
            results_root=results_root,
            max_steps=4,
            execution_mode=ExecutionMode.OFFLINE_FAKE_PROVIDER,
        )

    return create


def _payload(workspace: ManifestWorkspace) -> dict[str, Any]:
    return {
        "repository_url": str(workspace.snapshot.repository_url),
        "commit": workspace.snapshot.resolved_commit_sha,
        "issue": {
            "kind": "text",
            "title": "Loader marker",
            "body": "Investigate the returned marker.",
        },
        "max_steps": 4,
        "format_retries": 1,
        "max_model_requests": 8,
        "rerank": False,
    }


def test_api_runs_offline_pipeline_replays_sse_and_reads_manifest_source(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    results = tmp_path / "results"
    store = ArtifactStore(results, tmp_path)
    manager = JobManager(
        store=store,
        service_factory=_service_factory(manifest_workspace, results),
    )
    settings = Settings(
        api_key="test-only",
        base_url="https://example.invalid/v1",
        model="fake",
        fallback_models=(),
    )
    app = create_app(
        settings=settings,
        job_manager=manager,
        paths=RuntimePaths(results_root=results, snapshots_root=tmp_path),
    )
    with TestClient(app) as client:
        created = client.post("/api/v1/investigations", json=_payload(manifest_workspace))
        assert created.status_code == 202
        run_id = created.json()["run_id"]
        for _ in range(100):
            status_response = client.get(f"/api/v1/investigations/{run_id}")
            if status_response.json()["state"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        assert status_response.json()["state"] == "succeeded"
        assert status_response.json()["outcome"] == "completed"

        report = client.get(f"/api/v1/investigations/{run_id}/report")
        assert report.status_code == 200
        assert len(report.json()["verified_evidence"]) == 1
        markdown = client.get(f"/api/v1/investigations/{run_id}/report.md")
        downloaded_json = client.get(f"/api/v1/investigations/{run_id}/report.json")
        assert markdown.status_code == downloaded_json.status_code == 200
        assert run_id in markdown.text
        assert "## Issue 标题（原文）" in markdown.text
        assert downloaded_json.json() == report.json()
        assert f"{run_id}-report.md" in markdown.headers["content-disposition"]
        assert f"{run_id}-report.json" in downloaded_json.headers["content-disposition"]

        events = client.get(f"/api/v1/investigations/{run_id}/events")
        assert events.status_code == 200
        assert "event: trace" in events.text
        assert "event: end" in events.text
        ids = [
            int(line.removeprefix("id: "))
            for line in events.text.splitlines()
            if line.startswith("id: ")
        ]
        assert ids == sorted(set(ids))
        replay = client.get(
            f"/api/v1/investigations/{run_id}/events",
            headers={"Last-Event-ID": str(ids[-2])},
        )
        replay_ids = [
            int(line.removeprefix("id: "))
            for line in replay.text.splitlines()
            if line.startswith("id: ")
        ]
        assert replay_ids == [ids[-1]]

        evidence = report.json()["verified_evidence"][0]["citation"]
        source = client.get(
            f"/api/v1/investigations/{run_id}/source",
            params={
                "path": evidence["path"],
                "start_line": evidence["start_line"],
                "end_line": evidence["end_line"],
            },
        )
        assert source.status_code == 200
        assert source.json()["source"] == evidence["quoted_code"]
        forbidden = client.get(
            f"/api/v1/investigations/{run_id}/source",
            params={"path": ".env", "start_line": 1, "end_line": 2},
        )
        assert forbidden.status_code == 403


def test_report_download_names_keep_repository_issue_and_unique_run() -> None:
    def make_report(repository: str, run_id: str) -> InvestigationReport:
        return InvestigationReport(
            run_id=run_id,
            created_at="2026-12-13T00:00:00Z",
            issue=IssueDetails(
                title="Original issue title",
                url=f"https://github.com/example/{repository}/issues/1357",
            ),
            repository_url=f"https://github.com/example/{repository}.git",
            requested_revision="a" * 40,
            status=InvestigationStatus.COMPLETED,
            summary="调查结论",
        )

    first = make_report("marshmallow", "20261213T090957Z-48d4d03a84")
    second = make_report("pydicom", "20261213T094532Z-21db34c46e")
    assert _report_filename(first, "md") == (
        "marshmallow-issue-1357-20261213T090957Z-48d4d03a84-report.md"
    )
    assert _report_filename(second, "json") == (
        "pydicom-issue-1357-20261213T094532Z-21db34c46e-report.json"
    )


def test_api_rejects_non_github_repository(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    manager = JobManager(store=store, service_factory=lambda _request: None)  # type: ignore[arg-type]
    app = create_app(
        settings=Settings("x", "https://example.invalid", "model", ()),
        job_manager=manager,
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/investigations",
            json={
                "repository_url": "https://example.com/owner/repo.git",
                "commit": "a" * 40,
                "issue": {"kind": "text", "title": "Issue", "body": ""},
            },
        )
    assert response.status_code == 422


def test_issue_url_mode_enters_same_investigation_service_pipeline(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    class OfflineIssueClient:
        def fetch(self, issue_url: str) -> tuple[IssueDetails, str]:
            assert issue_url == "https://github.com/example/project/issues/17"
            return (
                IssueDetails(title="URL Issue title", body="Fetched by offline test provider."),
                "https://github.com/example/project.git",
            )

    results = tmp_path / "results"
    store = ArtifactStore(results, tmp_path)
    manager = JobManager(
        store=store,
        service_factory=_service_factory(manifest_workspace, results),
        issue_client=OfflineIssueClient(),  # type: ignore[arg-type]
    )
    settings = Settings("test-only", "https://example.invalid/v1", "fake", ())
    app = create_app(
        settings=settings,
        job_manager=manager,
        paths=RuntimePaths(results_root=results, snapshots_root=tmp_path),
    )
    payload = _payload(manifest_workspace)
    payload["issue"] = {
        "kind": "url",
        "url": "https://github.com/example/project/issues/17",
    }
    with TestClient(app) as client:
        created = client.post("/api/v1/investigations", json=payload)
        assert created.status_code == 202
        run_id = created.json()["run_id"]
        for _ in range(100):
            status_response = client.get(f"/api/v1/investigations/{run_id}")
            if status_response.json()["state"] in {"succeeded", "failed"}:
                break
            time.sleep(0.01)
        assert status_response.json()["state"] == "succeeded"
        report = client.get(f"/api/v1/investigations/{run_id}/report").json()
        assert report["issue"]["title"] == "URL Issue title"
        assert len(report["verified_evidence"]) == 1
        events = client.get(f"/api/v1/investigations/{run_id}/events").text
        assert "fetching_issue" in events
        assert "agent_step" in events


def test_issue_url_rate_limit_is_visible_in_job_and_sse_without_a_report(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    from repoevidence.infrastructure.github_issue_client import GitHubRateLimitError

    class RateLimitedIssueClient:
        def fetch(self, _issue_url: str) -> Any:
            raise GitHubRateLimitError(
                "GitHub API rate limit exceeded (HTTP 403; resource=core; "
                "limit=60; remaining=0; reset=2026-12-12 08:31:38 UTC)."
            )

    results = tmp_path / "results"
    store = ArtifactStore(results, tmp_path)
    manager = JobManager(
        store=store,
        service_factory=lambda _request: (_ for _ in ()).throw(
            AssertionError("The Agent must not start when GitHub rejects Issue retrieval")
        ),  # type: ignore[arg-type]
        issue_client=RateLimitedIssueClient(),  # type: ignore[arg-type]
    )
    app = create_app(
        settings=Settings("test-only", "https://example.invalid/v1", "fake", ()),
        job_manager=manager,
        paths=RuntimePaths(results_root=results, snapshots_root=tmp_path),
    )
    payload = _payload(manifest_workspace)
    payload["issue"] = {
        "kind": "url",
        "url": "https://github.com/example/project/issues/17",
    }
    with TestClient(app) as client:
        created = client.post("/api/v1/investigations", json=payload)
        assert created.status_code == 202
        run_id = created.json()["run_id"]
        for _ in range(100):
            run = client.get(f"/api/v1/investigations/{run_id}").json()
            if run["state"] == "failed":
                break
            time.sleep(0.01)
        assert run["end_reason"] == "github_rate_limit"
        assert run["report_available"] is False
        assert "HTTP 403" in run["error"]
        stream = client.get(f"/api/v1/investigations/{run_id}/events")
        assert stream.status_code == 200
        assert "event: trace" in stream.text
        assert "event: end" in stream.text
        assert '"sequence":1' in stream.text
        assert '"sequence":2' in stream.text
        assert client.get(f"/api/v1/investigations/{run_id}/report").status_code == 404


def test_validation_error_does_not_echo_pasted_issue(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    manager = JobManager(store=store, service_factory=lambda _request: None)  # type: ignore[arg-type]
    app = create_app(
        settings=Settings("x", "https://example.invalid", "model", ()),
        job_manager=manager,
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/investigations",
            json={
                "repository_url": "https://github.com/example/project.git",
                "commit": "a" * 40,
                "issue": {"kind": "text", "title": "Issue", "body": {"secret": "SENTINEL"}},
            },
        )
    assert response.status_code == 422
    assert "SENTINEL" not in response.text


def test_issue_url_credentials_are_rejected_before_persistence() -> None:
    from pydantic import ValidationError

    try:
        CreateInvestigationRequest.model_validate(
            {
                "repository_url": "https://github.com/example/project.git",
                "commit": "a" * 40,
                "issue": {
                    "kind": "url",
                    "url": "https://secret@github.com/example/project/issues/12",
                },
            }
        )
        raise AssertionError("credentialed URL should fail validation")
    except ValidationError:
        pass

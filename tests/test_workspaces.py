from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from repoevidence.api.app import create_app
from repoevidence.api.artifacts import ArtifactStore
from repoevidence.api.job_manager import JobManager
from repoevidence.api.schemas import (
    InvestigationRun,
    RunPhase,
    RunState,
    WorkspaceInvestigationRequest,
)
from repoevidence.bootstrap import RuntimePaths
from repoevidence.config import Settings
from repoevidence.domain.investigation import (
    InvestigationReport,
    InvestigationStatus,
    IssueDetails,
)
from repoevidence.domain.models import (
    FileKind,
    RepositoryFile,
    RepositorySnapshot,
    SnapshotManifest,
)
from repoevidence.infrastructure.workspace_database import WorkspaceDatabase
from repoevidence.services.workspace_service import ActiveInvestigationsError, WorkspaceService


class ImmediateService:
    def investigate(self, request: Any, *, context: Any) -> Any:
        del request, context
        return SimpleNamespace(status=InvestigationStatus.INSUFFICIENT_EVIDENCE, error=None)


class BlockingService:
    def __init__(self, started: threading.Event) -> None:
        self.started = started

    def investigate(self, request: Any, *, context: Any) -> Any:
        del request
        self.started.set()
        while not context.should_stop():
            time.sleep(0.005)
        return SimpleNamespace(status=InvestigationStatus.CANCELLED, error="Cancelled.")


class ReportWritingService:
    def __init__(
        self, store: ArtifactStore, *, fail: bool = False, started: threading.Event | None = None
    ) -> None:
        self.store = store
        self.fail = fail
        self.started = started

    def investigate(self, request: Any, *, context: Any) -> Any:
        if self.fail:
            raise RuntimeError("offline rerun failure")
        if self.started:
            self.started.set()
            while not context.should_stop():
                time.sleep(0.005)
            return SimpleNamespace(status=InvestigationStatus.CANCELLED, error="Cancelled.")
        report = InvestigationReport(
            run_id=context.run_id,
            created_at=datetime.now(UTC),
            issue=request.issue,
            repository_url=request.repository_url,
            requested_revision=request.requested_revision,
            status=InvestigationStatus.INSUFFICIENT_EVIDENCE,
            summary=f"Offline report for {request.requested_revision}",
        )
        directory = self.store.run_dir(context.run_id)
        (directory / "report.json").write_text(report.model_dump_json(), encoding="utf-8")
        (directory / "report.md").write_text(report.summary, encoding="utf-8")
        return report


def _payload(commit: str = "a" * 40, title: str = "First issue") -> dict[str, Any]:
    return {
        "commit": commit,
        "issue": {"kind": "text", "title": title, "body": "Issue body"},
        "max_steps": 4,
        "format_retries": 1,
        "max_model_requests": 8,
        "rerank": False,
    }


def _app(tmp_path: Path, service_factory: Any) -> tuple[Any, JobManager]:
    results = tmp_path / "results"
    store = ArtifactStore(results, tmp_path / "snapshots")
    jobs = JobManager(store=store, service_factory=service_factory)
    app = create_app(
        settings=Settings("test-only", "https://example.invalid/v1", "fake", ()),
        job_manager=jobs,
        paths=RuntimePaths(
            results_root=results,
            snapshots_root=tmp_path / "snapshots",
            index_cache_root=tmp_path / "indexes",
            model_cache_root=tmp_path / "models",
            database_path=tmp_path / "db" / "repoevidence.db",
        ),
    )
    return app, jobs


def _wait_terminal(client: TestClient, run_id: str) -> dict[str, Any]:
    for _ in range(200):
        result = client.get(f"/api/v1/investigations/{run_id}")
        if result.status_code == 404:
            return {}
        body = result.json()
        if body["state"] in {"succeeded", "failed", "cancelled", "interrupted"}:
            return body
        time.sleep(0.01)
    raise AssertionError("investigation did not become terminal")


def _write_run_source(
    store: ArtifactStore, run_id: str, commit: str, source_text: str
) -> None:
    snapshot_path = store.snapshots_root / f"snapshot-{run_id}"
    source_path = snapshot_path / "src" / "value.py"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    encoded = source_text.encode("utf-8")
    source_path.write_bytes(encoded)
    snapshot = RepositorySnapshot(
        snapshot_id=f"snapshot-{run_id}",
        repository_url="https://github.com/example/project.git",
        requested_revision=commit,
        resolved_commit_sha=commit,
        local_path=snapshot_path,
        created_at=datetime.now(UTC),
    )
    manifest = SnapshotManifest(
        snapshot_id=snapshot.snapshot_id,
        resolved_commit_sha=commit,
        tracked_file_count=1,
        files=[
            RepositoryFile(
                relative_path="src/value.py",
                kind=FileKind.SOURCE,
                language="python",
                size_bytes=len(encoded),
            )
        ],
    )
    run_dir = store.run_dir(run_id)
    (run_dir / "snapshot.json").write_text(snapshot.model_dump_json(), encoding="utf-8")
    (run_dir / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")


def test_sqlite_initialization_and_legacy_migration_are_idempotent(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    now = datetime.now(UTC)
    for run_id, state, commit in (
        ("20261211T000000Z-aaaaaaaaaa", RunState.SUCCEEDED, "a" * 40),
        ("20261211T000001Z-bbbbbbbbbb", RunState.FAILED, "b" * 40),
    ):
        store.write_job(
            InvestigationRun(
                run_id=run_id,
                state=state,
                phase=RunPhase.FINISHED,
                created_at=now,
                updated_at=now,
                repository_url="https://github.com/Example/Project.git",
                commit=commit,
                issue_kind="text",
                issue_reference="Legacy issue " + run_id[-10:],
                report_available=False,
            )
        )
    database = WorkspaceDatabase(tmp_path / "db" / "test.sqlite")
    database.initialize()
    database.initialize()
    with database.connection() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 10_000

    service = WorkspaceService(database, store)
    before = service.migrate_legacy_history()
    assert before == {"workspaces": 1, "investigations": 2, "warnings": 0}
    workspace = database.list_workspaces()[0]
    runs = database.list_investigations(workspace["id"])
    assert {run["run_id"] for run in runs} == {
        "20261211T000000Z-aaaaaaaaaa",
        "20261211T000001Z-bbbbbbbbbb",
    }
    assert {run["parameters_source"] for run in runs} == {"legacy_defaults"}

    database.rename_workspace(workspace["id"], "Renamed repository")
    database.rename_investigation(runs[0]["run_id"], "Renamed historical issue")
    database.soft_delete_investigation(runs[1]["run_id"])
    after = service.migrate_legacy_history()
    assert after == {"workspaces": 1, "investigations": 1, "warnings": 0}
    assert database.get_workspace(workspace["id"])["name"] == "Renamed repository"
    visible = database.list_investigations(workspace["id"])
    assert len(visible) == 1
    assert visible[0]["name"] == "Renamed historical issue"
    database.soft_delete_workspace(workspace["id"])
    assert service.migrate_legacy_history()["workspaces"] == 0
    assert database.list_workspaces() == []
    assert database.get_workspace(workspace["id"], include_deleted=True)["deleted_at"]


def test_existing_v1_sqlite_rows_migrate_in_place_without_changing_ids_or_names(
    tmp_path: Path,
) -> None:
    path = tmp_path / "db" / "v1.sqlite"
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
        INSERT INTO schema_migrations VALUES(1,'2026-12-12T00:00:00+00:00');
        CREATE TABLE workspaces(
          id TEXT PRIMARY KEY,name TEXT NOT NULL,repo_url TEXT NOT NULL,repo_key TEXT NOT NULL,
          origin TEXT NOT NULL DEFAULT 'user',created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,deleted_at TEXT
        );
        CREATE TABLE workspace_investigations(
          run_id TEXT PRIMARY KEY,workspace_id TEXT NOT NULL REFERENCES workspaces(id),
          name TEXT NOT NULL,request_json TEXT NOT NULL,
          parameters_source TEXT NOT NULL DEFAULT 'exact',
          created_at TEXT NOT NULL,updated_at TEXT NOT NULL,deleted_at TEXT
        );
        CREATE INDEX idx_workspaces_active ON workspaces(deleted_at,updated_at DESC);
        CREATE INDEX idx_workspaces_legacy_repo ON workspaces(origin,repo_key,created_at);
        CREATE INDEX idx_workspace_runs_active ON workspace_investigations(
          workspace_id,deleted_at,created_at DESC
        );
        CREATE INDEX idx_workspace_runs_deleted ON workspace_investigations(deleted_at,run_id);
        """
    )
    conn.execute(
        "INSERT INTO workspaces VALUES(?,?,?,?,?,?,?,NULL)",
        (
            "workspace-v1",
            "repo name",
            "https://github.com/example/repo.git",
            "example/repo",
            "legacy",
            "2026-12-12T00:00:00+00:00",
            "2026-12-12T00:00:00+00:00",
        ),
    )
    original_run = "20261212T000000Z-aaaaaaaaaa"
    original_request = json.dumps(_payload())
    conn.execute(
        "INSERT INTO workspace_investigations VALUES(?,?,?,?,?,?,?,NULL)",
        (
            original_run,
            "workspace-v1",
            "Original user title",
            original_request,
            "exact",
            "2026-12-12T00:00:00+00:00",
            "2026-12-12T00:00:00+00:00",
        ),
    )
    conn.commit()
    conn.close()

    database = WorkspaceDatabase(path)
    database.initialize()
    database.initialize()
    record = database.get_investigation(original_run)
    assert record is not None
    assert record["investigation_id"] == original_run
    assert record["name"] == "Original user title"
    assert record["latest_attempt_run_id"] == original_run
    assert record["name_is_custom"] == 0
    assert database.get_run(original_run)["request_json"] == original_request
    assert len(database.runs_for_investigation(original_run)) == 1
    with database.connection() as migrated:
        assert (
            migrated.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()[
                -1
            ][0]
            == 2
        )


def test_migration_records_bad_artifact_metadata_without_deleting_files(tmp_path: Path) -> None:
    results = tmp_path / "results"
    bad = results / "broken-run"
    bad.mkdir(parents=True)
    (bad / "job.json").write_text("{broken", encoding="utf-8")
    orphan = results / "trace-only"
    orphan.mkdir()
    (orphan / "trace.jsonl").write_text("{ }\n", encoding="utf-8")
    database = WorkspaceDatabase(tmp_path / "db" / "test.sqlite")
    store = ArtifactStore(results, tmp_path / "snapshots")

    stats = WorkspaceService(database, store).migrate_legacy_history()

    assert stats["warnings"] == 2
    assert (bad / "job.json").exists()
    assert (orphan / "trace.jsonl").exists()


def test_workspace_api_supports_multiple_runs_rename_isolation_and_soft_delete(
    tmp_path: Path,
) -> None:
    app, jobs = _app(tmp_path, lambda _submission: ImmediateService())
    with TestClient(app) as client:
        first = client.post(
            "/api/v1/workspaces",
            json={"repository_url": "https://github.com/example/project.git"},
        )
        assert first.status_code == 201
        workspace = first.json()
        assert workspace["name"] == "project"
        second = client.post(
            "/api/v1/workspaces",
            json={
                "name": "duplicate repo workspace",
                "repository_url": "https://github.com/example/project/",
            },
        )
        assert second.status_code == 201
        assert second.json()["id"] != workspace["id"]

        mismatch = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations",
            json={
                **_payload(),
                "issue": {"kind": "url", "url": "https://github.com/other/repo/issues/4"},
            },
        )
        assert mismatch.status_code == 422

        run_ids = []
        for commit, title in (("a" * 40, "Issue A"), ("b" * 40, "Issue B")):
            created = client.post(
                f"/api/v1/workspaces/{workspace['id']}/investigations",
                json=_payload(commit, title),
            )
            assert created.status_code == 202
            run_id = created.json()["run_id"]
            run_ids.append(run_id)
            assert _wait_terminal(client, run_id)["state"] == "succeeded"
        listed = client.get(f"/api/v1/workspaces/{workspace['id']}/investigations").json()["items"]
        assert {item["run_id"] for item in listed} == set(run_ids)
        parameters = client.get(f"/api/v1/investigations/{run_ids[0]}/parameters").json()
        assert parameters["parameters"]["commit"] == "a" * 40
        assert parameters["parameters"]["issue"]["title"] == "Issue A"
        report = InvestigationReport(
            run_id=run_ids[0],
            created_at=datetime.now(UTC),
            issue=IssueDetails(title="Issue A"),
            repository_url="https://github.com/example/project.git",
            requested_revision="a" * 40,
            status=InvestigationStatus.INSUFFICIENT_EVIDENCE,
            summary="No verified citation in offline test.",
        )
        report_dir = jobs.store.run_dir(run_ids[0])
        (report_dir / "report.json").write_text(report.model_dump_json(), encoding="utf-8")
        (report_dir / "report.md").write_text("# Offline report\n", encoding="utf-8")
        assert client.get(f"/api/v1/investigations/{run_ids[0]}/report").status_code == 200
        assert client.get(f"/api/v1/investigations/{run_ids[0]}/report.md").status_code == 200

        renamed_workspace = client.patch(
            f"/api/v1/workspaces/{workspace['id']}", json={"name": "Core project"}
        )
        renamed_run = client.patch(
            f"/api/v1/investigations/{run_ids[0]}", json={"name": "Issue A renamed"}
        )
        assert renamed_workspace.json()["name"] == "Core project"
        assert renamed_run.json()["name"] == "Issue A renamed"
        assert client.get(f"/api/v1/investigations/{run_ids[0]}").status_code == 200

        assert client.delete(f"/api/v1/investigations/{run_ids[0]}").status_code == 200
        for path in (
            f"/api/v1/investigations/{run_ids[0]}",
            f"/api/v1/investigations/{run_ids[0]}/report",
            f"/api/v1/investigations/{run_ids[0]}/report.md",
            f"/api/v1/investigations/{run_ids[0]}/events",
            f"/api/v1/investigations/{run_ids[0]}/parameters",
        ):
            assert client.get(path).status_code == 404
        visible_ids = {
            item["run_id"] for item in client.get("/api/v1/investigations").json()["items"]
        }
        assert run_ids[0] not in visible_ids
        assert run_ids[1] in visible_ids
        assert (
            client.get(f"/api/v1/workspaces/{workspace['id']}/investigations").json()["items"][0][
                "run_id"
            ]
            == run_ids[1]
        )
        assert (
            client.get(f"/api/v1/workspaces/{second.json()['id']}/investigations").json()["items"]
            == []
        )
        assert client.delete(f"/api/v1/workspaces/{workspace['id']}").status_code == 200
        assert client.get(f"/api/v1/workspaces/{workspace['id']}").status_code == 404
        assert client.get(f"/api/v1/workspaces/{second.json()['id']}").status_code == 200
    jobs.close()


def test_running_run_cannot_be_deleted_and_workspace_rejects_delete_until_cancelled(
    tmp_path: Path,
) -> None:
    started = threading.Event()
    app, jobs = _app(tmp_path, lambda _submission: BlockingService(started))
    with TestClient(app) as client:
        workspace = client.post(
            "/api/v1/workspaces", json={"repository_url": "https://github.com/example/project"}
        ).json()
        created = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations",
            json=_payload(),
        )
        run_id = created.json()["run_id"]
        investigation_id = created.json()["investigation_id"]
        assert started.wait(1)
        duplicate = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations/{investigation_id}/reruns",
            json=_payload("b" * 40, "Duplicate"),
        )
        assert duplicate.status_code == 409
        assert client.delete(f"/api/v1/investigations/{run_id}").status_code == 409
        assert client.delete(f"/api/v1/workspaces/{workspace['id']}").status_code == 409
        assert client.post(f"/api/v1/investigations/{run_id}/cancel").status_code == 200
        assert _wait_terminal(client, run_id)["state"] == "cancelled"
        assert client.delete(f"/api/v1/investigations/{run_id}").status_code == 200
        assert client.delete(f"/api/v1/workspaces/{workspace['id']}").status_code == 200
    jobs.close()


def test_failed_job_submission_rolls_back_workspace_run_reservation(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    database = WorkspaceDatabase(tmp_path / "db" / "test.sqlite")
    database.initialize()
    workspace = database.create_workspace(
        "project", "https://github.com/example/project.git", "example/project"
    )
    jobs = JobManager(store=store, service_factory=lambda _submission: ImmediateService())
    jobs.close()
    payload = json.loads(json.dumps(_payload()))
    from repoevidence.api.schemas import WorkspaceInvestigationRequest

    request = WorkspaceInvestigationRequest.model_validate(payload)
    service = WorkspaceService(database, store)
    with pytest.raises(RuntimeError):
        service.create_investigation(workspace["id"], request, jobs)
    assert database.list_investigations(workspace["id"]) == []
    assert list(store.results_root.glob("*/job.json")) == []
    jobs.close()


def test_rerun_updates_record_report_pointer_without_adding_a_history_row(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    jobs = JobManager(
        store=store,
        service_factory=lambda _submission: ReportWritingService(store),
    )
    app = create_app(
        settings=Settings("test-only", "https://example.invalid/v1", "fake", ()),
        job_manager=jobs,
        paths=RuntimePaths(
            results_root=tmp_path / "results",
            snapshots_root=tmp_path / "snapshots",
            index_cache_root=tmp_path / "indexes",
            model_cache_root=tmp_path / "models",
            database_path=tmp_path / "db" / "repoevidence.db",
        ),
    )
    with TestClient(app) as client:
        workspace = client.post(
            "/api/v1/workspaces", json={"repository_url": "https://github.com/example/project"}
        ).json()
        created = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations", json=_payload()
        )
        assert created.status_code == 202
        record_id = created.json()["investigation_id"]
        first_run = created.json()["run_id"]
        assert _wait_terminal(client, first_run)["state"] == "succeeded"
        for _ in range(100):
            record = client.get(
                f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}"
            ).json()
            if record["current_report_run_id"] == first_run:
                break
            time.sleep(0.01)
        assert record["investigation_id"] == record_id
        assert record["current_report_run_id"] == first_run

        client.patch(f"/api/v1/investigations/{record_id}", json={"name": "Pinned title"})
        rerun_payload = _payload("b" * 40, "Changed issue title")
        rerun = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}/reruns",
            json=rerun_payload,
        )
        assert rerun.status_code == 202
        second_run = rerun.json()["run_id"]
        assert second_run != first_run
        assert _wait_terminal(client, second_run)["state"] == "succeeded"
        for _ in range(100):
            record = client.get(
                f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}"
            ).json()
            if record["current_report_run_id"] == second_run:
                break
            time.sleep(0.01)

        items = client.get(f"/api/v1/workspaces/{workspace['id']}/investigations").json()["items"]
        assert len(items) == 1
        assert items[0]["investigation_id"] == record_id
        assert items[0]["latest_attempt_run_id"] == second_run
        assert items[0]["current_report_run_id"] == second_run
        assert items[0]["name"] == "Pinned title"
        assert app.state.workspace_database.complete_attempt(
            first_run, report_generated=True, report_title="Stale report title"
        ) is False
        assert (
            app.state.workspace_database.get_investigation(record_id)[
                "current_report_run_id"
            ]
            == second_run
        )
        assert app.state.workspace_database.get_investigation(record_id)["name"] == "Pinned title"
        params = client.get(
            f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}/parameters"
        ).json()
        assert params["parameters"]["commit"] == "b" * 40
        assert params["parameters"]["issue"]["title"] == "Changed issue title"
        assert (
            client.get(f"/api/v1/investigations/{first_run}/report").json()["requested_revision"]
            == "a" * 40
        )
        assert (
            client.get(f"/api/v1/investigations/{second_run}/report").json()["requested_revision"]
            == "b" * 40
        )
        _write_run_source(store, first_run, "a" * 40, "value = 'first-run'\n")
        _write_run_source(store, second_run, "b" * 40, "value = 'second-run'\n")
        first_source = client.get(
            f"/api/v1/investigations/{first_run}/source",
            params={"path": "src/value.py", "start_line": 1, "end_line": 1},
        )
        second_source = client.get(
            f"/api/v1/investigations/{second_run}/source",
            params={"path": "src/value.py", "start_line": 1, "end_line": 1},
        )
        assert first_source.status_code == second_source.status_code == 200
        assert first_source.json()["source"] == "value = 'first-run'"
        assert second_source.json()["source"] == "value = 'second-run'"
        assert first_source.json()["snapshot_id"] != second_source.json()["snapshot_id"]
        assert len(app.state.workspace_database.runs_for_investigation(record_id)) == 2
    jobs.close()


def test_failed_and_cancelled_reruns_preserve_last_successful_report_and_deletion_hides_all_runs(
    tmp_path: Path,
) -> None:
    store = ArtifactStore(tmp_path / "results", tmp_path / "snapshots")
    cancel_started = threading.Event()

    def factory(submission: Any) -> Any:
        if submission.commit == "b" * 40:
            return ReportWritingService(store, fail=True)
        if submission.commit == "c" * 40:
            return ReportWritingService(store, started=cancel_started)
        return ReportWritingService(store)

    jobs = JobManager(store=store, service_factory=factory)
    app = create_app(
        settings=Settings("test-only", "https://example.invalid/v1", "fake", ()),
        job_manager=jobs,
        paths=RuntimePaths(
            results_root=tmp_path / "results",
            snapshots_root=tmp_path / "snapshots",
            index_cache_root=tmp_path / "indexes",
            model_cache_root=tmp_path / "models",
            database_path=tmp_path / "db" / "repoevidence.db",
        ),
    )
    with TestClient(app) as client:
        workspace = client.post(
            "/api/v1/workspaces", json={"repository_url": "https://github.com/example/project"}
        ).json()
        first = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations", json=_payload()
        ).json()
        record_id = first["investigation_id"]
        assert _wait_terminal(client, first["run_id"])["state"] == "succeeded"
        for _ in range(100):
            row = client.get(
                f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}"
            ).json()
            if row["current_report_run_id"] == first["run_id"]:
                break
            time.sleep(0.01)
        assert row["current_report_run_id"] == first["run_id"]

        failed = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}/reruns",
            json=_payload("b" * 40, "Failed attempt"),
        ).json()
        assert _wait_terminal(client, failed["run_id"])["state"] == "failed"
        row = client.get(f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}").json()
        assert row["latest_attempt_run_id"] == failed["run_id"]
        assert row["current_report_run_id"] == first["run_id"]
        assert row["report_available"] is True
        assert client.get(f"/api/v1/investigations/{first['run_id']}/report").status_code == 200
        assert client.get(f"/api/v1/investigations/{failed['run_id']}/report").status_code == 404

        cancelled = client.post(
            f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}/reruns",
            json=_payload("c" * 40, "Cancelled attempt"),
        ).json()
        assert cancel_started.wait(1)
        assert (
            client.post(f"/api/v1/investigations/{cancelled['run_id']}/cancel").status_code == 200
        )
        assert _wait_terminal(client, cancelled["run_id"])["state"] == "cancelled"
        row = client.get(f"/api/v1/workspaces/{workspace['id']}/investigations/{record_id}").json()
        assert row["current_report_run_id"] == first["run_id"]

        assert client.delete(f"/api/v1/investigations/{record_id}").status_code == 200
        for run_id in (first["run_id"], failed["run_id"], cancelled["run_id"]):
            assert client.get(f"/api/v1/investigations/{run_id}").status_code == 404
            assert client.get(f"/api/v1/investigations/{run_id}/report").status_code == 404
    jobs.close()


def test_workspace_delete_racing_run_creation_cannot_leave_an_orphan(
    tmp_path: Path,
) -> None:
    started = threading.Event()
    app, jobs = _app(tmp_path, lambda _submission: BlockingService(started))
    with TestClient(app) as client:
        workspace = client.post(
            "/api/v1/workspaces", json={"repository_url": "https://github.com/example/project"}
        ).json()
        service: WorkspaceService = app.state.workspaces
        actual_submit = jobs.submit
        submit_entered = threading.Event()
        allow_submit = threading.Event()

        def delayed_submit(submission: Any, *, run_id: str | None = None) -> Any:
            submit_entered.set()
            assert allow_submit.wait(2)
            return actual_submit(submission, run_id=run_id)

        jobs.submit = delayed_submit  # type: ignore[method-assign]
        request = WorkspaceInvestigationRequest.model_validate(_payload())
        create_result: list[Any] = []
        create_errors: list[Exception] = []

        def create_run() -> None:
            try:
                create_result.append(service.create_investigation(workspace["id"], request, jobs))
            except Exception as error:  # captured from the worker thread for assertion below
                create_errors.append(error)

        creator = threading.Thread(target=create_run)
        creator.start()
        assert submit_entered.wait(1)

        delete_entered = threading.Event()
        delete_result: list[bool] = []
        delete_errors: list[Exception] = []

        def delete_workspace() -> None:
            delete_entered.set()
            try:
                delete_result.append(service.delete_workspace(workspace["id"], jobs))
            except Exception as error:
                delete_errors.append(error)

        deleter = threading.Thread(target=delete_workspace)
        deleter.start()
        assert delete_entered.wait(1)
        allow_submit.set()
        creator.join(2)
        deleter.join(2)

        assert not creator.is_alive()
        assert not deleter.is_alive()
        assert create_errors == []
        assert len(create_result) == 1
        assert delete_result == []
        assert len(delete_errors) == 1
        assert isinstance(delete_errors[0], ActiveInvestigationsError)
        run, record = create_result[0]
        database_workspace = app.state.workspace_database.get_workspace(workspace["id"])
        assert database_workspace is not None
        assert database_workspace["deleted_at"] is None
        assert (
            app.state.workspace_database.get_investigation(record["investigation_id"]) is not None
        )
        assert (
            app.state.workspace_database.get_investigation_by_run(run.run_id)["investigation_id"]
            == record["investigation_id"]
        )

        cancelled = client.post(f"/api/v1/investigations/{run.run_id}/cancel")
        assert cancelled.status_code == 200
        assert _wait_terminal(client, run.run_id)["state"] == "cancelled"
        assert client.delete(f"/api/v1/workspaces/{workspace['id']}").status_code == 200
    jobs.close()

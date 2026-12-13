"""Workspace and investigation-record rules over SQLite and isolated Agent Runs."""

from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from repoevidence.api.artifacts import ArtifactStore
from repoevidence.api.job_manager import _TERMINAL_STATES, JobManager, new_run_id
from repoevidence.api.schemas import CreateInvestigationRequest, WorkspaceInvestigationRequest
from repoevidence.domain.investigation import InvestigationStatus
from repoevidence.infrastructure.workspace_database import WorkspaceDatabase

logger = logging.getLogger(__name__)


class WorkspaceNotFound(LookupError):
    pass


class InvestigationNotFound(LookupError):
    pass


class ActiveInvestigationsError(RuntimeError):
    def __init__(self, count: int) -> None:
        self.count = count
        super().__init__(f"Workspace has {count} active investigation(s)")


class WorkspaceService:
    def __init__(self, database: WorkspaceDatabase, artifacts: ArtifactStore) -> None:
        self.database = database
        self.artifacts = artifacts
        self._lock = threading.RLock()

    def _migration_warning(self, artifact_id: str, message: str) -> None:
        self.database.add_migration_warning(artifact_id, message)
        logger.warning("legacy history migration warning for %s: %s", artifact_id, message)

    @staticmethod
    def normalize_repository(value: str) -> tuple[str, str, str]:
        parsed = urlparse(value)
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.username
            or parsed.password
            or parsed.port
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Repository URL must be a public GitHub HTTPS URL")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) != 2 or not all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts):
            raise ValueError("Repository URL must identify one GitHub owner/repository")
        owner = parts[0].lower()
        repo = parts[1].removesuffix(".git").lower()
        key = f"{owner}/{repo}"
        return f"https://github.com/{owner}/{repo}.git", key, repo

    @staticmethod
    def _issue_repo_key(issue: Any) -> str | None:
        if getattr(issue, "kind", None) != "url":
            return None
        parsed = urlparse(str(issue.url))
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) == 4 and parts[2] == "issues":
            return f"{parts[0].lower()}/{parts[1].removesuffix('.git').lower()}"
        return None

    @staticmethod
    def _issue_default_name(issue: Any) -> str:
        if issue.kind == "text" and issue.title.strip():
            return issue.title.strip()[:160]
        if issue.kind == "url":
            issue_number = urlparse(str(issue.url)).path.rstrip("/").split("/")[-1]
            if issue_number.isdigit():
                return f"Issue #{issue_number} 调查"
        return "代码调查"

    def _legacy_parameters(
        self, run_id: str, repo_url: str, commit: str, issue_kind: str, issue_reference: str
    ) -> tuple[dict[str, Any], str]:
        issue: dict[str, Any]
        source = "legacy_defaults"
        try:
            report = self.artifacts.read_report(run_id)
            if report.issue.url:
                issue = {"kind": "url", "url": str(report.issue.url)}
            else:
                issue = {"kind": "text", "title": report.issue.title, "body": report.issue.body}
            source = "legacy_report_issue_and_defaults"
        except (FileNotFoundError, OSError, ValueError):
            if issue_kind == "url" and "/issues/" in issue_reference:
                issue = {"kind": "url", "url": issue_reference}
            else:
                issue = {"kind": "text", "title": issue_reference[:500] or "历史调查", "body": ""}
        return (
            {
                "commit": commit,
                "issue": issue,
                "max_steps": 12,
                "format_retries": 1,
                "max_model_requests": 16,
                "rerank": False,
            },
            source,
        )

    def _legacy_report_title(self, run_id: str) -> str | None:
        try:
            report = self.artifacts.read_report(run_id)
            return report.issue.title or None
        except (FileNotFoundError, OSError, ValueError):
            return None

    def migrate_legacy_history(self) -> dict[str, int]:
        """Attach existing on-disk Runs to stable records without touching their artifacts."""
        with self._lock:
            self.database.initialize()
            results_root = self.artifacts.results_root
            if not results_root.exists():
                return self.database.migration_stats()
            on_disk: set[str] = set()
            for directory in results_root.iterdir():
                if not directory.is_dir():
                    continue
                job_path = directory / "job.json"
                if not job_path.is_file():
                    if any((directory / item).exists() for item in ("report.json", "trace.jsonl")):
                        self._migration_warning(
                            directory.name,
                            "Run artifacts exist but job.json is missing; files were preserved.",
                        )
                    continue
                on_disk.add(directory.name)
                try:
                    job = self.artifacts.read_job(directory.name)
                except (OSError, ValueError):
                    self._migration_warning(
                        directory.name,
                        "job.json could not be parsed; run artifacts were preserved.",
                    )
                    continue

                existing_record = self.database.get_investigation_by_run(
                    job.run_id, include_deleted=True
                )
                if existing_record:
                    if existing_record["deleted_at"] or existing_record["workspace_deleted_at"]:
                        continue
                    run_metadata = self.database.get_run(job.run_id)
                    if run_metadata:
                        request = json.loads(run_metadata["request_json"])
                        source = run_metadata["parameters_source"]
                    else:
                        request, source = self._legacy_parameters(
                            job.run_id,
                            job.repository_url,
                            job.commit,
                            job.issue_kind,
                            job.issue_reference,
                        )
                    has_report = (self.artifacts.run_dir(job.run_id) / "report.json").is_file()
                    self.database.register_legacy_attempt(
                        existing_record["investigation_id"],
                        job.run_id,
                        request,
                        parameters_source=source,
                        created_at=job.created_at.isoformat(),
                        report_available=has_report,
                        report_title=self._legacy_report_title(job.run_id),
                    )
                    continue

                try:
                    repo_url, repo_key, repo_name = self.normalize_repository(job.repository_url)
                except ValueError:
                    self._migration_warning(
                        job.run_id,
                        "Repository URL is not a supported public GitHub URL; "
                        "run remains in legacy storage.",
                    )
                    continue
                legacy_workspace = self.database.find_legacy_workspace(repo_key)
                if legacy_workspace and legacy_workspace.get("deleted_at"):
                    self._migration_warning(
                        job.run_id,
                        "The legacy workspace was previously deleted; "
                        "migration did not recreate it.",
                    )
                    continue
                if not legacy_workspace:
                    legacy_workspace = self.database.create_workspace(
                        repo_name, repo_url, repo_key, origin="legacy"
                    )
                request, source = self._legacy_parameters(
                    job.run_id, job.repository_url, job.commit, job.issue_kind, job.issue_reference
                )
                if request["issue"].get("kind") == "text":
                    display_name = request["issue"].get("title", "").strip()
                else:
                    issue_number = (
                        urlparse(request["issue"].get("url", "")).path.rstrip("/").split("/")[-1]
                    )
                    display_name = (
                        f"Issue #{issue_number} 调查" if issue_number.isdigit() else "代码调查"
                    )
                display_name = display_name[:160].strip() or "代码调查"
                try:
                    self.database.create_investigation_record(
                        legacy_workspace["id"],
                        job.run_id,
                        display_name,
                        request,
                        name_is_custom=False,
                        created_at=job.created_at.isoformat(),
                    )
                    self.database.register_legacy_attempt(
                        job.run_id,
                        job.run_id,
                        request,
                        parameters_source=source,
                        created_at=job.created_at.isoformat(),
                        report_available=(
                            self.artifacts.run_dir(job.run_id) / "report.json"
                        ).is_file(),
                        report_title=self._legacy_report_title(job.run_id),
                    )
                except (LookupError, ValueError) as error:
                    self._migration_warning(
                        job.run_id, f"Run metadata was not migrated: {type(error).__name__}."
                    )

            for run_id in self.database.active_run_ids():
                if run_id not in on_disk:
                    self.database.recover_missing_attempt(run_id)
                    self._migration_warning(
                        run_id,
                        "Reserved Run had no matching job.json; the reservation was removed "
                        "without deleting other record attempts.",
                    )
            return self.database.migration_stats()

    def _submission(
        self, workspace: dict[str, Any], payload: WorkspaceInvestigationRequest
    ) -> tuple[CreateInvestigationRequest, dict[str, Any]]:
        repo_url, repo_key, _ = self.normalize_repository(workspace["repo_url"])
        issue_key = self._issue_repo_key(payload.issue)
        if issue_key and issue_key != repo_key:
            raise ValueError("Issue URL must belong to the selected workspace repository")
        request_data = payload.model_dump(exclude={"name"}, mode="json")
        submission = CreateInvestigationRequest.model_validate(
            {**request_data, "repository_url": repo_url}
        )
        return submission, request_data

    def create_investigation(
        self,
        workspace_id: str,
        payload: WorkspaceInvestigationRequest,
        jobs: JobManager,
    ) -> tuple[Any, dict[str, Any]]:
        """Create one stable user-visible record and its first isolated Agent Run."""
        with self._lock:
            workspace = self.database.get_workspace(workspace_id)
            if workspace is None:
                raise WorkspaceNotFound("Workspace not found")
            submission, request_data = self._submission(workspace, payload)
            investigation_id = str(uuid4())
            run_id = new_run_id()
            supplied_name = (payload.name or "").strip()
            name = (supplied_name or self._issue_default_name(payload.issue)).strip()[:160]
            self.database.create_investigation_record(
                workspace_id,
                investigation_id,
                name,
                request_data,
                name_is_custom=bool(supplied_name),
            )
            self.database.reserve_attempt(investigation_id, run_id, request_data)
            try:
                job = jobs.submit(submission, run_id=run_id)
            except Exception:
                self.database.rollback_unsubmitted_investigation(investigation_id)
                raise
            row = self.database.get_investigation(investigation_id)
            assert row is not None
            return job, row

    def rerun_investigation(
        self,
        workspace_id: str,
        investigation_id: str,
        payload: WorkspaceInvestigationRequest,
        jobs: JobManager,
    ) -> tuple[Any, dict[str, Any]]:
        """Queue a new Run while preserving the record ID and last report pointer."""
        with self._lock:
            workspace = self.database.get_workspace(workspace_id)
            record = self.database.get_investigation(investigation_id)
            if workspace is None:
                raise WorkspaceNotFound("Workspace not found")
            if record is None or record["workspace_id"] != workspace_id:
                raise InvestigationNotFound("Investigation not found")
            previous_run_id = record["latest_attempt_run_id"]
            if previous_run_id:
                try:
                    if jobs.get(previous_run_id).state not in _TERMINAL_STATES:
                        raise ActiveInvestigationsError(1)
                except FileNotFoundError as error:
                    raise InvestigationNotFound(
                        "Latest attempt metadata is unavailable"
                    ) from error
            submission, request_data = self._submission(workspace, payload)
            run_id = new_run_id()
            previous_run, previous_request = self.database.reserve_attempt(
                investigation_id, run_id, request_data
            )
            try:
                job = jobs.submit(submission, run_id=run_id)
            except Exception:
                self.database.rollback_attempt(
                    investigation_id, run_id, previous_run, previous_request
                )
                raise
            row = self.database.get_investigation(investigation_id)
            assert row is not None
            return job, row

    def on_run_completed(self, job: Any) -> None:
        report_title = None
        report_generated = False
        if job.state.value == "succeeded" and job.report_available:
            try:
                report = self.artifacts.read_report(job.run_id)
                if report.status in {
                    InvestigationStatus.COMPLETED,
                    InvestigationStatus.INSUFFICIENT_EVIDENCE,
                }:
                    report_generated = True
                    report_title = report.issue.title or None
                else:
                    return
            except (FileNotFoundError, OSError, ValueError):
                return
        self.database.complete_attempt(
            job.run_id,
            report_generated=report_generated,
            report_title=report_title,
        )

    def create_workspace(self, name: str | None, repo_url: str) -> dict[str, Any]:
        normalized, repo_key, repo_name = self.normalize_repository(repo_url)
        final_name = (name or repo_name).strip()
        if not final_name or len(final_name) > 120:
            raise ValueError("Workspace name must contain 1 to 120 characters")
        return self.database.create_workspace(final_name, normalized, repo_key)

    def delete_workspace(self, workspace_id: str, jobs: JobManager) -> bool:
        with self._lock:
            workspace = self.database.get_workspace(workspace_id)
            if workspace is None:
                return False
            active = 0
            for record in self.database.list_investigations(workspace_id):
                for run in self.database.runs_for_investigation(record["investigation_id"]):
                    try:
                        if jobs.get(run["run_id"]).state not in _TERMINAL_STATES:
                            active += 1
                    except FileNotFoundError:
                        continue
            if active:
                raise ActiveInvestigationsError(active)
            return self.database.soft_delete_workspace(workspace_id)

    def delete_investigation(self, investigation_id: str, jobs: JobManager) -> bool:
        with self._lock:
            record = self.database.get_investigation(investigation_id)
            if record is None:
                record = self.database.get_investigation_by_run(investigation_id)
            if record is None:
                return False
            for run in self.database.runs_for_investigation(record["investigation_id"]):
                try:
                    if jobs.get(run["run_id"]).state not in _TERMINAL_STATES:
                        raise ActiveInvestigationsError(1)
                except FileNotFoundError as error:
                    raise InvestigationNotFound("Run metadata is unavailable") from error
            return self.database.soft_delete_investigation(record["investigation_id"])

    def ensure_visible(self, run_id: str) -> None:
        if self.database.is_deleted_or_inactive(run_id):
            raise InvestigationNotFound("Investigation not found")

    def run_parameters(self, run_id: str) -> dict[str, Any]:
        record = self.database.get_investigation_by_run(run_id)
        run = self.database.get_run(run_id)
        if record is None or run is None:
            raise InvestigationNotFound("Run parameters not found")
        return {
            "run_id": run_id,
            "investigation_id": record["investigation_id"],
            "workspace_id": record["workspace_id"],
            "name": record["name"],
            "parameters_source": run["parameters_source"],
            "parameters": json.loads(run["request_json"]),
        }

    def record_parameters(self, investigation_id: str) -> dict[str, Any]:
        run = self.database.latest_parameters(investigation_id)
        if run is None:
            raise InvestigationNotFound("Investigation parameters not found")
        return {
            "run_id": run["run_id"],
            "investigation_id": run["investigation_id"],
            "workspace_id": run["workspace_id"],
            "name": run["name"],
            "parameters_source": run["parameters_source"],
            "parameters": json.loads(run["request_json"]),
        }

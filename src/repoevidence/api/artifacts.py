"""Manifest-bound artifact access for API handlers and restart recovery."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repoevidence.api.schemas import RUN_ID_PATTERN, InvestigationRun
from repoevidence.domain.investigation import InvestigationReport
from repoevidence.domain.models import RepositorySnapshot, SnapshotManifest
from repoevidence.services.manifest_workspace import ManifestWorkspace

MAX_SOURCE_LINES = 400
MAX_SOURCE_CHARS = 40_000


class ArtifactNotFoundError(FileNotFoundError):
    pass


class ArtifactStore:
    def __init__(self, results_root: Path, snapshots_root: Path) -> None:
        self.results_root = results_root.resolve()
        self.snapshots_root = snapshots_root.resolve()
        self.results_root.mkdir(parents=True, exist_ok=True)
        self._trace_lock = threading.Lock()

    def run_dir(self, run_id: str) -> Path:
        if not RUN_ID_PATTERN.fullmatch(run_id):
            raise ArtifactNotFoundError("Unknown investigation run")
        return self.results_root / run_id

    def write_job(self, job: InvestigationRun) -> None:
        directory = self.run_dir(job.run_id)
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "job.json"
        temporary = directory / "job.json.tmp"
        temporary.write_text(job.model_dump_json(indent=2), encoding="utf-8", newline="\n")
        os.replace(temporary, target)

    def remove_unstarted_job(self, run_id: str) -> None:
        """Remove only metadata created by a submission that never reached a worker."""
        directory = self.run_dir(run_id)
        for filename in ("job.json", "job.json.tmp"):
            path = directory / filename
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        try:
            directory.rmdir()
        except OSError:
            # Never remove a directory containing trace, report, or snapshot data.
            pass

    def read_job(self, run_id: str) -> InvestigationRun:
        path = self.run_dir(run_id) / "job.json"
        try:
            return InvestigationRun.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise ArtifactNotFoundError("Unknown investigation run") from error

    def list_jobs(self) -> list[InvestigationRun]:
        jobs: list[InvestigationRun] = []
        for path in self.results_root.glob("*/job.json"):
            try:
                jobs.append(InvestigationRun.model_validate_json(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return sorted(jobs, key=lambda job: job.created_at, reverse=True)

    def read_report(self, run_id: str) -> InvestigationReport:
        path = self.run_dir(run_id) / "report.json"
        try:
            return InvestigationReport.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise ArtifactNotFoundError("Report is not available") from error

    def markdown_path(self, run_id: str) -> Path:
        path = self.run_dir(run_id) / "report.md"
        if not path.is_file():
            raise ArtifactNotFoundError("Markdown report is not available")
        return path

    def trace_events(self, run_id: str, after_sequence: int = 0) -> list[dict[str, Any]]:
        path = self.run_dir(run_id) / "trace.jsonl"
        if not path.is_file():
            return []
        events: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            sequence = event.get("sequence")
            if isinstance(sequence, int) and sequence > after_sequence:
                events.append(event)
        return events

    def append_trace_event(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        """Persist a bounded pre-Service event and allocate its stable sequence."""
        directory = self.run_dir(run_id)
        path = directory / "trace.jsonl"
        with self._trace_lock:
            last_sequence = max(
                (int(item["sequence"]) for item in self.trace_events(run_id)),
                default=0,
            )
            record = {
                "sequence": last_sequence + 1,
                "run_id": run_id,
                "timestamp": datetime.now(UTC).isoformat(),
                "step": 0,
                "event_type": str(event.get("event_type", "run_event"))[:80],
                "tool_name": None,
                "arguments_summary": None,
                "result_status": str(event.get("result_status", "observed"))[:40],
                "duration_ms": None,
                "error_type": (
                    str(event["error_type"])[:120] if event.get("error_type") else None
                ),
            }
            if event.get("message"):
                record["message"] = str(event["message"])[:1_000]
            directory.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            return record

    def read_source(
        self,
        run_id: str,
        relative_path: str,
        start_line: int,
        end_line: int,
    ) -> dict[str, Any]:
        if start_line < 1 or end_line < start_line:
            raise ValueError("Invalid source line range")
        if end_line - start_line + 1 > MAX_SOURCE_LINES:
            raise ValueError(f"Source range is limited to {MAX_SOURCE_LINES} lines")
        directory = self.run_dir(run_id)
        try:
            snapshot = RepositorySnapshot.model_validate_json(
                (directory / "snapshot.json").read_text(encoding="utf-8")
            )
            manifest = SnapshotManifest.model_validate_json(
                (directory / "manifest.json").read_text(encoding="utf-8")
            )
        except FileNotFoundError as error:
            raise ArtifactNotFoundError("Snapshot metadata is not available") from error
        snapshot_path = snapshot.local_path.resolve(strict=True)
        if not snapshot_path.is_relative_to(self.snapshots_root):
            raise ArtifactNotFoundError("Snapshot is outside the configured snapshot root")
        workspace = ManifestWorkspace(snapshot, manifest)
        normalized, text = workspace.read_text(relative_path)
        lines = text.splitlines()
        if start_line > len(lines):
            raise ValueError("Start line is past end of file")
        bounded_end = min(end_line, len(lines))
        source = "\n".join(lines[start_line - 1 : bounded_end])
        if len(source) > MAX_SOURCE_CHARS:
            raise ValueError(f"Source response is limited to {MAX_SOURCE_CHARS} characters")
        return {
            "run_id": run_id,
            "snapshot_id": snapshot.snapshot_id,
            "commit": snapshot.resolved_commit_sha,
            "path": normalized,
            "start_line": start_line,
            "end_line": bounded_end,
            "source": source,
        }

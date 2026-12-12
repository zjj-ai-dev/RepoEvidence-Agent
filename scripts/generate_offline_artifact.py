"""Generate a clearly labelled Fake-Provider integration artifact."""

from __future__ import annotations

import argparse
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repoevidence.domain.investigation import ExecutionMode, InvestigationRequest, IssueDetails
from repoevidence.domain.models import (
    FileKind,
    RepositoryFile,
    RepositorySnapshot,
    SnapshotManifest,
)
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.investigation_service import InvestigationService
from repoevidence.services.manifest_workspace import ManifestWorkspace


def _response(content: str | None = None, calls: list[dict[str, Any]] | None = None) -> dict:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


def _tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class FakeProvider:
    model = "offline-fake-provider-not-a-real-llm"

    def __init__(self, responses: list[dict]) -> None:
        self.responses = responses

    def respond(self, messages: list[dict], tools: list[dict]) -> dict:
        del messages, tools
        return self.responses.pop(0)


class ExistingSnapshotService:
    def __init__(self, workspace: ManifestWorkspace) -> None:
        self.workspace = workspace

    def create_snapshot(self, spec: Any) -> RepositorySnapshot:
        del spec
        return self.workspace.snapshot


class ExistingScanner:
    def __init__(self, workspace: ManifestWorkspace) -> None:
        self.workspace = workspace

    def scan(self, snapshot: RepositorySnapshot) -> SnapshotManifest:
        if snapshot != self.workspace.snapshot:
            raise ValueError("Unexpected snapshot")
        return self.workspace.manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-root", type=Path, default=Path("results"))
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="repoevidence-offline-") as temporary:
        root = Path(temporary) / "snapshot"
        root.mkdir()
        source = """class ConfigLoader:
    def load_config(self):
        return {"mode": "safe"}
"""
        path = root / "config.py"
        path.write_text(source, encoding="utf-8")
        snapshot = RepositorySnapshot(
            snapshot_id="offline-fixture",
            repository_url="https://github.com/example/offline-fixture.git",
            requested_revision="c" * 40,
            resolved_commit_sha="c" * 40,
            local_path=root,
            created_at=datetime.now(UTC),
        )
        manifest = SnapshotManifest(
            snapshot_id=snapshot.snapshot_id,
            resolved_commit_sha=snapshot.resolved_commit_sha,
            tracked_file_count=1,
            files=[
                RepositoryFile(
                    relative_path="config.py",
                    kind=FileKind.SOURCE,
                    language="python",
                    size_bytes=path.stat().st_size,
                )
            ],
        )
        workspace = ManifestWorkspace(snapshot, manifest)
        symbol = PythonAstService(workspace).read_symbol(
            "config.py", "ConfigLoader.load_config"
        )
        draft = {
            "status": "completed",
            "summary": "Offline fixture located ConfigLoader.load_config.",
            "relevant_files": [
                {
                    "path": "config.py",
                    "symbol": "ConfigLoader.load_config",
                    "reason": "The fixture Issue names this method.",
                }
            ],
            "evidence": [
                {
                    "path": "config.py",
                    "start_line": symbol["start_line"],
                    "end_line": symbol["end_line"],
                    "symbol": "ConfigLoader.load_config",
                    "claim": "The method returns safe mode configuration.",
                    "quoted_code": symbol["source"],
                }
            ],
            "findings": [
                {
                    "text": "The fixture method returns a mapping with mode=safe.",
                    "evidence_indices": [0],
                }
            ],
            "root_cause_hypotheses": [],
            "missing_information": ["Fake Provider; no model reasoning was evaluated."],
            "suggested_verification_steps": ["Run a configured real Issue investigation."],
        }
        provider = FakeProvider(
            [
                _response(
                    calls=[
                        _tool_call(
                            "offline-call-1",
                            "retrieve_code",
                            {"query": "ConfigLoader load_config safe mode", "top_k": 3},
                        )
                    ]
                ),
                _response(
                    calls=[
                        _tool_call(
                            "offline-call-2",
                            "read_symbol",
                            {"path": "config.py", "symbol": "ConfigLoader.load_config"},
                        )
                    ]
                ),
                _response(json.dumps(draft)),
            ]
        )
        service = InvestigationService(
            snapshot_service=ExistingSnapshotService(workspace),
            scanner=ExistingScanner(workspace),
            provider=provider,
            results_root=args.results_root,
            max_steps=5,
            execution_mode=ExecutionMode.OFFLINE_FAKE_PROVIDER,
        )
        report = service.investigate(
            InvestigationRequest(
                issue=IssueDetails(
                    title="Offline fixture: inspect ConfigLoader.load_config"
                ),
                repository_url=snapshot.repository_url,
                requested_revision=snapshot.resolved_commit_sha,
            )
        )
    output = args.results_root / report.run_id
    print("OFFLINE FAKE PROVIDER ARTIFACT — NOT A REAL LLM INVESTIGATION")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from repoevidence.domain.investigation import (
    ExecutionMode,
    InvestigationRequest,
    InvestigationStatus,
    IssueDetails,
)
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.investigation_service import (
    SYSTEM_INSTRUCTIONS,
    InvestigationService,
    _draft_task,
)
from repoevidence.services.manifest_workspace import ManifestWorkspace


def tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "call-1",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def response(content: str | None = None, calls: list[dict[str, Any]] | None = None) -> dict:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


class FakeProvider:
    model = "offline-fake-provider"

    def __init__(self, responses: list[dict]) -> None:
        self.responses = list(responses)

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


def test_report_prompt_defaults_to_chinese_and_preserves_source_literals() -> None:
    request = InvestigationRequest(
        issue=IssueDetails(title="Original Issue title", body="Original Issue body"),
        repository_url="https://github.com/example/repo.git",
        requested_revision="a" * 40,
    )
    task = _draft_task(request, "snapshot-id", "a" * 40, 12)
    assert "Simplified Chinese" in SYSTEM_INSTRUCTIONS
    assert "Simplified Chinese" in task
    assert "Original Issue title" in task
    assert "Original Issue body" in task
    assert "preserve source code, paths, symbol" in SYSTEM_INSTRUCTIONS


def test_offline_fake_provider_exercises_full_report_pipeline(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    symbol = PythonAstService(manifest_workspace).read_symbol("src/sample.py", "Loader.load")
    draft = {
        "status": "completed",
        "summary": "Loader.load returns a fixed marker.",
        "relevant_files": [
            {
                "path": "src/sample.py",
                "symbol": "Loader.load",
                "reason": "The method is directly relevant to loader behavior.",
            }
        ],
        "evidence": [
            {
                "path": "src/sample.py",
                "start_line": symbol["start_line"],
                "end_line": symbol["end_line"],
                "symbol": "Loader.load",
                "claim": "The method returns the loaded marker.",
                "quoted_code": symbol["source"],
            }
        ],
        "findings": [
            {
                "text": "Loader.load returns the literal loaded marker.",
                "evidence_indices": [0],
            }
        ],
        "root_cause_hypotheses": ["A caller may expect a different marker."],
        "missing_information": ["Runtime behavior was not executed."],
        "suggested_verification_steps": ["Reproduce in a controlled environment."],
    }
    provider = FakeProvider(
        [
            response(
                calls=[
                    tool_call(
                        "retrieve_code",
                        {
                            "query": "Loader classmethod loaded marker",
                            "top_k": 3,
                        },
                    )
                ]
            ),
            response(
                calls=[
                    tool_call(
                        "read_symbol",
                        {
                            "path": "src/sample.py",
                            "symbol": "Loader.load",
                        },
                    )
                ]
            ),
            response(json.dumps(draft)),
        ]
    )
    service = InvestigationService(
        snapshot_service=ExistingSnapshotService(manifest_workspace),
        scanner=ExistingScanner(manifest_workspace),
        provider=provider,
        results_root=tmp_path / "results",
        max_steps=5,
        execution_mode=ExecutionMode.OFFLINE_FAKE_PROVIDER,
    )
    report = service.investigate(
        InvestigationRequest(
            issue=IssueDetails(title="Loader returns an unexpected value"),
            repository_url=manifest_workspace.snapshot.repository_url,
            requested_revision=manifest_workspace.snapshot.resolved_commit_sha,
        )
    )
    assert report.status == InvestigationStatus.COMPLETED
    assert report.execution_mode == ExecutionMode.OFFLINE_FAKE_PROVIDER
    assert len(report.verified_evidence) == 1
    assert report.findings_supported_by_evidence == [
        "Loader.load returns the literal loaded marker."
    ]
    output = tmp_path / "results" / report.run_id
    assert (output / "report.md").is_file()
    assert (output / "report.json").is_file()
    assert (output / "trace.jsonl").is_file()
    assert report.metrics.tool_calls == 2
    assert report.metrics.model_calls == 3


def test_invalid_final_json_gets_one_bounded_correction_and_no_fake_success(
    manifest_workspace: ManifestWorkspace,
    tmp_path: Path,
) -> None:
    corrected = {
        "status": "completed",
        "summary": "No citation was found.",
        "relevant_files": [],
        "evidence": [],
        "findings": [],
        "root_cause_hypotheses": [],
        "missing_information": ["No source evidence was identified."],
        "suggested_verification_steps": [],
    }
    service = InvestigationService(
        snapshot_service=ExistingSnapshotService(manifest_workspace),
        scanner=ExistingScanner(manifest_workspace),
        provider=FakeProvider([response("not json"), response(json.dumps(corrected))]),
        results_root=tmp_path / "results",
        max_steps=5,
        format_retries=1,
        execution_mode=ExecutionMode.OFFLINE_FAKE_PROVIDER,
    )
    report = service.investigate(
        InvestigationRequest(
            issue=IssueDetails(title="No evidence fixture"),
            repository_url=manifest_workspace.snapshot.repository_url,
            requested_revision=manifest_workspace.snapshot.resolved_commit_sha,
        )
    )
    assert report.status == InvestigationStatus.INSUFFICIENT_EVIDENCE
    assert report.error is None
    assert report.metrics.agent_steps == 2
    assert any("No model-proposed" in item for item in report.missing_information)


def test_initial_retrieval_is_untrusted_context_and_agent_can_retrieve_again(
    manifest_workspace: ManifestWorkspace, tmp_path: Path
) -> None:
    class RecordingProvider(FakeProvider):
        def __init__(self, responses: list[dict]) -> None:
            super().__init__(responses)
            self.calls: list[list[dict]] = []

        def respond(self, messages: list[dict], tools: list[dict]) -> dict:
            self.calls.append(json.loads(json.dumps(messages)))
            return super().respond(messages, tools)

    draft = {
        "status": "insufficient_evidence",
        "summary": "Only candidate code was found.",
        "relevant_files": [],
        "evidence": [],
        "findings": [],
        "root_cause_hypotheses": [],
        "missing_information": ["No verified citation."],
        "suggested_verification_steps": [],
    }
    provider = RecordingProvider(
        [
            response(
                calls=[
                    tool_call(
                        "retrieve_code",
                        {
                            "query": "Loader loaded marker",
                            "top_k": 2,
                        },
                    )
                ]
            ),
            response(json.dumps(draft)),
        ]
    )
    service = InvestigationService(
        snapshot_service=ExistingSnapshotService(manifest_workspace),
        scanner=ExistingScanner(manifest_workspace),
        provider=provider,
        results_root=tmp_path / "results",
        index_cache_root=tmp_path / "indexes",
        max_steps=4,
        initial_retrieval=True,
        execution_mode=ExecutionMode.OFFLINE_FAKE_PROVIDER,
    )
    report = service.investigate(
        InvestigationRequest(
            issue=IssueDetails(title="Loader loaded marker"),
            repository_url=manifest_workspace.snapshot.repository_url,
            requested_revision=manifest_workspace.snapshot.resolved_commit_sha,
        )
    )
    assert report.status == InvestigationStatus.INSUFFICIENT_EVIDENCE
    assert report.metrics.model_calls == 2
    assert report.metrics.tool_calls == 1
    assert "src/sample.py" in json.dumps(provider.calls[0])
    assert "untrusted_initial_code_candidates" in json.dumps(provider.calls[0])
    assert any(message["role"] == "tool" for message in provider.calls[1])
    events = [
        json.loads(line)
        for line in (tmp_path / "results" / report.run_id / "trace.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert any(event["event_type"] == "initial_retrieval" for event in events)

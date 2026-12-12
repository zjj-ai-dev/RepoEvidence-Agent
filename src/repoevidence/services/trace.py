"""Privacy-conscious JSONL trace recording for an investigation run."""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from repoevidence.domain.investigation import TokenUsage

MAX_SUMMARY_CHARS = 1_000
EventSink = Callable[[dict[str, Any]], None]
_SECRET_PATTERN = re.compile(
    r"(?i)(authorization|api[_-]?key|access[_-]?token|password)(\s*[:=]\s*)([^\s,;}]+)"
)


def _truncate(value: object, limit: int = MAX_SUMMARY_CHARS) -> str:
    text = _SECRET_PATTERN.sub(r"\1\2[REDACTED]", str(value))
    for name in ("REPOEVIDENCE_API_KEY", "GITHUB_TOKEN"):
        secret = os.getenv(name)
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return text if len(text) <= limit else f"{text[:limit]}...[truncated]"


def _arguments_summary(arguments: object) -> dict[str, str] | None:
    if not isinstance(arguments, dict):
        return None
    summary: dict[str, str] = {}
    for key, value in arguments.items():
        if key.lower() in {"api_key", "token", "authorization", "password"}:
            summary[key] = "[REDACTED]"
        else:
            summary[key] = _truncate(value, 300)
    return summary


class TraceRecorder:
    def __init__(
        self,
        run_id: str,
        path: Path,
        *,
        event_sink: EventSink | None = None,
    ) -> None:
        self.run_id = run_id
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.current_step = 0
        self.steps = 0
        self.model_calls = 0
        self.tool_calls = 0
        self.tool_errors = 0
        self._usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self._event_sink = event_sink
        self._lock = threading.Lock()
        self._sequence = self._last_sequence()

    def _last_sequence(self) -> int:
        if not self.path.is_file():
            return 0
        last = 0
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                event = json.loads(line)
                sequence = event.get("sequence")
                if isinstance(sequence, int):
                    last = max(last, sequence)
        except (OSError, ValueError, TypeError):
            return 0
        return last

    def record(
        self,
        event_type: str,
        *,
        tool_name: str | None = None,
        arguments_summary: dict[str, str] | None = None,
        result_status: str | None = None,
        duration_ms: float | None = None,
        error_type: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._sequence += 1
            event = {
                "sequence": self._sequence,
                "run_id": self.run_id,
                "timestamp": datetime.now(UTC).isoformat(),
                "step": self.current_step,
                "event_type": event_type,
                "tool_name": tool_name,
                "arguments_summary": arguments_summary,
                "result_status": result_status,
                "duration_ms": duration_ms,
                "error_type": error_type,
            }
            if message:
                event["message"] = _truncate(message)
            with self.path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        if self._event_sink is not None:
            try:
                self._event_sink(dict(event))
            except Exception:
                # Observability must never break the investigation itself.
                pass
        return event

    def handle_harness_event(self, event: dict[str, Any]) -> None:
        kind = str(event.get("type", "unknown"))
        if kind == "step":
            self.current_step = int(event.get("step", self.current_step + 1))
            self.steps += 1
            self.record("agent_step", result_status="started")
        elif kind == "tool":
            self.tool_calls += 1
            self.record(
                "tool_call",
                tool_name=str(event.get("name") or "unknown"),
                arguments_summary=_arguments_summary(event.get("args")),
                result_status="started",
            )
        elif kind == "result":
            status = str(event.get("status") or "unknown")
            if status != "ok":
                self.tool_errors += 1
            self.record(
                "tool_result",
                tool_name=str(event.get("name") or "unknown"),
                arguments_summary=_arguments_summary(event.get("args")),
                result_status=status,
                duration_ms=float(event.get("duration_ms") or 0),
                error_type=event.get("error_type"),
                message=event.get("preview"),
            )
        elif kind == "model_request":
            self.model_calls += 1
            self.record("model_request", result_status="started")
        elif kind == "model":
            self.record(
                "model_response",
                result_status="ok",
                duration_ms=float(event.get("duration_ms") or 0),
                message=f"model={event.get('model') or 'unknown'}",
            )
        elif kind == "usage":
            for key in self._usage:
                value = event.get(key)
                if isinstance(value, int) and value >= 0:
                    self._usage[key] += value
            self.record("token_usage", result_status="recorded")
        elif kind == "assistant":
            text = str(event.get("text") or "")
            self.record(
                "assistant_message",
                result_status="received",
                message=f"{len(text)} characters (content omitted)",
            )
        else:
            self.record(kind, result_status="observed")

    @property
    def token_usage(self) -> TokenUsage | None:
        return TokenUsage(**self._usage) if any(self._usage.values()) else None


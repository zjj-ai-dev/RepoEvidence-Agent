"""Green-Agent model/tool loop (MIT; selectively vendored).

The control flow is derived from ``agent/agent.py`` at Green-Agent commit
``c829587716280cda6f98417f4fbc878acf86418b``. RepoEvidence adds model-usage
and duration events plus a bounded identical-call stall guard.
It also adds a budget reminder near the end of a run without changing tool choice.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from repoevidence.vendor.green_agent.tools import Args, Tool, definitions

DEFAULT_MAX_STEPS = 30
MAX_IDENTICAL_TOOL_CALLS = 3
MAX_RESULT_CHARS = 60_000
LOG_RESULT_CHARS = 4_000
EMPTY_REPLY = "(Agent finished without a text response.)"

Message = dict[str, Any]
Event = dict[str, Any]
OnEvent = Callable[[Event], None]


class Approver(Protocol):
    def approve(self, tool: Tool, args: Args) -> bool: ...


class ModelProvider(Protocol):
    model: str

    def respond(
        self,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> Any: ...


class AgentError(Exception):
    """The loop stopped abnormally; ``messages`` is the history so far."""

    def __init__(self, message: str, messages: list[Message]) -> None:
        super().__init__(message)
        self.messages = messages


@dataclass
class AgentResult:
    text: str
    messages: list[Message]


def error_text(error: object) -> str:
    if isinstance(error, BaseException):
        return str(error) or type(error).__name__
    if error is None:
        return ""
    return str(error)


def render_tool_result(value: object, max_chars: int = MAX_RESULT_CHARS) -> str:
    if isinstance(value, str):
        serialized = value
    else:
        serialized = json.dumps(value, indent=2, ensure_ascii=False, default=str)
    if len(serialized) <= max_chars:
        return serialized
    return f"{serialized[:max_chars]}\n...[tool result truncated by harness]"


def _part_text(part: object) -> str:
    if isinstance(part, str):
        return part
    if isinstance(part, dict):
        return str(part.get("text") or "")
    return str(getattr(part, "text", None) or "")


def _field(obj: object, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def message_text(message: object) -> str:
    content = _field(message, "content")
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        return "".join(_part_text(part) for part in content)
    return ""


def result_status(rendered: str) -> str:
    if rendered.startswith("ERROR:"):
        return "error"
    if rendered.startswith("DENIED:"):
        return "denied"
    return "ok"


def parse_tool_args(args_text: object) -> Args | None:
    if isinstance(args_text, dict):
        return args_text
    if args_text is None:
        return {}
    if not isinstance(args_text, str):
        return None
    if not args_text.strip():
        return {}
    try:
        parsed = json.loads(args_text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def tool_call_signature(call: object) -> str:
    """Return a stable signature used only to detect consecutive exact repeats."""

    function = _field(call, "function")
    name = _field(function, "name")
    args_text = _field(function, "arguments")
    args = parse_tool_args(args_text)
    normalized = (
        json.dumps(args, sort_keys=True, separators=(",", ":"), default=str)
        if args is not None
        else str(args_text)
    )
    return f"{name}\0{normalized}"


def message_to_dict(message: object) -> Message:
    if isinstance(message, dict):
        result = dict(message)
    else:
        dump = getattr(message, "model_dump", None)
        if not callable(dump):
            raise TypeError(f"Unsupported message object: {type(message)!r}")
        result = dump(exclude_none=True)
    result.setdefault("role", "assistant")
    if not result.get("tool_calls"):
        result.setdefault("content", "")
    return result


def _usage_dict(response: object) -> dict[str, int]:
    usage = _field(response, "usage")
    values: dict[str, int] = {}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = _field(usage, name)
        if isinstance(value, int):
            values[name] = value
    return values


@dataclass(frozen=True)
class ToolContext:
    registry: dict[str, Tool]
    permissions: Approver
    emit: Callable[[str, dict[str, Any]], None]


def run_tool_call(call: object, context: ToolContext) -> Message:
    function = _field(call, "function")
    name = _field(function, "name")
    args_text = _field(function, "arguments")
    tool = context.registry.get(name) if isinstance(name, str) else None
    args = parse_tool_args(args_text)

    context.emit("tool", {"name": name, "args": args, "args_text": args_text})
    started = time.monotonic()
    result: object
    error_type: str | None = None
    try:
        if tool is None:
            raise ValueError(f"Unknown tool requested: {name}")
        if args is None:
            raise ValueError("Invalid tool arguments.")
        if context.permissions.approve(tool, args):
            result = tool.execute(args)
        else:
            result = "DENIED: Tool is not present in the read-only allowlist."
    except Exception as error:  # tool failures are observations for the model
        error_type = type(error).__name__
        result = f"ERROR: {error_text(error)}"

    rendered = render_tool_result(result)
    context.emit(
        "result",
        {
            "name": name,
            "args": args,
            "status": result_status(rendered),
            "preview": rendered[:LOG_RESULT_CHARS],
            "duration_ms": round((time.monotonic() - started) * 1000, 3),
            "error_type": error_type,
        },
    )
    return {
        "role": "tool",
        "tool_call_id": _field(call, "id"),
        "content": rendered,
    }


def initial_messages(
    task: str,
    instructions: str,
    prior_messages: Sequence[Message] | None,
) -> list[Message]:
    user: Message = {"role": "user", "content": task}
    if prior_messages:
        return [*prior_messages, user]
    return [{"role": "system", "content": instructions}, user]


def run_agent(
    task: str,
    *,
    provider: ModelProvider,
    registry: dict[str, Tool],
    permissions: Approver,
    max_steps: int = DEFAULT_MAX_STEPS,
    instructions: str,
    on_event: OnEvent | None = None,
    prior_messages: Sequence[Message] | None = None,
    stop: Callable[[], bool] | None = None,
    final_only_step: bool = False,
    allow_tools: bool = True,
) -> AgentResult:
    """Run model → tool → observation turns until the model stops calling tools."""

    if max_steps <= 0:
        raise ValueError("max_steps must be positive")

    def emit(kind: str, data: dict[str, Any]) -> None:
        if on_event is not None:
            on_event({"type": kind, **data})

    messages = initial_messages(task, instructions, prior_messages)
    context = ToolContext(registry, permissions, emit)
    tool_definitions = definitions(registry) if allow_tools else None
    previous_tool_signature: str | None = None
    identical_tool_calls = 0

    for step in range(1, max_steps + 1):
        if stop is not None and stop():
            raise AgentError("Stopped by user.", messages)
        if allow_tools and max_steps >= 4 and step == max_steps - 2:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "The investigation has three model turns remaining. "
                        "Use the observations already collected to finish the requested report. "
                        "If source evidence is insufficient, state that explicitly."
                    ),
                }
            )
            emit("budget_reminder", {"remaining_steps": 3})
        final_phase = not allow_tools or (final_only_step and step == max_steps)
        if final_only_step and allow_tools and step == max_steps:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Exploration is finished. Submit the requested final JSON report now "
                        "using only source observations already obtained. Cite exact observed "
                        "lines; if evidence is insufficient, report insufficient_evidence. "
                        "Do not request more tools or invent citations."
                    ),
                }
            )
            emit("finalization_started", {"step": step})
        model = provider.model
        emit("step", {"step": step, "max_steps": max_steps, "model": model})

        started = time.monotonic()
        emit("model_request", {"model": model})
        response = provider.respond(messages, None if final_phase else tool_definitions)
        emit(
            "model",
            {
                "model": provider.model,
                "duration_ms": round((time.monotonic() - started) * 1000, 3),
            },
        )
        usage = _usage_dict(response)
        if usage:
            emit("usage", usage)
        choices = _field(response, "choices") or []
        message = _field(choices[0], "message") if choices else None
        if message is None:
            raise AgentError("Model returned no message.", messages)

        messages.append(message_to_dict(message))
        text = message_text(message)
        calls = _field(message, "tool_calls") or []
        if final_phase and calls:
            raise AgentError("Model requested tools during the final-only phase.", messages)
        if not calls:
            final_text = text or EMPTY_REPLY
            emit("assistant", {"text": final_text})
            return AgentResult(text=final_text, messages=messages)
        if text:
            emit("assistant", {"text": text})

        for call in calls:
            signature = tool_call_signature(call)
            if signature == previous_tool_signature:
                identical_tool_calls += 1
            else:
                previous_tool_signature = signature
                identical_tool_calls = 1
            if identical_tool_calls >= MAX_IDENTICAL_TOOL_CALLS:
                emit(
                    "loop_stalled",
                    {
                        "reason": "identical_tool_call",
                        "repeat_count": identical_tool_calls,
                    },
                )
                raise AgentError(
                    "Agent repeated an identical tool call 3 consecutive times.",
                    messages,
                )
            messages.append(run_tool_call(call, context))

    raise AgentError(f"Agent exceeded the maximum of {max_steps} steps.", messages)


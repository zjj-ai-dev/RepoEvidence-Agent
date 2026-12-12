"""Green-Agent conversation session (MIT; selectively vendored)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from repoevidence.vendor.green_agent.agent import (
    DEFAULT_MAX_STEPS,
    AgentError,
    Approver,
    Event,
    Message,
    ModelProvider,
    OnEvent,
    run_agent,
)
from repoevidence.vendor.green_agent.tools import Tool


@dataclass(frozen=True)
class Outcome:
    text: str | None
    error: str | None
    error_type: str | None
    steps: int
    tool_calls: int
    tool_errors: int
    seconds: float

    @property
    def ok(self) -> bool:
        return self.error is None


class Session:
    def __init__(
        self,
        *,
        provider: ModelProvider,
        registry: dict[str, Tool],
        permissions: Approver,
        instructions: str,
        max_steps: int = DEFAULT_MAX_STEPS,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.permissions = permissions
        self.instructions = instructions
        self.max_steps = max_steps
        self.history: list[Message] | None = None

    def reset(self) -> None:
        self.history = None

    def run(
        self,
        task: str,
        *,
        on_event: OnEvent | None = None,
        stop: Callable[[], bool] | None = None,
        final_only_step: bool = False,
        allow_tools: bool = True,
    ) -> Outcome:
        steps = tool_calls = tool_errors = 0

        def observe(event: Event) -> None:
            nonlocal steps, tool_calls, tool_errors
            if event["type"] == "step":
                steps += 1
            elif event["type"] == "tool":
                tool_calls += 1
            elif event["type"] == "result" and event.get("status") != "ok":
                tool_errors += 1
            if on_event is not None:
                on_event(event)

        started = time.monotonic()

        def outcome(
            text: str | None,
            error: str | None,
            error_type: str | None,
        ) -> Outcome:
            return Outcome(
                text=text,
                error=error,
                error_type=error_type,
                steps=steps,
                tool_calls=tool_calls,
                tool_errors=tool_errors,
                seconds=time.monotonic() - started,
            )

        try:
            result = run_agent(
                task,
                provider=self.provider,
                registry=self.registry,
                permissions=self.permissions,
                instructions=self.instructions,
                max_steps=self.max_steps,
                on_event=observe,
                prior_messages=self.history,
                stop=stop,
                final_only_step=final_only_step,
                allow_tools=allow_tools,
            )
        except AgentError as failure:
            self.history = failure.messages
            return outcome(None, str(failure), type(failure).__name__)
        except Exception as failure:  # provider errors must not look successful
            return outcome(
                None,
                f"{type(failure).__name__}: {failure}",
                type(failure).__name__,
            )
        self.history = result.messages
        return outcome(result.text, None, None)


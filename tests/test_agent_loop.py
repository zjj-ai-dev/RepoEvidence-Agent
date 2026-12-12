from __future__ import annotations

import json
from typing import Any

from repoevidence.vendor.green_agent.session import Session
from repoevidence.vendor.green_agent.tools import Tool


def tool_call(name: str, arguments: object, call_id: str = "call-1") -> dict[str, Any]:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


def response(content: str | None = None, calls: list[dict[str, Any]] | None = None) -> dict:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


class FakeProvider:
    model = "offline-fake"

    def __init__(self, responses: list[dict]) -> None:
        self.responses = list(responses)
        self.seen_messages: list[list[dict]] = []
        self.seen_tools: list[list[dict] | None] = []

    def respond(self, messages: list[dict], tools: list[dict]) -> dict:
        self.seen_messages.append(list(messages))
        self.seen_tools.append(tools)
        return self.responses.pop(0)


class BrokenProvider:
    model = "broken"

    def respond(self, messages: list[dict], tools: list[dict]) -> dict:
        del messages, tools
        raise RuntimeError("model API unavailable")


class Allow:
    def approve(self, tool: Tool, args: dict) -> bool:
        del tool, args
        return True


def make_tool(*, fail: bool = False) -> Tool:
    def execute(args: dict) -> object:
        if fail:
            raise ValueError("tool exploded")
        return {"echo": args["value"]}

    return Tool(
        name="echo",
        definition={
            "type": "function",
            "function": {
                "name": "echo",
                "description": "echo",
                "parameters": {
                    "type": "object",
                    "properties": {"value": {"type": "string"}},
                    "required": ["value"],
                    "additionalProperties": False,
                },
            },
        },
        needs_approval=lambda _args: False,
        trust=lambda _args: "always",
        describe=lambda _args: "echo",
        execute=execute,
    )


def make_session(provider: Any, *, fail_tool: bool = False, max_steps: int = 5) -> Session:
    tool = make_tool(fail=fail_tool)
    return Session(
        provider=provider,
        registry={"echo": tool},
        permissions=Allow(),
        instructions="test instructions",
        max_steps=max_steps,
    )


def test_tool_call_result_is_sent_to_next_model_turn() -> None:
    provider = FakeProvider(
        [
            response(calls=[tool_call("echo", {"value": "hello"})]),
            response("done"),
        ]
    )
    session = make_session(provider)
    outcome = session.run("investigate")
    assert outcome.ok and outcome.text == "done"
    assert outcome.steps == 2
    assert outcome.tool_calls == 1
    second_turn = provider.seen_messages[1]
    assert second_turn[-1]["role"] == "tool"
    assert '"echo": "hello"' in second_turn[-1]["content"]


def test_tool_failure_is_an_observation_and_loop_can_continue() -> None:
    provider = FakeProvider(
        [response(calls=[tool_call("echo", {"value": "x"})]), response("recovered")]
    )
    outcome = make_session(provider, fail_tool=True).run("investigate")
    assert outcome.ok and outcome.text == "recovered"
    assert outcome.tool_errors == 1
    assert provider.seen_messages[1][-1]["content"].startswith("ERROR: tool exploded")


def test_invalid_tool_arguments_are_returned_as_error() -> None:
    provider = FakeProvider(
        [response(calls=[tool_call("echo", "not-json")]), response("handled")]
    )
    outcome = make_session(provider).run("investigate")
    assert outcome.ok
    assert outcome.tool_errors == 1
    assert "Invalid tool arguments" in provider.seen_messages[1][-1]["content"]


def test_step_limit_has_explicit_failure() -> None:
    looping = response(calls=[tool_call("echo", {"value": "again"})])
    outcome = make_session(FakeProvider([looping, looping]), max_steps=2).run("loop")
    assert not outcome.ok
    assert outcome.error == "Agent exceeded the maximum of 2 steps."
    assert outcome.steps == 2


def test_three_consecutive_identical_calls_stop_as_a_stalled_loop() -> None:
    looping = response(calls=[tool_call("echo", {"value": "again"})])
    outcome = make_session(
        FakeProvider([looping, looping, looping, response("unreachable")]),
        max_steps=5,
    ).run("loop")
    assert not outcome.ok
    assert outcome.error == "Agent repeated an identical tool call 3 consecutive times."
    assert outcome.steps == 3
    assert outcome.tool_calls == 2


def test_model_api_failure_does_not_look_successful() -> None:
    outcome = make_session(BrokenProvider()).run("investigate")
    assert not outcome.ok
    assert outcome.error_type == "RuntimeError"
    assert outcome.error == "RuntimeError: model API unavailable"


def test_near_limit_reminder_preserves_model_tool_choice_and_tool_results() -> None:
    provider = FakeProvider(
        [
            response(calls=[tool_call("echo", {"value": "first"})]),
            response(calls=[tool_call("echo", {"value": "second"})]),
            response("done"),
        ]
    )
    outcome = make_session(provider, max_steps=4).run("investigate")
    assert outcome.ok and outcome.text == "done"
    second_turn = provider.seen_messages[1]
    assert second_turn[-2]["role"] == "tool"
    assert second_turn[-1]["role"] == "user"
    assert "three model turns remaining" in second_turn[-1]["content"]
    assert provider.seen_messages[2][-1]["role"] == "tool"


def test_final_step_uses_prior_observations_without_exploration_tools() -> None:
    provider = FakeProvider(
        [response(calls=[tool_call("echo", {"value": "source"})]), response("final JSON")]
    )
    session = make_session(provider, max_steps=2)
    outcome = session.run("investigate", final_only_step=True)
    assert outcome.ok and outcome.text == "final JSON"
    assert provider.seen_tools[0] is not None
    assert provider.seen_tools[1] is None
    assert provider.seen_messages[1][-2]["role"] == "tool"
    assert provider.seen_messages[1][-1]["role"] == "user"


def test_final_only_phase_rejects_unrequested_tool_call() -> None:
    provider = FakeProvider([response(calls=[tool_call("echo", {"value": "no"})])])
    outcome = make_session(provider).run("finish", allow_tools=False)
    assert not outcome.ok
    assert outcome.error == "Model requested tools during the final-only phase."


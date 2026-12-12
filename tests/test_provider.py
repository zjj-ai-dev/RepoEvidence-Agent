from __future__ import annotations

from typing import Any

import pytest

from repoevidence.vendor.green_agent.llm import (
    ModelRequestBudgetExceeded,
    create_provider,
)


class FakeCompletions:
    def __init__(self) -> None:
        self.body: dict[str, Any] | None = None

    def create(self, **body: Any) -> dict[str, Any]:
        self.body = body
        return {"choices": [{"message": {"role": "assistant", "content": "done"}}]}


class FakeClient:
    def __init__(self) -> None:
        self.completions = FakeCompletions()
        self.chat = type("Chat", (), {"completions": self.completions})()


def test_openai_compatible_provider_sends_function_tools_and_auto_choice() -> None:
    client = FakeClient()
    provider = create_provider(
        api_key="test-only",
        base_url="https://example.invalid/v1",
        model="tool-model",
        client=client,
    )
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read",
                "description": "read",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
            },
        }
    ]
    provider.respond([{"role": "user", "content": "inspect"}], tools)

    assert client.completions.body == {
        "model": "tool-model",
        "messages": [{"role": "user", "content": "inspect"}],
        "tools": tools,
        "tool_choice": "auto",
    }


def test_provider_enforces_total_request_budget() -> None:
    provider = create_provider(
        api_key="test-only",
        base_url="https://example.invalid/v1",
        model="tool-model",
        client=FakeClient(),
        max_requests=1,
    )
    provider.respond([{"role": "user", "content": "first"}])
    with pytest.raises(ModelRequestBudgetExceeded):
        provider.respond([{"role": "user", "content": "second"}])

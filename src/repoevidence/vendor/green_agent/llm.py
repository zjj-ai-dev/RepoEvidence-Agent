"""Green-Agent OpenAI-compatible provider (MIT; selectively vendored)."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from typing import Any

RETRY_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 2.0
RETRY_STATUSES = frozenset({429, 503})
RETRY_MARKERS = ("UNAVAILABLE", "high demand")

Log = Callable[[str], None]
Sleep = Callable[[float], None]


class ConfigError(Exception):
    """A required model-provider setting is missing."""


class ModelRequestBudgetExceeded(RuntimeError):
    """Raised before a request that would exceed the configured provider budget."""


def status_of(error: BaseException) -> int | None:
    status = getattr(error, "status_code", None)
    return status if isinstance(status, int) else None


def is_retryable(error: BaseException) -> bool:
    if status_of(error) in RETRY_STATUSES:
        return True
    text = str(error)
    return any(marker in text for marker in RETRY_MARKERS)


def unique(values: Iterable[object]) -> list[str]:
    seen: list[str] = []
    for value in values:
        if isinstance(value, str) and value and value not in seen:
            seen.append(value)
    return seen


def require_setting(value: object, name: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if text:
        return text
    raise ConfigError(f"{name} is not set.")


def create_with_retry(
    client: Any,
    body: dict[str, Any],
    models: Sequence[str],
    log: Log,
    sleep: Sleep = time.sleep,
    before_request: Callable[[], None] | None = None,
) -> tuple[Any, str]:
    last_error: BaseException | None = None
    for index, model in enumerate(models):
        next_model = models[index + 1] if index + 1 < len(models) else None
        request = {**body, "model": model}
        for attempt in range(1, RETRY_ATTEMPTS + 1):
            try:
                if before_request is not None:
                    before_request()
                return client.chat.completions.create(**request), model
            except Exception as error:
                last_error = error
                if not is_retryable(error):
                    raise
                status = status_of(error) or 503
                last_attempt = attempt == RETRY_ATTEMPTS
                if next_model and (last_attempt or status == 503):
                    log(f"model busy ({status}); switching {model} -> {next_model}")
                    break
                if last_attempt:
                    raise
                wait = RETRY_DELAY_SECONDS * attempt
                log(f"model busy ({status}); retry in {wait:g}s")
                sleep(wait)
    if last_error is not None:
        raise last_error
    raise RuntimeError("Model request failed after retries.")


class Provider:
    def __init__(
        self,
        *,
        model: str,
        fallbacks: Sequence[str] = (),
        client: Any,
        log: Log = print,
        sleep: Sleep = time.sleep,
        max_requests: int = 64,
    ) -> None:
        if max_requests <= 0:
            raise ValueError("max_requests must be positive")
        self.model = model
        self.fallbacks = list(fallbacks)
        self._client = client
        self._log = log
        self._sleep = sleep
        self.max_requests = max_requests
        self.request_count = 0

    def _consume_request(self) -> None:
        if self.request_count >= self.max_requests:
            raise ModelRequestBudgetExceeded(
                f"Model request budget exhausted ({self.max_requests} requests)."
            )
        self.request_count += 1

    def respond(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
    ) -> Any:
        body: dict[str, Any] = {"messages": list(messages)}
        if tools:
            body["tools"] = list(tools)
            body["tool_choice"] = "auto"
        response, model = create_with_retry(
            self._client,
            body,
            unique([self.model, *self.fallbacks]),
            self._log,
            self._sleep,
            self._consume_request,
        )
        self.model = model
        return response


def create_provider(
    *,
    api_key: str,
    base_url: str,
    model: str,
    fallbacks: Sequence[str] = (),
    log: Log = print,
    client: Any | None = None,
    sleep: Sleep = time.sleep,
    timeout_seconds: float = 90.0,
    max_requests: int = 64,
) -> Provider:
    api_key = require_setting(api_key, "API key")
    base_url = require_setting(base_url, "Base URL")
    model = require_setting(model, "Model")
    if timeout_seconds <= 0 or timeout_seconds > 600:
        raise ConfigError("Request timeout must be greater than 0 and at most 600 seconds.")
    if client is None:
        from openai import OpenAI

        client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=0,
            timeout=timeout_seconds,
        )
    return Provider(
        model=model,
        fallbacks=unique(fallbacks),
        client=client,
        log=log,
        sleep=sleep,
        max_requests=max_requests,
    )

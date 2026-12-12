"""Execution controls shared by CLI and background Web investigations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from repoevidence.services.trace import EventSink


@dataclass(frozen=True)
class InvestigationExecutionContext:
    run_id: str | None = None
    stop_requested: Callable[[], bool] | None = None
    event_sink: EventSink | None = None

    def should_stop(self) -> bool:
        return bool(self.stop_requested and self.stop_requested())


class InvestigationCancelled(RuntimeError):
    """Internal signal used when cancellation is observed between phases."""


"""Validate OpenHands Agent Loop, tool calling, and event callbacks."""

import logging
import os
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from pydantic import SecretStr

from openhands.sdk import Agent, Conversation, LLM, Tool
from openhands.tools.task_tracker import TaskTrackerTool


def create_logger() -> logging.Logger:
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)

    logger = logging.getLogger("repoevidence.agent_spike")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s"
    )

    for handler in (
        logging.StreamHandler(),
        logging.FileHandler(log_dir / "agent_spike.log", encoding="utf-8"),
    ):
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    return logger


def main() -> None:
    model = os.getenv("LLM_MODEL")
    api_key = os.getenv("LLM_API_KEY")

    if not model or not api_key:
        raise RuntimeError(
            "Set LLM_MODEL and LLM_API_KEY before running."
        )

    logger = create_logger()
    run_id = uuid4().hex

    llm = LLM(
        model=model,
        api_key=SecretStr(api_key),
        base_url=os.getenv("LLM_BASE_URL") or None,
    )

    agent = Agent(
        llm=llm,
        tools=[Tool(name=TaskTrackerTool.name)],
    )

    event_types: list[str] = []

    def on_event(event: object) -> None:
        event_type = type(event).__name__
        event_types.append(event_type)

        logger.info(
            "run_id=%s event_type=%s",
            run_id,
            event_type,
        )

    started = time.monotonic()

    with tempfile.TemporaryDirectory(
        prefix="repoevidence-agent-"
    ) as workspace:
        conversation = Conversation(
            agent=agent,
            workspace=workspace,
            callbacks=[on_event],
            persistence_dir=None,
            max_iteration_per_run=6,
        )

        logger.info("run_id=%s status=started", run_id)

        try:
            conversation.send_message(
                "You are preparing an investigation of a GitHub Issue. "
                "Use the task tracker tool to record two tasks: "
                "(1) locate relevant functions, "
                "(2) inspect related tests. "
                "Then briefly summarize the plan and finish. "
                "Do not access or modify files."
            )

            conversation.run()

            logger.info(
                "run_id=%s status=%s elapsed_seconds=%.2f",
                run_id,
                conversation.state.execution_status,
                time.monotonic() - started,
            )

        except Exception:
            logger.exception(
                "run_id=%s status=failed",
                run_id,
            )
            raise

    logger.info(
        "run_id=%s observed_events=%s",
        run_id,
        event_types,
    )


if __name__ == "__main__":
    main()

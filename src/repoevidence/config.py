"""Environment-backed runtime configuration (secrets are never persisted)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_MODEL_TIMEOUT_SECONDS = 90.0
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def load_project_environment(project_root: Path | None = None) -> Path:
    """Load the project ``.env`` without replacing real environment variables."""

    root = (project_root or PROJECT_ROOT).resolve()
    env_path = root / ".env"
    load_dotenv(env_path, override=False)
    return env_path


@dataclass(frozen=True)
class Settings:
    api_key: str
    base_url: str
    model: str
    fallback_models: tuple[str, ...]
    request_timeout_seconds: float = DEFAULT_MODEL_TIMEOUT_SECONDS

    @classmethod
    def from_environment(
        cls,
        *,
        load_env_file: bool = True,
        project_root: Path | None = None,
    ) -> Settings:
        if load_env_file:
            load_project_environment(project_root)
        fallbacks = tuple(
            item.strip()
            for item in os.getenv("REPOEVIDENCE_FALLBACK_MODELS", "").split(",")
            if item.strip()
        )
        return cls(
            api_key=os.getenv("REPOEVIDENCE_API_KEY", ""),
            base_url=os.getenv("REPOEVIDENCE_BASE_URL", ""),
            model=os.getenv("REPOEVIDENCE_MODEL", ""),
            fallback_models=fallbacks,
            request_timeout_seconds=float(
                os.getenv(
                    "REPOEVIDENCE_REQUEST_TIMEOUT_SECONDS",
                    str(DEFAULT_MODEL_TIMEOUT_SECONDS),
                )
            ),
        )

    def validate(self) -> None:
        missing = []
        if not self.api_key:
            missing.append("REPOEVIDENCE_API_KEY")
        if not self.base_url:
            missing.append("REPOEVIDENCE_BASE_URL")
        if not self.model:
            missing.append("REPOEVIDENCE_MODEL")
        if missing:
            raise ValueError(f"Missing model configuration: {', '.join(missing)}")
        if self.request_timeout_seconds <= 0 or self.request_timeout_seconds > 600:
            raise ValueError(
                "REPOEVIDENCE_REQUEST_TIMEOUT_SECONDS must be greater than 0 and at most 600"
            )

from __future__ import annotations

import pytest

from repoevidence.bootstrap import RuntimePaths
from repoevidence.config import Settings


def test_settings_use_only_project_specific_model_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("REPOEVIDENCE_API_KEY", raising=False)
    monkeypatch.delenv("REPOEVIDENCE_BASE_URL", raising=False)
    monkeypatch.delenv("REPOEVIDENCE_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-used")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://must-not-be-used.invalid/v1")

    settings = Settings.from_environment(load_env_file=False)
    assert settings.api_key == ""
    assert settings.base_url == ""
    with pytest.raises(ValueError) as raised:
        settings.validate()
    message = str(raised.value)
    assert "REPOEVIDENCE_API_KEY" in message
    assert "REPOEVIDENCE_BASE_URL" in message
    assert "REPOEVIDENCE_MODEL" in message


def test_dotenv_does_not_override_process_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    (tmp_path / ".env").write_text(
        "REPOEVIDENCE_API_KEY=file-key\n"
        "REPOEVIDENCE_BASE_URL=https://file.invalid/v1\n"
        "REPOEVIDENCE_MODEL=file-model\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("REPOEVIDENCE_API_KEY", "process-key")
    monkeypatch.setenv("REPOEVIDENCE_BASE_URL", "https://process.invalid/v1")
    monkeypatch.setenv("REPOEVIDENCE_MODEL", "process-model")

    settings = Settings.from_environment(project_root=tmp_path)

    assert settings.api_key == "process-key"
    assert settings.base_url == "https://process.invalid/v1"
    assert settings.model == "process-model"


def test_runtime_paths_follow_container_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPOEVIDENCE_SNAPSHOTS_ROOT", "/data/snapshots")
    monkeypatch.setenv("REPOEVIDENCE_INDEX_CACHE_ROOT", "/data/indexes")
    monkeypatch.setenv("REPOEVIDENCE_MODEL_CACHE_ROOT", "/data/models")
    monkeypatch.setenv("REPOEVIDENCE_RESULTS_ROOT", "/data/results")

    paths = RuntimePaths.from_environment()

    assert paths.snapshots_root.as_posix() == "/data/snapshots"
    assert paths.index_cache_root.as_posix() == "/data/indexes"
    assert paths.model_cache_root.as_posix() == "/data/models"
    assert paths.results_root.as_posix() == "/data/results"

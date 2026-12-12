import pytest
from pydantic import ValidationError

from repoevidence.domain.models import RepositorySpec


def test_repository_spec_accepts_valid_http_url() -> None:
    spec = RepositorySpec(
        repository_url="https://github.com/pallets/flask.git",
    )

    assert spec.repository_url.host == "github.com"
    assert spec.revision is None


def test_repository_spec_rejects_invalid_url() -> None:
    with pytest.raises(ValidationError):
        RepositorySpec(
            repository_url="not-a-valid-url",
        )
from __future__ import annotations

from repoevidence.domain.investigation import EvidenceCitation
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.evidence_validator import EvidenceValidator
from repoevidence.services.manifest_workspace import ManifestWorkspace


def _valid_citation(workspace: ManifestWorkspace) -> EvidenceCitation:
    symbol = PythonAstService(workspace).read_symbol("src/sample.py", "Loader.load")
    return EvidenceCitation(
        path="src/sample.py",
        start_line=symbol["start_line"],
        end_line=symbol["end_line"],
        symbol="Loader.load",
        claim="Loader.load returns the loaded marker.",
        quoted_code=symbol["source"],
    )


def test_valid_evidence_is_bound_to_snapshot(manifest_workspace: ManifestWorkspace) -> None:
    result = EvidenceValidator(manifest_workspace).validate(
        _valid_citation(manifest_workspace)
    )
    assert result.valid is True
    assert result.snapshot_id == "snapshot-fixture"
    assert result.normalized_quoted_code == result.citation.quoted_code


def test_mismatched_quote_is_rejected(manifest_workspace: ManifestWorkspace) -> None:
    citation = _valid_citation(manifest_workspace).model_copy(
        update={"quoted_code": "return 'invented'"}
    )
    result = EvidenceValidator(manifest_workspace).validate(citation)
    assert result.valid is False
    assert "does not exactly match" in result.reasons[0]


def test_bad_path_range_and_symbol_are_rejected(
    manifest_workspace: ManifestWorkspace,
) -> None:
    validator = EvidenceValidator(manifest_workspace)
    missing = validator.validate(
        EvidenceCitation(
            path="secret.txt",
            start_line=1,
            end_line=1,
            claim="invented",
            quoted_code="x",
        )
    )
    assert not missing.valid
    assert "not authorized" in missing.reasons[0]

    wrong_symbol = _valid_citation(manifest_workspace).model_copy(
        update={"symbol": "DoesNotExist"}
    )
    result = validator.validate(wrong_symbol)
    assert not result.valid
    assert any("does not exist" in reason for reason in result.reasons)


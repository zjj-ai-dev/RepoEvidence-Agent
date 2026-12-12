"""Validate model-proposed source citations without consulting an LLM."""

from __future__ import annotations

from repoevidence.domain.investigation import EvidenceCitation, EvidenceValidation
from repoevidence.services.ast_service import PythonAstService
from repoevidence.services.manifest_workspace import ManifestWorkspace, WorkspaceAccessError

MAX_EVIDENCE_LINES = 200


class EvidenceValidator:
    def __init__(
        self,
        workspace: ManifestWorkspace,
        ast_service: PythonAstService | None = None,
    ) -> None:
        self.workspace = workspace
        self.ast_service = ast_service or PythonAstService(workspace)

    def validate(self, citation: EvidenceCitation) -> EvidenceValidation:
        reasons: list[str] = []
        actual: str | None = None
        normalized_path = citation.path

        if citation.end_line < citation.start_line:
            reasons.append("end_line precedes start_line")
        elif citation.end_line - citation.start_line + 1 > MAX_EVIDENCE_LINES:
            reasons.append(f"citation exceeds the {MAX_EVIDENCE_LINES}-line limit")

        try:
            normalized_path, source = self.workspace.read_text(citation.path)
        except WorkspaceAccessError as error:
            reasons.append(str(error))
            source = ""

        if source and not reasons:
            lines = source.splitlines()
            if citation.start_line > len(lines) or citation.end_line > len(lines):
                reasons.append(f"line range is outside file bounds (1..{len(lines)})")
            else:
                actual = "\n".join(lines[citation.start_line - 1 : citation.end_line])
                proposed = citation.quoted_code.replace("\r\n", "\n").rstrip("\n")
                if proposed != actual:
                    reasons.append("quoted_code does not exactly match the snapshot lines")

        if citation.symbol and source:
            parsed = self.ast_service.symbols_in_file(normalized_path)
            if parsed.error:
                reasons.append(f"cannot verify symbol: {parsed.error}")
            else:
                exact = [
                    item
                    for item in parsed.symbols
                    if item.qualified_name == citation.symbol or item.symbol == citation.symbol
                ]
                overlapping = [
                    item
                    for item in exact
                    if item.start_line <= citation.end_line
                    and item.end_line >= citation.start_line
                ]
                if not exact:
                    reasons.append(f"symbol does not exist in file: {citation.symbol}")
                elif not overlapping:
                    reasons.append("citation line range does not overlap the declared symbol")

        normalized_citation = citation.model_copy(update={"path": normalized_path})
        valid = not reasons
        return EvidenceValidation(
            citation=normalized_citation,
            valid=valid,
            reasons=reasons,
            snapshot_id=self.workspace.snapshot.snapshot_id,
            resolved_commit_sha=self.workspace.snapshot.resolved_commit_sha,
            normalized_quoted_code=actual if valid else None,
            quote_source="model",
        )

    def validate_all(self, citations: list[EvidenceCitation]) -> list[EvidenceValidation]:
        return [self.validate(citation) for citation in citations]


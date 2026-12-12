from repoevidence.domain.investigation import IssueDetails
from repoevidence.services.baseline import select_keyword, single_keyword_search
from repoevidence.services.manifest_workspace import ManifestWorkspace


def test_baseline_selects_code_token_and_returns_real_hits(
    manifest_workspace: ManifestWorkspace,
) -> None:
    issue = IssueDetails(title="Loader problem", body="Calling `duplicate` returns wrong data")
    assert select_keyword(issue) == "duplicate"
    result = single_keyword_search(issue, manifest_workspace)
    assert result["keyword"] == "duplicate"
    assert {hit["line"] for hit in result["hits"]} == {1, 12}


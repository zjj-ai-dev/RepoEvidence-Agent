import { fireEvent, render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { EvidenceValidation, InvestigationReport } from "./api/client";
import { ReportPanel } from "./ReportPanel";

function evidence(symbol: string, start: number, end: number): EvidenceValidation {
  return {
    valid: true,
    reasons: [],
    snapshot_id: "snapshot-1",
    resolved_commit_sha: "a".repeat(40),
    quote_source: "model",
    normalized_quoted_code: "source",
    citation: {
      path: "src/module.py",
      symbol,
      start_line: start,
      end_line: end,
      claim: "A source-backed claim.",
      quoted_code: "source",
    },
  };
}

function report(
  relevantFiles: Array<{ path: string; symbol: string; reason: string }>,
  verifiedEvidence: EvidenceValidation[],
  rejectedEvidence: EvidenceValidation[] = [],
): InvestigationReport {
  return {
    run_id: "run-1",
    created_at: "2026-12-12T00:00:00Z",
    issue: { title: "Issue", body: "Body", url: null },
    repository_url: "https://github.com/example/repo.git",
    requested_revision: "a".repeat(40),
    resolved_commit_sha: "a".repeat(40),
    snapshot_id: "snapshot-1",
    execution_mode: "online_model",
    model: "model",
    status: "completed",
    summary: "Summary",
    relevant_files: relevantFiles,
    verified_evidence: verifiedEvidence,
    rejected_evidence: rejectedEvidence,
    findings_supported_by_evidence: [],
    unverified_root_cause_hypotheses: [],
    missing_information: [],
    suggested_verification_steps: [],
    metrics: {
      agent_steps: 2,
      model_calls: 2,
      tool_calls: 1,
      tool_errors: 0,
      elapsed_seconds: 1,
      token_usage: null,
    },
  } as InvestigationReport;
}

function renderReport(value: InvestigationReport, onEvidence = vi.fn()) {
  const result = render(
    <ReportPanel
      run={null}
      attempt={null}
      report={value}
      isPreviousReport={false}
      source={null}
      activeEvidenceKey={null}
      sourceLoading={false}
      onEvidence={onEvidence}
    />,
  );
  return { ...result, onEvidence };
}

describe("ReportPanel related-file evidence links", () => {
  it("matches evidence by path and qualified symbol, without inventing unmatched line ranges", () => {
    const dateTime = evidence("DateTime._bind_to_schema", 1113, 1119);
    const list = evidence("List._bind_to_schema", 633, 639);
    const rejected = evidence("Rejected.handle", 90, 95);
    const { container, onEvidence } = renderReport(report([
      { path: "src/module.py", symbol: "DateTime._bind_to_schema", reason: "DateTime" },
      { path: "src/module.py", symbol: "List._bind_to_schema", reason: "List" },
      { path: "src/module.py", symbol: "Missing.handle", reason: "No citation" },
      { path: "src/module.py", symbol: "Rejected.handle", reason: "Rejected citation only" },
    ], [dateTime, list], [rejected]));

    const rows = [...container.querySelectorAll<HTMLElement>(".file-row")];
    expect(rows).toHaveLength(4);
    expect(rows[0].textContent).toContain("L1113–1119");
    expect(rows[1].textContent).toContain("L633–639");
    expect(rows[2].textContent).not.toMatch(/L\d+–\d+/);
    expect(rows[3].textContent).not.toMatch(/L\d+–\d+/);
    expect(rows[0].tagName).toBe("BUTTON");
    expect(rows[1].tagName).toBe("BUTTON");
    expect(rows[2].tagName).toBe("DIV");
    expect(rows[3].tagName).toBe("DIV");

    fireEvent.click(rows[0]);
    fireEvent.click(rows[1]);
    expect(onEvidence).toHaveBeenNthCalledWith(1, dateTime);
    expect(onEvidence).toHaveBeenNthCalledWith(2, list);
  });

  it("offers separate range actions when one symbol has multiple verified citations", () => {
    const first = evidence("Engine.run", 10, 12);
    const second = evidence("Engine.run", 30, 33);
    const { container, onEvidence } = renderReport(report([
      { path: "src/module.py", symbol: "Engine.run", reason: "Multiple evidence spans" },
    ], [first, second]));

    const row = container.querySelector(".file-row--multiple");
    expect(row?.textContent).toContain("L10–12");
    expect(row?.textContent).toContain("L30–33");
    const rangeButtons = row?.querySelectorAll("button") ?? [];
    expect(rangeButtons).toHaveLength(2);
    fireEvent.click(rangeButtons[1]);
    expect(onEvidence).toHaveBeenCalledWith(second);
  });

  it("uses path-only matching for a legacy row only when its citation is unambiguous", () => {
    const only = evidence("Legacy.run", 7, 9);
    const { container } = renderReport(report([
      { path: "src/module.py", symbol: "", reason: "Legacy row" },
    ], [only]));
    expect(container.querySelector(".file-row")?.textContent).toContain("L7–9");
  });
});

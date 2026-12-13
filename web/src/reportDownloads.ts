import type { InvestigationReport } from "./api/client";
import { api } from "./api/client";

export function reportFilename(report: InvestigationReport, format: "md" | "json"): string {
  const repository = new URL(report.repository_url).pathname.split("/").filter(Boolean).at(-1)?.replace(/\.git$/i, "") ?? "repository";
  const issueNumber = report.issue.url?.match(/\/issues\/(\d+)(?:\/|$)/)?.[1];
  const slug = repository.toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "") || "repository";
  const runId = report.run_id.replace(/[^a-zA-Z0-9-]/g, "-");
  return `${slug}-${issueNumber ? `issue-${issueNumber}` : "investigation"}-${runId}-report.${format}`;
}

export function downloadReport(report: InvestigationReport, format: "md" | "json"): void {
  const link = document.createElement("a");
  link.href = format === "md" ? api.reportMarkdownUrl(report.run_id) : api.reportJsonDownloadUrl(report.run_id);
  link.download = reportFilename(report, format);
  document.body.append(link);
  link.click();
  link.remove();
}

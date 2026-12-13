import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { InvestigationReport, WorkspaceInvestigation } from "./api/client";
import App from "./App";

class MockEventSource {
  static instances: MockEventSource[] = [];
  closed = false;
  constructor(_url: string) { MockEventSource.instances.push(this); }
  addEventListener() {}
  close() { this.closed = true; }
}

type FakeRecord = WorkspaceInvestigation;
function makeWorkspace(id = "workspace-1", name = "marshmallow") {
  return { id, name, repository_url: "https://github.com/example/repo.git", created_at: "2026-12-12T00:00:00Z", updated_at: "2026-12-12T00:00:00Z", investigation_count: 1, origin: "legacy" as const };
}
function makeRecord(id: string, name: string, commit = "a".repeat(40)): WorkspaceInvestigation {
  return {
    run_id: id, investigation_id: `record-${id}`, latest_attempt_run_id: id, current_report_run_id: null,
    name, workspace_id: "workspace-1", name_updated_at: "2026-12-12T00:00:00Z", parameters_source: "exact",
    state: "succeeded" as const, phase: "finished" as const, created_at: "2026-12-12T00:00:00Z", updated_at: "2026-12-12T00:01:01Z",
    started_at: "2026-12-12T00:00:01Z", finished_at: "2026-12-12T00:01:01Z", repository_url: "https://github.com/example/repo.git", commit,
    issue_kind: "text" as const, issue_reference: name, outcome: "insufficient_evidence" as const, end_reason: "insufficient_evidence",
    error: null, last_sequence: 0, report_available: false,
  };
}
const jsonResponse = (body: unknown, status = 200) => ({ ok: status < 400, status, statusText: status === 404 ? "Not Found" : "OK", json: async () => body });

function mockApi(spaces = [makeWorkspace()], initial: FakeRecord[] = [makeRecord("run-a", "Issue A")], reports: Record<string, InvestigationReport> = {}) {
  const calls: Array<{ url: string; method: string; body: any }> = [];
  const runs = [...initial];
  const workspaces = [...spaces];
  const requestFor = (item: FakeRecord) => ({ commit: item.commit, issue: { kind: "text", title: item.issue_reference, body: "Issue body" }, max_steps: 12, format_retries: 1, max_model_requests: 16, rerank: false });
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input); const method = init?.method ?? "GET"; const body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({ url, method, body });
    if (url.endsWith("/workspaces") && method === "GET") return jsonResponse({ items: workspaces });
    if (url.endsWith("/workspaces") && method === "POST") {
      const created = makeWorkspace("workspace-new", body.name || "repo"); created.repository_url = body.repository_url;
      workspaces.unshift(created); return jsonResponse(created, 201);
    }
    const wsMatch = url.match(/\/workspaces\/([^/]+)$/);
    if (wsMatch && method === "PATCH") { const current = workspaces.find((item) => item.id === wsMatch[1]); if (current) current.name = body.name; return jsonResponse(current); }
    if (wsMatch && method === "DELETE") return jsonResponse({ deleted: true, message: "deleted" });
    const recordList = url.match(/\/workspaces\/([^/]+)\/investigations$/);
    if (recordList && method === "GET") return jsonResponse({ items: runs.filter((item) => item.workspace_id === recordList[1]) });
    if (recordList && method === "POST") {
      const item = makeRecord("run-new", body.issue?.title ?? "New issue", body.commit); item.investigation_id = "record-new"; item.workspace_id = recordList[1]; item.issue_reference = body.issue?.title ?? "New issue"; item.state = "queued"; item.outcome = null; item.report_available = false;
      runs.unshift(item); const workspace = workspaces.find((value) => value.id === recordList[1]); if (workspace) workspace.investigation_count += 1;
      return jsonResponse({ run_id: item.run_id, investigation_id: item.investigation_id, state: "queued", status_url: "", events_url: "" }, 202);
    }
    const recordParams = url.match(/\/workspaces\/([^/]+)\/investigations\/([^/]+)\/parameters$/);
    if (recordParams) { const item = runs.find((entry) => entry.investigation_id === recordParams[2]); if (!item) return jsonResponse({ detail: "Not Found" }, 404); return jsonResponse({ run_id: item.run_id, investigation_id: item.investigation_id, workspace_id: item.workspace_id, name: item.name, parameters_source: item.parameters_source, parameters: requestFor(item) }); }
    const recordDetail = url.match(/\/workspaces\/([^/]+)\/investigations\/([^/]+)$/);
    if (recordDetail && method === "GET") return jsonResponse(runs.find((entry) => entry.investigation_id === recordDetail[2]) ?? { detail: "Not Found" }, runs.some((entry) => entry.investigation_id === recordDetail[2]) ? 200 : 404);
    const rerun = url.match(/\/workspaces\/([^/]+)\/investigations\/([^/]+)\/reruns$/);
    if (rerun && method === "POST") {
      const item = runs.find((entry) => entry.investigation_id === rerun[2]); if (!item) return jsonResponse({ detail: "Not Found" }, 404);
      const runId = `attempt-${calls.length}`; const next = { ...item, run_id: runId, latest_attempt_run_id: runId, commit: body.commit, issue_reference: body.issue?.title ?? "Changed issue", issue_kind: body.issue?.kind ?? "text", state: "queued" as const, outcome: null, report_available: !!item.current_report_run_id };
      Object.assign(item, next); return jsonResponse({ run_id: runId, investigation_id: item.investigation_id, state: "queued", status_url: "", events_url: "" }, 202);
    }
    const runPatch = url.match(/\/investigations\/([^/]+)$/);
    if (runPatch && method === "PATCH") { const item = runs.find((entry) => entry.investigation_id === runPatch[1] || entry.run_id === runPatch[1]); if (item) item.name = body.name; return jsonResponse(item); }
    if (runPatch && method === "DELETE") { const index = runs.findIndex((entry) => entry.investigation_id === runPatch[1] || entry.run_id === runPatch[1]); if (index >= 0) runs.splice(index, 1); return jsonResponse({ deleted: true, message: "deleted" }); }
    if (url.includes("/parameters")) { const id = url.split("/").at(-2) ?? ""; const item = runs.find((entry) => entry.run_id === id) ?? initial[0]; return jsonResponse({ run_id: id, workspace_id: item.workspace_id, name: item.name, parameters_source: item.parameters_source, parameters: requestFor(item) }); }
    if (url.endsWith("/report")) {
      const report = reports[url.split("/").at(-2) ?? ""];
      return report ? jsonResponse(report) : jsonResponse({ detail: "Not Found" }, 404);
    }
    if (url.includes("/events")) return new Response(": heartbeat\n\n", { status: 200, headers: { "Content-Type": "text/event-stream" } });
    const id = url.split("/").at(-1) ?? "";
    const item = runs.find((entry) => entry.run_id === id);
    return item ? jsonResponse(item) : jsonResponse({ run_id: id, state: reports[id] ? "succeeded" : "queued", phase: reports[id] ? "finished" : "accepted", report_available: !!reports[id] }, 200);
  }));
  return { calls, runs, workspaces };
}

beforeEach(() => { MockEventSource.instances = []; vi.stubGlobal("EventSource", MockEventSource); });
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); window.history.replaceState(null, "", "/"); });

describe("工作区调查管理", () => {
  function reportFor(runId: string, repository: string, title: string): InvestigationReport {
    return {
      run_id: runId, created_at: "2026-12-12T00:00:00Z", repository_url: repository, requested_revision: "a".repeat(40), execution_mode: "online_model", issue: { title, body: "Issue body", url: `https://github.com/example/${repository.includes("pydicom") ? "pydicom" : "marshmallow"}/issues/1357` },
      summary: `${title} 的结论`, status: "completed", resolved_commit_sha: "a".repeat(40),
      metrics: { elapsed_seconds: 1, model_calls: 2, tool_calls: 1, agent_steps: 2, tool_errors: 0 },
      verified_evidence: [], rejected_evidence: [], relevant_files: [], findings_supported_by_evidence: [], unverified_root_cause_hypotheses: [], missing_information: [], suggested_verification_steps: [],
    } as InvestigationReport;
  }

  it("跨工作区切换时下载始终使用右侧报告的 Run ID", async () => {
    const a = makeRecord("run-marshmallow", "Marshmallow issue"); a.current_report_run_id = a.run_id; a.report_available = true;
    const b = makeRecord("run-pydicom", "Pydicom issue"); b.investigation_id = "record-pydicom"; b.workspace_id = "workspace-2"; b.current_report_run_id = b.run_id; b.report_available = true;
    const spaces = [makeWorkspace("workspace-1", "marshmallow"), makeWorkspace("workspace-2", "pydicom")];
    const reports = { "run-marshmallow": reportFor(a.run_id, "https://github.com/example/marshmallow.git", "Marshmallow issue"), "run-pydicom": reportFor(b.run_id, "https://github.com/example/pydicom.git", "Pydicom issue") };
    mockApi(spaces, [a, b], reports); render(<App />);
    await waitFor(() => expect(screen.getByText("Marshmallow issue 的结论")).toBeDefined());
    fireEvent.click(screen.getByRole("button", { name: /pydicom/ }));
    await waitFor(() => expect(screen.getByText("Pydicom issue 的结论")).toBeDefined());
    const md = screen.getByRole("link", { name: "下载 MD" }) as HTMLAnchorElement;
    const json = screen.getByRole("link", { name: "下载 JSON" }) as HTMLAnchorElement;
    expect(md.href).toContain("/run-pydicom/report.md");
    expect(json.href).toContain("/run-pydicom/report.json");
    expect(md.download).toContain("pydicom-issue-1357-run-pydicom-report.md");
    expect(screen.queryByText("Marshmallow issue 的结论")).toBeNull();
  });

  it("重新调查失败时保留旧报告并从旧 Run 下载", async () => {
    const item = makeRecord("attempt-failed", "Failed rerun");
    item.current_report_run_id = "run-success"; item.report_available = true; item.state = "failed"; item.outcome = "model_error";
    const old = reportFor("run-success", "https://github.com/example/marshmallow.git", "Earlier success");
    mockApi([makeWorkspace()], [item], { "run-success": old }); render(<App />);
    await waitFor(() => expect(screen.getByText("Earlier success 的结论")).toBeDefined());
    expect(screen.getByText(/本次重新调查失败/)).toBeDefined();
    expect((screen.getByRole("link", { name: "下载 MD" }) as HTMLAnchorElement).href).toContain("/run-success/report.md");
    expect((screen.getByRole("link", { name: "下载 JSON" }) as HTMLAnchorElement).href).toContain("/run-success/report.json");
  });
  it("展示空状态并允许创建工作区的自定义弹窗", async () => {
    const mock = mockApi([], []); render(<App />);
    expect(await screen.findByText("暂无工作区。新建一个仓库工作区即可开始调查。")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: /新建/ }));
    const dialog = screen.getByRole("dialog", { name: "新建工作区" });
    fireEvent.change(within(dialog).getByLabelText(/GitHub 仓库 URL/) as HTMLInputElement, { target: { value: "https://github.com/acme/engine.git" } });
    expect((within(dialog).getByLabelText("工作区名称") as HTMLInputElement).value).toBe("engine");
    fireEvent.click(within(dialog).getByRole("button", { name: "创建工作区" }));
    await waitFor(() => expect(mock.calls.some((call) => call.method === "POST" && call.url.endsWith("/workspaces"))).toBe(true));
    expect(await screen.findByDisplayValue("https://github.com/acme/engine.git")).toBeDefined();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("按稳定调查记录显示历史，并保持两个面板可独立折叠", async () => {
    mockApi(); render(<App />);
    expect(await screen.findByText("Issue A")).toBeDefined();
    await waitFor(() => expect(screen.getByDisplayValue("a".repeat(40))).toBeDefined());
    fireEvent.click(screen.getByRole("button", { name: "收起当前调查栏" }));
    expect(localStorage.getItem("repoevidence.investigation-panel-collapsed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "展开当前调查" }));
    fireEvent.click(screen.getByRole("button", { name: "收起工作区" }));
    expect(localStorage.getItem("repoevidence.workspace-sidebar-collapsed")).toBe("true");
  });

  it("重新调查使用新 Run 但不增加可见记录，并允许修改 Issue 与 Commit", async () => {
    const mock = mockApi(); render(<App />);
    await screen.findByText("Issue A");
    await waitFor(() => expect((screen.getByLabelText("固定 Commit SHA") as HTMLInputElement).value).toBe("a".repeat(40)));
    fireEvent.change(screen.getByLabelText("固定 Commit SHA"), { target: { value: "b".repeat(40) } });
    fireEvent.change(screen.getByLabelText("检索模式"), { target: { value: "hybrid" } });
    fireEvent.click(screen.getByLabelText("启用初始代码召回"));
    fireEvent.click(screen.getByLabelText("启用可选 Rerank"));
    fireEvent.click(screen.getByRole("button", { name: "重新调查" }));
    const dialog = screen.getByRole("dialog", { name: "确认重新调查" });
    expect(within(dialog).getByText(/成功后更新当前调查结果，不新增调查记录/)).toBeDefined();
    fireEvent.click(within(dialog).getByRole("button", { name: "确认重新调查" }));
    await waitFor(() => expect(mock.calls.some((call) => call.url.endsWith("/reruns") && call.body?.commit === "b".repeat(40) && call.body?.retrieval_mode === "hybrid" && call.body?.initial_retrieval === true && call.body?.rerank === true)).toBe(true));
    expect(mock.runs).toHaveLength(1);
    expect(mock.runs[0].investigation_id).toBe("record-run-a");
    expect(mock.runs[0].name).toBe("Issue A");
    expect(screen.getAllByText("Issue A").length).toBeGreaterThan(0);
  });

  it("另存为新调查会创建独立记录", async () => {
    const mock = mockApi(); render(<App />);
    await screen.findByText("Issue A");
    await waitFor(() => expect((screen.getByLabelText("固定 Commit SHA") as HTMLInputElement).value).toBe("a".repeat(40)));
    fireEvent.change(screen.getByLabelText("固定 Commit SHA"), { target: { value: "c".repeat(40) } });
    fireEvent.click(screen.getByRole("button", { name: "另存为新调查" }));
    await waitFor(() => expect(mock.calls.some((call) => call.method === "POST" && call.url.endsWith("/investigations") && call.body?.commit === "c".repeat(40))).toBe(true));
    expect(mock.runs).toHaveLength(2);
  });

  it("通过统一确认弹窗软删除调查，不调用浏览器原生确认", async () => {
    const mock = mockApi(); render(<App />);
    await screen.findByText("Issue A");
    fireEvent.click(screen.getByLabelText("Issue A 调查菜单"));
    const menu = screen.getByLabelText("Issue A 调查菜单").closest("details")!;
    fireEvent.click(within(menu).getByRole("button", { name: "删除调查" }));
    const dialog = screen.getByRole("dialog", { name: "删除调查" });
    fireEvent.click(within(dialog).getByRole("button", { name: "确认删除" }));
    await waitFor(() => expect(mock.calls.some((call) => call.method === "DELETE" && call.url.endsWith("record-run-a"))).toBe(true));
    expect(screen.queryByText("Issue A")).toBeNull();
  });
});

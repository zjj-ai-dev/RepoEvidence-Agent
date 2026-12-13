import type { components } from "./schema";

export type CreateInvestigationRequest = components["schemas"]["CreateInvestigationRequest"];
export type CreateInvestigationResponse = components["schemas"]["CreateInvestigationResponse"];
export type InvestigationRun = components["schemas"]["InvestigationRun"];
export type InvestigationReport = components["schemas"]["InvestigationReport"];
export type EvidenceValidation = components["schemas"]["EvidenceValidation"];
export type SourceResponse = components["schemas"]["SourceResponse"];
export type Workspace = components["schemas"]["Workspace"];
export type WorkspaceInvestigation = components["schemas"]["WorkspaceInvestigation"];
export type WorkspaceInvestigationRequest = components["schemas"]["WorkspaceInvestigationRequest"];
export type InvestigationParameters = components["schemas"]["InvestigationParameters"];

export type TraceEvent = {
  sequence: number;
  run_id: string;
  timestamp: string;
  step: number;
  event_type: string;
  tool_name?: string | null;
  arguments_summary?: Record<string, string> | null;
  result_status?: string | null;
  duration_ms?: number | null;
  error_type?: string | null;
  message?: string;
};

const API = "/api/v1";

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    ...init,
    headers: { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }));
    const detail = Array.isArray(body.detail)
      ? body.detail.map((item: { msg?: string }) => item.msg ?? "Invalid input").join("; ")
      : body.detail;
    throw new Error(detail ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

export const api = {
  create: (payload: CreateInvestigationRequest) =>
    requestJson<CreateInvestigationResponse>(`${API}/investigations`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  list: async () =>
    (await requestJson<{ items: InvestigationRun[] }>(`${API}/investigations`)).items,
  workspaces: async () =>
    (await requestJson<{ items: Workspace[] }>(`${API}/workspaces`)).items,
  createWorkspace: (payload: { name?: string; repository_url: string }) =>
    requestJson<Workspace>(`${API}/workspaces`, { method: "POST", body: JSON.stringify(payload) }),
  renameWorkspace: (workspaceId: string, name: string) =>
    requestJson<Workspace>(`${API}/workspaces/${workspaceId}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  deleteWorkspace: (workspaceId: string) =>
    requestJson<{ deleted: boolean; message: string }>(`${API}/workspaces/${workspaceId}`, { method: "DELETE" }),
  workspaceInvestigations: async (workspaceId: string) =>
    (await requestJson<{ items: WorkspaceInvestigation[] }>(`${API}/workspaces/${workspaceId}/investigations`)).items,
  workspaceInvestigation: (workspaceId: string, investigationId: string) =>
    requestJson<WorkspaceInvestigation>(`${API}/workspaces/${workspaceId}/investigations/${investigationId}`),
  workspaceParameters: (workspaceId: string, investigationId: string) =>
    requestJson<InvestigationParameters>(`${API}/workspaces/${workspaceId}/investigations/${investigationId}/parameters`),
  createWorkspaceInvestigation: (workspaceId: string, payload: WorkspaceInvestigationRequest) =>
    requestJson<CreateInvestigationResponse>(`${API}/workspaces/${workspaceId}/investigations`, { method: "POST", body: JSON.stringify(payload) }),
  rerunWorkspaceInvestigation: (workspaceId: string, investigationId: string, payload: WorkspaceInvestigationRequest) =>
    requestJson<CreateInvestigationResponse>(`${API}/workspaces/${workspaceId}/investigations/${investigationId}/reruns`, { method: "POST", body: JSON.stringify(payload) }),
  renameInvestigation: (runId: string, name: string) =>
    requestJson<WorkspaceInvestigation>(`${API}/investigations/${runId}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  deleteInvestigation: (runId: string) =>
    requestJson<{ deleted: boolean; message: string }>(`${API}/investigations/${runId}`, { method: "DELETE" }),
  parameters: (runId: string) =>
    requestJson<InvestigationParameters>(`${API}/investigations/${runId}/parameters`),
  run: (runId: string) => requestJson<InvestigationRun>(`${API}/investigations/${runId}`),
  report: (runId: string) =>
    requestJson<InvestigationReport>(`${API}/investigations/${runId}/report`),
  cancel: (runId: string) =>
    requestJson<{ run_id: string; state: string }>(`${API}/investigations/${runId}/cancel`, {
      method: "POST",
    }),
  source: (runId: string, path: string, start: number, end: number) => {
    const query = new URLSearchParams({
      path,
      start_line: String(start),
      end_line: String(end),
    });
    return requestJson<SourceResponse>(`${API}/investigations/${runId}/source?${query}`);
  },
  eventsUrl: (runId: string, after = 0) =>
    `${API}/investigations/${runId}/events?after=${after}`,
  reportJsonUrl: (runId: string) => `${API}/investigations/${runId}/report`,
  reportJsonDownloadUrl: (runId: string) => `${API}/investigations/${runId}/report.json`,
  reportMarkdownUrl: (runId: string) => `${API}/investigations/${runId}/report.md`,
};

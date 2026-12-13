import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { EvidenceValidation, InvestigationParameters, InvestigationReport, InvestigationRun, SourceResponse, TraceEvent, Workspace, WorkspaceInvestigation, WorkspaceInvestigationRequest } from "./api/client";
import { api } from "./api/client";
import { AgentTimeline } from "./AgentTimeline";
import { ReportPanel } from "./ReportPanel";
import { Icon } from "./Icon";
import { BrandLogo } from "./BrandLogo";
import { ManagementModal } from "./ManagementModal";
import type { ManagementModalState, ModalValue } from "./ManagementModal";
import { WorkspaceSidebar } from "./WorkspaceSidebar";
import { mergeTraceEvents } from "./events";
import { downloadReport } from "./reportDownloads";
import "./styles.css";

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);
const PREF_SIDEBAR = "repoevidence.workspace-sidebar-collapsed";
const PREF_FORM = "repoevidence.investigation-panel-collapsed";
const PREF_WORKSPACE = "repoevidence.current-workspace";
const PREF_RUN = "repoevidence.active-run";
type Draft = Omit<WorkspaceInvestigationRequest, "name">;

function readableError(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  if (/Failed to fetch|NetworkError|Load failed/i.test(message)) return "无法连接本地服务，请检查 Docker 容器状态。";
  if (/404|Not Found/i.test(message)) return "工作区或调查记录不存在，或已从历史列表中删除。";
  if (/queue|429|capacity|busy/i.test(message)) return "当前调查队列已满，请稍后重试。";
  if (/409|active|运行中/i.test(message)) return "当前操作暂不可用：" + message;
  if (/422|invalid|validation/i.test(message)) return "输入未通过校验：" + message;
  return "操作失败：" + message;
}

const freshDraft = (): Draft => ({
  commit: "", issue: { kind: "url", url: "" }, max_steps: 12,
  format_retries: 1, max_model_requests: 16, rerank: false,
  retrieval_mode: "bm25", initial_retrieval: false,
});

function InvestigationForm({ workspace, record, active, busy, seed, seedKey, legacyParameters, collapsed, onToggle, onStartNew, onRequestRerun, onSaveAsNew, onDraftChange }: {
  workspace: Workspace | null;
  record: WorkspaceInvestigation | null;
  active: boolean;
  busy: boolean;
  seed: Draft;
  seedKey: number;
  legacyParameters: boolean;
  collapsed: boolean;
  onToggle: () => void;
  onStartNew: (request: Draft) => Promise<void>;
  onRequestRerun: (request: Draft) => void;
  onSaveAsNew: (request: Draft) => Promise<void>;
  onDraftChange: (request: Draft) => void;
}) {
  const [commit, setCommit] = useState(seed.commit);
  const [issueMode, setIssueMode] = useState<"url" | "text">(seed.issue.kind);
  const [issueUrl, setIssueUrl] = useState(seed.issue.kind === "url" ? seed.issue.url : "");
  const [issueTitle, setIssueTitle] = useState(seed.issue.kind === "text" ? seed.issue.title : "");
  const [issueText, setIssueText] = useState(seed.issue.kind === "text" ? seed.issue.body : "");
  const [maxSteps, setMaxSteps] = useState(seed.max_steps);
  const [formatRetries, setFormatRetries] = useState(seed.format_retries);
  const [maxModelRequests, setMaxModelRequests] = useState(seed.max_model_requests);
  const [rerank, setRerank] = useState(seed.rerank);
  const [retrievalMode, setRetrievalMode] = useState(seed.retrieval_mode ?? "bm25");
  const [initialRetrieval, setInitialRetrieval] = useState(seed.initial_retrieval ?? false);
  useEffect(() => {
    setCommit(seed.commit); setIssueMode(seed.issue.kind);
    setIssueUrl(seed.issue.kind === "url" ? seed.issue.url : "");
    setIssueTitle(seed.issue.kind === "text" ? seed.issue.title : "");
    setIssueText(seed.issue.kind === "text" ? seed.issue.body : "");
    setMaxSteps(seed.max_steps); setFormatRetries(seed.format_retries);
    setMaxModelRequests(seed.max_model_requests); setRerank(seed.rerank);
    setRetrievalMode(seed.retrieval_mode ?? "bm25");
    setInitialRetrieval(seed.initial_retrieval ?? false);
  }, [seedKey]);
  const draft: Draft = useMemo(() => ({
    commit: commit.trim(),
    issue: issueMode === "url" ? { kind: "url", url: issueUrl.trim() } : { kind: "text", title: issueTitle.trim(), body: issueText.trim() },
    max_steps: maxSteps, format_retries: formatRetries, max_model_requests: maxModelRequests,
    rerank, retrieval_mode: retrievalMode, initial_retrieval: initialRetrieval,
  }), [commit, issueMode, issueUrl, issueTitle, issueText, maxSteps, formatRetries, maxModelRequests, rerank, retrievalMode, initialRetrieval]);
  useEffect(() => onDraftChange(draft), [draft, onDraftChange]);
  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (record) onRequestRerun(draft);
    else await onStartNew(draft);
  }
  return <section className={`panel panel--input ${collapsed ? "is-collapsed" : ""}`} aria-label="当前调查表单">
    <div className="panel-heading"><div><span className="eyebrow">{record ? "更新当前调查记录" : "新建独立调查"}</span><h2><Icon name="file" size={21} />{record ? "当前调查" : "新建调查"}</h2></div><button className="icon-button collapse-button" type="button" aria-label="收起当前调查栏" title="收起当前调查栏" onClick={onToggle}>‹</button></div>
    <div className="input-scroll">{!workspace
      ? <div className="empty-panel"><Icon name="repo" size={26} /><strong>先选择或新建工作区</strong><span>每个工作区固定绑定一个 GitHub 仓库。</span></div>
      : <form className="investigation-form" onSubmit={submit}>
        <label className="form-field form-field--repo"><span><Icon name="github" size={16} />GitHub 仓库（固定）</span><input readOnly value={workspace.repository_url} title={workspace.repository_url} /></label>
        <label className="form-field"><span><Icon name="commit" size={16} />固定 Commit SHA</span><input required minLength={40} maxLength={40} pattern="[0-9a-fA-F]{40}" placeholder="输入修复前的 40 位 SHA" value={commit} onChange={(event) => setCommit(event.target.value)} /></label>
        <div className="segmented" role="group" aria-label="Issue 输入方式"><button type="button" className={issueMode === "url" ? "active" : ""} aria-pressed={issueMode === "url"} onClick={() => setIssueMode("url")}><Icon name="link" size={16} />Issue 链接</button><button type="button" className={issueMode === "text" ? "active" : ""} aria-pressed={issueMode === "text"} onClick={() => setIssueMode("text")}><Icon name="file" size={16} />粘贴描述</button></div>
        {issueMode === "url" ? <label className="form-field"><span><Icon name="link" size={16} />GitHub Issue 链接</span><input required type="url" placeholder="https://github.com/owner/repo/issues/123" value={issueUrl} onChange={(event) => setIssueUrl(event.target.value)} pattern="https://github\.com/.+/issues/[0-9]+/?" /></label> : <><label className="form-field"><span>Issue 标题</span><input required maxLength={500} value={issueTitle} onChange={(event) => setIssueTitle(event.target.value)} placeholder="简要描述问题" /></label><label className="form-field"><span>Issue 描述</span><textarea rows={6} value={issueText} onChange={(event) => setIssueText(event.target.value)} placeholder="粘贴原始 Issue 内容" /></label></>}
        <details className="advanced"><summary><span><Icon name="layers" size={17} />高级参数与费用上限</span><Icon name="chevron" size={16} /></summary><div className="advanced-grid"><label>最大调查轮次<input type="number" min="2" max="30" value={maxSteps} onChange={(event) => setMaxSteps(Number(event.target.value))} /></label><label>格式纠正次数<input type="number" min="0" max="1" value={formatRetries} onChange={(event) => setFormatRetries(Number(event.target.value))} /></label><label>模型请求上限<input type="number" min="1" max="40" value={maxModelRequests} onChange={(event) => setMaxModelRequests(Number(event.target.value))} /></label><label>检索模式<select value={retrievalMode} onChange={(event) => setRetrievalMode(event.target.value as "bm25" | "dense" | "hybrid")}><option value="bm25">BM25 关键词检索</option><option value="dense">Dense 语义检索</option><option value="hybrid">Hybrid 混合检索</option></select></label><label className="checkbox"><input type="checkbox" checked={initialRetrieval} onChange={(event) => setInitialRetrieval(event.target.checked)} />启用初始代码召回</label><label className="checkbox"><input type="checkbox" checked={rerank} onChange={(event) => setRerank(event.target.checked)} />启用可选 Rerank</label></div>{legacyParameters && <p className="legacy-params-inline" role="note">旧调查没有保存全部高级参数；当前显示默认值，请在提交前核对。</p>}<p>{record ? "重新调查成功后更新此记录；失败时保留上次成功报告。" : "将在当前工作区下创建一条新的独立调查记录。"}</p></details>
        <button className="primary" type="submit" disabled={busy || (record !== null && active)}><Icon name={record ? "history" : "play"} size={17} />{busy ? "正在提交…" : record ? active ? "调查运行中" : "重新调查" : "开始新调查"}</button>
        {record && <button className="secondary-action" type="button" disabled={busy} onClick={() => void onSaveAsNew(draft)}><Icon name="plus" size={16} />另存为新调查</button>}
      </form>}</div>
  </section>;
}

export default function App() {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [investigations, setInvestigations] = useState<WorkspaceInvestigation[]>([]);
  const [workspaceId, setWorkspaceId] = useState<string | null>(null);
  const [selectedInvestigationId, setSelectedInvestigationId] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [reportRunId, setReportRunId] = useState<string | null>(null);
  const [run, setRun] = useState<InvestigationRun | null>(null);
  const [reportRun, setReportRun] = useState<InvestigationRun | null>(null);
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [report, setReport] = useState<InvestigationReport | null>(null);
  const [source, setSource] = useState<SourceResponse | null>(null);
  const [activeEvidenceKey, setActiveEvidenceKey] = useState<string | null>(null);
  const [sourceLoading, setSourceLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(localStorage.getItem(PREF_SIDEBAR) === "true");
  const [formCollapsed, setFormCollapsed] = useState(localStorage.getItem(PREF_FORM) === "true");
  const [expandedIds, setExpandedIds] = useState<Set<string>>(() => new Set());
  const [seed, setSeed] = useState<Draft>(freshDraft);
  const [draft, setDraft] = useState<Draft>(freshDraft);
  const [seedKey, setSeedKey] = useState(0);
  const [legacyParameters, setLegacyParameters] = useState(false);
  const [modal, setModal] = useState<ManagementModalState | null>(null);
  const [pendingRerun, setPendingRerun] = useState<Draft | null>(null);
  const selectionRef = useRef<string | null>(null);
  const selectionEpoch = useRef(0);
  const preferredRecordRef = useRef<string | null>(null);
  const forceNewRef = useRef(false);
  const selectedWorkspace = useMemo(() => workspaces.find((item) => item.id === workspaceId) ?? null, [workspaces, workspaceId]);
  const selectedRecord = investigations.find((item) => item.investigation_id === selectedInvestigationId) ?? null;
  const active = !!run && !TERMINAL.has(run.state);

  const toggleExpanded = (id: string) => setExpandedIds((current) => { const next = new Set(current); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const setPanels = (sidebar: boolean, form: boolean) => {
    setSidebarCollapsed(sidebar); setFormCollapsed(form);
    localStorage.setItem(PREF_SIDEBAR, String(sidebar)); localStorage.setItem(PREF_FORM, String(form));
  };
  const refreshWorkspaces = useCallback(async () => setWorkspaces(await api.workspaces()), []);
  const refreshInvestigations = useCallback(async (id: string) => {
    const items = await api.workspaceInvestigations(id);
    if (id === workspaceId) setInvestigations(items);
    return items;
  }, [workspaceId]);

  const selectRecord = useCallback(async (item: WorkspaceInvestigation, workspace: string) => {
    const epoch = ++selectionEpoch.current;
    const recordId = item.investigation_id;
    const executionId = item.latest_attempt_run_id;
    selectionRef.current = executionId;
    setWorkspaceId(workspace); setSelectedInvestigationId(recordId); setSelectedRunId(executionId);
    setReportRunId(null); setRun(item); setReport(null); setReportRun(null);
    setEvents([]); setSource(null); setActiveEvidenceKey(null); setError(null); setLegacyParameters(false);
    preferredRecordRef.current = recordId;
    localStorage.setItem(PREF_RUN, recordId);
    window.history.replaceState(null, "", "/?run=" + encodeURIComponent(recordId));
    setExpandedIds((current) => new Set(current).add(workspace));
    setFormCollapsed(false); localStorage.setItem(PREF_FORM, "false");
    try {
      const details: InvestigationParameters = await api.workspaceParameters(workspace, recordId);
      if (epoch !== selectionEpoch.current || selectionRef.current !== executionId) return;
      setSeed(details.parameters); setDraft(details.parameters); setSeedKey((key) => key + 1);
      setLegacyParameters(details.parameters_source.startsWith("legacy"));
      const reportId = item.current_report_run_id;
      if (reportId) {
        const [reportMeta, reportData] = await Promise.all([api.run(reportId), api.report(reportId)]);
        if (epoch === selectionEpoch.current && selectionRef.current === executionId && reportMeta.run_id === reportId && reportData.run_id === reportId) {
          setReportRunId(reportId); setReportRun(reportMeta); setReport(reportData);
        }
      }
    } catch (cause) {
      if (epoch === selectionEpoch.current && selectionRef.current === executionId) setError(readableError(cause));
    }
  }, []);

  useEffect(() => {
    let disposed = false;
    api.workspaces().then((items) => {
      if (disposed) return;
      setWorkspaces(items);
      const remembered = localStorage.getItem(PREF_WORKSPACE);
      const initial = items.find((item) => item.id === remembered) ?? items[0];
      if (initial) setWorkspaceId(initial.id);
    }).catch((cause) => { if (!disposed) setError(readableError(cause)); });
    return () => { disposed = true; };
  }, []);

  useEffect(() => {
    if (!workspaceId) { setInvestigations([]); return; }
    let disposed = false;
    api.workspaceInvestigations(workspaceId).then((items) => {
      if (disposed) return;
      setInvestigations(items); setExpandedIds((current) => new Set(current).add(workspaceId));
      localStorage.setItem(PREF_WORKSPACE, workspaceId);
      if (forceNewRef.current) { forceNewRef.current = false; return; }
      if (items.some((item) => item.investigation_id === selectedInvestigationId)) return;
      const target = preferredRecordRef.current ?? new URLSearchParams(location.search).get("run") ?? localStorage.getItem(PREF_RUN);
      const requested = items.find((item) => item.investigation_id === target || item.latest_attempt_run_id === target || item.current_report_run_id === target);
      const next = requested ?? items[0];
      if (next) void selectRecord(next, workspaceId);
      else {
        selectionRef.current = null; preferredRecordRef.current = null;
        setSelectedInvestigationId(null); setSelectedRunId(null); setRun(null); setReportRunId(null); setReportRun(null); setReport(null); setEvents([]);
        setSeed(freshDraft()); setDraft(freshDraft()); setSeedKey((key) => key + 1);
      }
    }).catch((cause) => { if (!disposed) setError(readableError(cause)); });
    return () => { disposed = true; };
  }, [workspaceId, selectRecord]);

  const syncSelectedRecord = useCallback(async (workspace: string, investigationId: string, executionId: string) => {
    const [row, items] = await Promise.all([api.workspaceInvestigation(workspace, investigationId), api.workspaceInvestigations(workspace)]);
    if (selectionRef.current !== executionId || row.investigation_id !== investigationId || row.latest_attempt_run_id !== executionId) return;
    setInvestigations(items);
    setRun(row);
    const nextReportId = row.current_report_run_id;
    if (nextReportId && nextReportId !== report?.run_id) {
      const [meta, data] = await Promise.all([api.run(nextReportId), api.report(nextReportId)]);
      if (selectionRef.current === executionId && data.run_id === nextReportId && meta.run_id === nextReportId) { setReportRunId(nextReportId); setReportRun(meta); setReport(data); setSource(null); setActiveEvidenceKey(null); }
    }
  }, [report?.run_id]);

  useEffect(() => {
    if (!selectedRunId || !selectedInvestigationId || !workspaceId) return;
    const currentId = selectedRunId; const recordId = selectedInvestigationId; const currentWorkspace = workspaceId;
    let disposed = false; let terminalPolls = 0;
    const updateRun = async () => {
      try {
        const next = await api.run(currentId);
        if (disposed || selectionRef.current !== currentId) return;
        setRun(next);
        if (TERMINAL.has(next.state)) {
          terminalPolls += 1;
          try { await syncSelectedRecord(currentWorkspace, recordId, currentId); } catch { /* Retain the last visible state; next poll retries. */ }
          if (terminalPolls >= 3) window.clearInterval(poll);
        }
      } catch (cause) { if (!disposed && selectionRef.current === currentId) setError(readableError(cause)); }
    };
    void updateRun();
    const stream = typeof EventSource === "undefined" ? null : new EventSource(api.eventsUrl(currentId, 0));
    stream?.addEventListener("trace", (message) => {
      try { const event = JSON.parse((message as MessageEvent).data) as TraceEvent; if (!disposed && selectionRef.current === currentId) setEvents((current) => mergeTraceEvents(current, [event])); }
      catch { if (!disposed && selectionRef.current === currentId) setError("调查事件格式无效，请刷新页面重试。"); }
    });
    stream?.addEventListener("end", () => { stream.close(); void updateRun(); });
    const poll = window.setInterval(() => { void updateRun(); }, 1200);
    return () => { disposed = true; stream?.close(); window.clearInterval(poll); };
  }, [selectedRunId, selectedInvestigationId, workspaceId, syncSelectedRecord]);

  const resetSelection = (newMode: boolean) => {
    selectionEpoch.current += 1; selectionRef.current = null; preferredRecordRef.current = null;
    setSelectedInvestigationId(null); setSelectedRunId(null); setReportRunId(null); setRun(null); setReportRun(null); setReport(null); setEvents([]); setSource(null); setActiveEvidenceKey(null); setError(null);
    if (newMode) { setSeed(freshDraft()); setDraft(freshDraft()); setSeedKey((key) => key + 1); setLegacyParameters(false); }
  };
  const chooseWorkspace = (id: string) => {
    if (id === workspaceId) return;
    resetSelection(false); setWorkspaceId(id);
  };
  const newInvestigation = (id: string) => {
    forceNewRef.current = id !== workspaceId;
    resetSelection(true); setWorkspaceId(id); localStorage.setItem(PREF_WORKSPACE, id);
    if (id === workspaceId) forceNewRef.current = false;
    setPanels(sidebarCollapsed, false);
  };

  const submitNew = async (request: Draft) => {
    if (!workspaceId) return;
    setBusy(true); setError(null);
    try {
      const created = await api.createWorkspaceInvestigation(workspaceId, request);
      const [items] = await Promise.all([refreshInvestigations(workspaceId), refreshWorkspaces()]);
      const row = items.find((item) => item.investigation_id === created.investigation_id);
      if (row) await selectRecord(row, workspaceId);
      else { preferredRecordRef.current = created.investigation_id ?? created.run_id; await refreshInvestigations(workspaceId); }
    } catch (cause) {
      setError(readableError(cause));
    } finally { setBusy(false); }
  };
  const requestRerun = (request: Draft) => {
    if (!selectedRecord) return;
    if (active) { setError("该调查仍在运行，结束后才能重新调查。"); return; }
    setPendingRerun(request); setModal({ type: "rerun" });
  };
  const saveAsNew = async (request: Draft) => {
    await submitNew(request);
  };
  const cancelRun = async (item: WorkspaceInvestigation) => {
    try { await api.cancel(item.latest_attempt_run_id); await refreshInvestigations(item.workspace_id); }
    catch (cause) { setError(readableError(cause)); }
  };
  const download = async (item: WorkspaceInvestigation, format: "md" | "json") => {
    const reportId = item.current_report_run_id;
    if (!reportId) return;
    try {
      const selected = report?.run_id === reportId ? report : await api.report(reportId);
      if (selected.run_id !== reportId) throw new Error("报告 Run ID 与调查记录不一致。");
      downloadReport(selected, format);
    } catch (cause) { setError(readableError(cause)); }
  };
  const showEvidence = async (item: EvidenceValidation) => {
    if (!report) return;
    const key = item.citation.path + ":" + item.citation.start_line + "-" + item.citation.end_line;
    if (activeEvidenceKey === key) { setActiveEvidenceKey(null); setSource(null); return; }
    const runId = report.run_id; const epoch = selectionEpoch.current;
    setActiveEvidenceKey(key); setSource(null); setSourceLoading(true); setError(null);
    try { const result = await api.source(runId, item.citation.path, Math.max(1, item.citation.start_line - 5), item.citation.end_line + 5); if (selectionEpoch.current === epoch && report?.run_id === runId) setSource(result); }
    catch (cause) { if (selectionEpoch.current === epoch) setError("无法读取证据源码：" + readableError(cause)); }
    finally { if (selectionEpoch.current === epoch) setSourceLoading(false); }
  };

  const handleModalSubmit = async (value: ModalValue) => {
    const current = modal;
    if (!current) return;
    if (current.type === "create-workspace") {
      const created = await api.createWorkspace({ repository_url: value.repository_url!, name: value.name });
      setWorkspaces((items) => [created, ...items.filter((item) => item.id !== created.id)]);
      newInvestigation(created.id);
      return;
    }
    if (current.type === "rename-workspace") {
      const updated = await api.renameWorkspace(current.workspace.id, value.name!);
      setWorkspaces((items) => items.map((item) => item.id === updated.id ? updated : item));
      return;
    }
    if (current.type === "rename-investigation") {
      const updated = await api.renameInvestigation(current.investigation.investigation_id, value.name!);
      setInvestigations((items) => items.map((item) => item.investigation_id === updated.investigation_id ? updated : item));
      return;
    }
    if (current.type === "delete-workspace") {
      await api.deleteWorkspace(current.workspace.id);
      const remaining = workspaces.filter((item) => item.id !== current.workspace.id);
      setWorkspaces(remaining);
      if (current.workspace.id === workspaceId) {
        resetSelection(true); setWorkspaceId(remaining[0]?.id ?? null);
        if (remaining[0]) localStorage.setItem(PREF_WORKSPACE, remaining[0].id);
      }
      return;
    }
    if (current.type === "delete-investigation") {
      const item = current.investigation;
      await api.deleteInvestigation(item.investigation_id);
      const remaining = investigations.filter((entry) => entry.investigation_id !== item.investigation_id);
      setInvestigations(remaining); await refreshWorkspaces();
      if (item.investigation_id === selectedInvestigationId) {
        resetSelection(false);
        if (remaining[0]) void selectRecord(remaining[0], item.workspace_id);
      }
      return;
    }
    if (current.type === "rerun") {
      if (!workspaceId || !selectedInvestigationId || !pendingRerun) throw new Error("请先选择要重新调查的记录。");
      if (active) throw new Error("该调查仍在运行，结束后才能重新调查。");
      const created = await api.rerunWorkspaceInvestigation(workspaceId, selectedInvestigationId, pendingRerun);
      setPendingRerun(null);
      const executionId = created.run_id;
      selectionRef.current = executionId; setSelectedRunId(executionId); setRun(null); setEvents([]); setSource(null); setActiveEvidenceKey(null);
      await refreshInvestigations(workspaceId);
    }
  };

  return <div className={`shell ${sidebarCollapsed ? "shell--sidebar-collapsed " : ""}${formCollapsed ? "shell--form-collapsed" : ""}`}>
    <header className="topbar"><Icon name="github" size={32} className="brand-github" /><span className="brand-divider" aria-hidden="true" /><BrandLogo /><div className="brand"><strong>RepoEvidence</strong><small>固定提交 · 可验证的代码调查</small></div><div className="topbar__meta"><button type="button" onClick={() => setPanels(!sidebarCollapsed, formCollapsed)}>{sidebarCollapsed ? "展开工作区" : "收起工作区"}</button><button type="button" onClick={() => setPanels(sidebarCollapsed, !formCollapsed)}>{formCollapsed ? "展开当前调查" : "收起当前调查"}</button></div></header>
    {error && <div className="error-banner" role="alert"><Icon name="warning" size={18} /><span>{error}</span><button type="button" aria-label="关闭错误提示" onClick={() => setError(null)}><Icon name="x" size={17} /></button></div>}
    <main className="workspace workspace--four">
      <WorkspaceSidebar workspaces={workspaces} investigations={investigations} selectedWorkspaceId={workspaceId} selectedInvestigationId={selectedInvestigationId} expandedIds={expandedIds} onExpand={toggleExpanded} onSelectWorkspace={chooseWorkspace} onSelectInvestigation={(item) => { void selectRecord(item, item.workspace_id); }} onNewWorkspace={() => setModal({ type: "create-workspace" })} onNewInvestigation={newInvestigation} onRenameWorkspace={(item) => setModal({ type: "rename-workspace", workspace: item })} onDeleteWorkspace={(item) => setModal({ type: "delete-workspace", workspace: item })} onOpenRepository={(item) => window.open(item.repository_url, "_blank", "noopener,noreferrer")} onRenameInvestigation={(item) => setModal({ type: "rename-investigation", investigation: item })} onRerun={(item) => { void selectRecord(item, item.workspace_id); }} onDownload={download} onCancel={(item) => void cancelRun(item)} onDeleteInvestigation={(item) => setModal({ type: "delete-investigation", investigation: item })} />
      <InvestigationForm workspace={selectedWorkspace} record={selectedRecord} active={active} busy={busy} seed={seed} seedKey={seedKey} legacyParameters={legacyParameters} collapsed={formCollapsed} onToggle={() => setPanels(sidebarCollapsed, true)} onStartNew={submitNew} onRequestRerun={requestRerun} onSaveAsNew={saveAsNew} onDraftChange={setDraft} />
      <AgentTimeline run={run} events={events} report={reportRunId === selectedRunId ? report : null} onCancel={() => {
        if (!run) return;
        void api.cancel(run.run_id).then(() => { if (selectionRef.current === run.run_id) setRun((current) => current ? { ...current, state: "cancelling" } : current); if (workspaceId) void refreshInvestigations(workspaceId); }).catch((cause) => setError(readableError(cause)));
      }} />
      <ReportPanel run={reportRun} attempt={run} report={report} isPreviousReport={!!reportRunId && reportRunId !== selectedRunId} source={source} activeEvidenceKey={activeEvidenceKey} sourceLoading={sourceLoading} onEvidence={showEvidence} />
    </main>
    {!formCollapsed && <div className="sr-only" aria-live="polite">{legacyParameters ? "所选调查的高级参数为兼容默认值。" : ""}</div>}
    <ManagementModal state={modal} onClose={() => setModal(null)} onSubmit={handleModalSubmit} />
  </div>;
}

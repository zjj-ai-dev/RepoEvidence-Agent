import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api/client";
import type { CreateInvestigationRequest, EvidenceValidation, InvestigationReport, InvestigationRun, SourceResponse, TraceEvent } from "./api/client";
import { AgentTimeline } from "./AgentTimeline";
import { ReportPanel } from "./ReportPanel";
import { Icon } from "./Icon";
import { BrandLogo } from "./BrandLogo";
import { elapsedBetween, repoName, shortCommit } from "./format";
import { mergeTraceEvents } from "./events";
import { StatusBadge } from "./StatusBadge";
import "./styles.css";

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);
const REMEMBERED_RUN = "repoevidence.active-run";

function readableError(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  if (/Failed to fetch|NetworkError|Load failed/i.test(message)) return "无法连接本地服务，请检查 Docker 容器状态。";
  if (/404|Not Found/i.test(message)) return "任务或文件不存在，可能已从本地数据中移除。";
  if (/queue|429|capacity|busy/i.test(message)) return "当前调查队列已满，请稍后重试。";
  if (/422|invalid|validation/i.test(message)) return "输入未通过校验，请检查仓库地址、Commit SHA 与 Issue 内容。";
  return `操作失败：${message}`;
}

function runTitle(run: InvestigationRun): string {
  const value = run.issue_reference || "未命名 Issue";
  try { return run.issue_kind === "url" ? new URL(value).pathname.split("/").filter(Boolean).slice(-2).join(" #") : value; }
  catch { return value; }
}

function InvestigationForm({ onCreate, busy, running }: {
  onCreate: (request: CreateInvestigationRequest) => Promise<void>;
  busy: boolean;
  running: boolean;
}) {
  const [repositoryUrl, setRepositoryUrl] = useState("");
  const [commit, setCommit] = useState("");
  const [issueMode, setIssueMode] = useState<"url" | "text">("url");
  const [issueUrl, setIssueUrl] = useState("");
  const [issueTitle, setIssueTitle] = useState("");
  const [issueText, setIssueText] = useState("");
  const [maxSteps, setMaxSteps] = useState(12);
  const [formatRetries, setFormatRetries] = useState(1);
  const [maxModelRequests, setMaxModelRequests] = useState(16);
  const [rerank, setRerank] = useState(false);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const issue = issueMode === "url"
      ? { kind: "url" as const, url: issueUrl.trim() }
      : { kind: "text" as const, title: issueTitle.trim(), body: issueText.trim() };
    await onCreate({ repository_url: repositoryUrl.trim(), commit: commit.trim(), issue, max_steps: maxSteps, format_retries: formatRetries, max_model_requests: maxModelRequests, rerank });
  }

  return <form className="investigation-form" onSubmit={submit}>
    <label className="form-field form-field--repo"><span><Icon name="github" size={16} />GitHub 仓库 URL</span><input required type="url" placeholder="https://github.com/owner/repo.git" value={repositoryUrl} onChange={(event) => setRepositoryUrl(event.target.value)} pattern="https://github\.com/.+" /></label>
    <label className="form-field"><span><Icon name="commit" size={16} />固定 Commit SHA</span><input required minLength={40} maxLength={40} pattern="[0-9a-fA-F]{40}" placeholder="输入修复前的 40 位 SHA" value={commit} onChange={(event) => setCommit(event.target.value)} /></label>
    <div className="segmented" role="group" aria-label="Issue 输入方式"><button type="button" className={issueMode === "url" ? "active" : ""} aria-pressed={issueMode === "url"} onClick={() => setIssueMode("url")}><Icon name="link" size={16} />Issue 链接</button><button type="button" className={issueMode === "text" ? "active" : ""} aria-pressed={issueMode === "text"} onClick={() => setIssueMode("text")}><Icon name="file" size={16} />粘贴描述</button></div>
    {issueMode === "url" ? <label className="form-field"><span><Icon name="link" size={16} />GitHub Issue 链接</span><input required type="url" placeholder="https://github.com/owner/repo/issues/123" value={issueUrl} onChange={(event) => setIssueUrl(event.target.value)} pattern="https://github\.com/.+/issues/[0-9]+/?" /></label> : <><label className="form-field"><span>Issue 标题</span><input required maxLength={300} value={issueTitle} onChange={(event) => setIssueTitle(event.target.value)} placeholder="简要说明问题" /></label><label className="form-field"><span>Issue 描述</span><textarea required rows={6} value={issueText} onChange={(event) => setIssueText(event.target.value)} placeholder="粘贴原始 Issue 内容" /></label></>}
    <details className="advanced"><summary><span><Icon name="layers" size={17} />高级参数与费用上限</span><Icon name="chevron" size={16} /></summary><div className="advanced-grid"><label>最大调查轮次<input type="number" min="1" max="30" value={maxSteps} onChange={(event) => setMaxSteps(Number(event.target.value))} /></label><label>格式纠正次数<input type="number" min="0" max="3" value={formatRetries} onChange={(event) => setFormatRetries(Number(event.target.value))} /></label><label>模型请求上限<input type="number" min="1" max="40" value={maxModelRequests} onChange={(event) => setMaxModelRequests(Number(event.target.value))} /></label><label className="checkbox"><input type="checkbox" checked={rerank} onChange={(event) => setRerank(event.target.checked)} />启用可选 Rerank</label></div><p>模型由本地后端配置，调查会产生实际模型调用费用。</p></details>
    <button className="primary" type="submit" disabled={busy || running}><Icon name="play" size={18} />{busy ? "正在创建任务…" : running ? "调查进行中" : "开始调查"}</button>
  </form>;
}

function InvestigationHistory({ items, selectedId, onSelect, onRefresh }: {
  items: InvestigationRun[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  onRefresh: () => void;
}) {
  return <section className="history"><div className="section-title"><h3><Icon name="history" size={19} />最近调查</h3><button type="button" onClick={onRefresh}>刷新列表</button></div><div className="history-list">{items.length ? items.map((item) => <button type="button" className={`history-item ${selectedId === item.run_id ? "selected" : ""}`} onClick={() => onSelect(item.run_id)} key={item.run_id}><span className="history-item__top"><Icon name="repo" size={16} /><span>{repoName(item.repository_url)}</span><StatusBadge value={item.outcome ?? item.state} /></span><strong title={item.issue_reference}>{runTitle(item)}</strong><span className="history-item__meta"><span><Icon name="commit" size={13} />{shortCommit(item.commit)}</span><span><Icon name="clock" size={13} />{new Date(item.created_at).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}</span>{item.started_at && item.finished_at && <span>{elapsedBetween(item.started_at, item.finished_at)}</span>}</span></button>) : <p className="history-empty">本地暂无调查记录。提交 Issue 后会显示在这里。</p>}</div></section>;
}

export default function App() {
  const [history, setHistory] = useState<InvestigationRun[]>([]);
  const [run, setRun] = useState<InvestigationRun | null>(null);
  const [events, setEvents] = useState<TraceEvent[]>([]);
  const [report, setReport] = useState<InvestigationReport | null>(null);
  const [source, setSource] = useState<SourceResponse | null>(null);
  const [activeEvidenceKey, setActiveEvidenceKey] = useState<string | null>(null);
  const [sourceLoading, setSourceLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const selectedRef = useRef<string | null>(null);

  const refreshHistory = useCallback(async () => {
    try { setHistory(await api.list()); } catch (caught) { setError(readableError(caught)); }
  }, []);

  const selectRun = useCallback((runId: string) => {
    selectedRef.current = runId;
    setRun(null); setEvents([]); setReport(null); setSource(null); setActiveEvidenceKey(null); setError(null);
    localStorage.setItem(REMEMBERED_RUN, runId);
    window.history.replaceState(null, "", `/?run=${encodeURIComponent(runId)}`);
  }, []);

  useEffect(() => {
    let disposed = false;
    api.list().then((items) => {
      if (disposed) return;
      setHistory(items);
      const requested = new URLSearchParams(location.search).get("run");
      const remembered = localStorage.getItem(REMEMBERED_RUN);
      const initial = requested ?? (remembered && items.some((item) => item.run_id === remembered) ? remembered : items[0]?.run_id);
      if (initial) selectRun(initial);
    }).catch((caught) => { if (!disposed) setError(readableError(caught)); });
    return () => { disposed = true; };
  }, [selectRun]);

  const runId = selectedRef.current;
  useEffect(() => {
    if (!runId) return;
    let disposed = false;
    let poll: number;
    const updateRun = async () => {
      try {
        const next = await api.run(runId);
        if (disposed || selectedRef.current !== runId) return;
        setRun(next);
        if (next.report_available) {
          const nextReport = await api.report(runId);
          if (!disposed && selectedRef.current === runId) setReport(nextReport);
        }
        if (TERMINAL.has(next.state)) { window.clearInterval(poll); await refreshHistory(); }
      } catch (caught) { if (!disposed && selectedRef.current === runId) setError(readableError(caught)); }
    };
    void updateRun();
    const stream = new EventSource(api.eventsUrl(runId, 0));
    stream.addEventListener("trace", (message) => {
      try { const event = JSON.parse(message.data) as TraceEvent; if (!disposed && selectedRef.current === runId) setEvents((current) => mergeTraceEvents(current, [event])); }
      catch { setError("调查事件格式无效，请刷新页面重试。"); }
    });
    stream.addEventListener("end", () => { stream.close(); void updateRun(); });
    poll = window.setInterval(() => { void updateRun(); }, 3000);
    return () => { disposed = true; stream.close(); window.clearInterval(poll); };
  }, [runId, refreshHistory]);

  const create = async (request: CreateInvestigationRequest) => {
    setBusy(true); setError(null);
    try {
      const created = await api.create(request);
      selectRun(created.run_id);
      await refreshHistory();
    } catch (caught) { setError(readableError(caught)); }
    finally { setBusy(false); }
  };
  const cancel = async () => {
    if (!run) return;
    try { await api.cancel(run.run_id); setRun((current) => current ? { ...current, state: "cancelling" } : current); }
    catch (caught) { setError(readableError(caught)); }
  };
  const showEvidence = async (item: EvidenceValidation) => {
    if (!run) return;
    const key = `${item.citation.path}:${item.citation.start_line}-${item.citation.end_line}`;
    if (activeEvidenceKey === key) { setActiveEvidenceKey(null); setSource(null); return; }
    setActiveEvidenceKey(key); setSource(null); setSourceLoading(true); setError(null);
    window.requestAnimationFrame(() => document.querySelector(".evidence-card--selected")?.scrollIntoView({ behavior: "smooth", block: "nearest" }));
    try {
      const next = await api.source(run.run_id, item.citation.path, Math.max(1, item.citation.start_line - 5), item.citation.end_line + 5);
      if (selectedRef.current === run.run_id) setSource(next);
    } catch (caught) { setError(`无法读取证据源码：${readableError(caught)}`); }
    finally { setSourceLoading(false); }
  };
  const running = !!run && !TERMINAL.has(run.state);

  return <div className="shell"><header className="topbar"><Icon name="github" size={36} className="brand-github" /><span className="brand-divider" aria-hidden="true" /><BrandLogo /><div className="brand"><strong>RepoEvidence</strong><small>固定提交 · 可验证的代码调查</small></div><div className="topbar__meta"><span><Icon name="shield" size={16} />只读调查</span><span><Icon name="terminal" size={16} />本地运行</span></div></header>{error && <div className="error-banner" role="alert"><Icon name="warning" size={18} /><span>{error}</span><button type="button" aria-label="关闭错误提示" onClick={() => setError(null)}><Icon name="x" size={17} /></button></div>}<main className="workspace"><aside className="panel panel--input"><div className="panel-heading"><div><span className="eyebrow">01 / 调查输入</span><h2><Icon name="layers" size={22} />项目与问题</h2></div></div><div className="input-scroll"><InvestigationForm onCreate={create} busy={busy} running={running} /><InvestigationHistory items={history} selectedId={run?.run_id ?? selectedRef.current} onSelect={selectRun} onRefresh={() => { void refreshHistory(); }} /></div></aside><AgentTimeline run={run} events={events} report={report} onCancel={cancel} /><ReportPanel run={run} report={report} source={source} activeEvidenceKey={activeEvidenceKey} sourceLoading={sourceLoading} onEvidence={showEvidence} /></main></div>;
}

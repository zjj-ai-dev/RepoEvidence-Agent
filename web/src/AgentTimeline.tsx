import { useEffect, useMemo, useRef, useState } from "react";
import type { InvestigationReport, InvestigationRun, TraceEvent } from "./api/client";
import { Icon } from "./Icon";
import type { IconName } from "./Icon";
import { buildTraceView, eventLabel, phaseLabel, statusLabel } from "./events";
import type { AgentStepTrace, ToolTrace } from "./events";
import { elapsedBetween, failureMessage, formatDuration } from "./format";
import { StatusBadge } from "./StatusBadge";

const TERMINAL = new Set(["succeeded", "failed", "cancelled", "interrupted"]);
const toolIcons: Record<string, IconName> = {
  glob: "repo", grep: "search", read: "file", find_symbol: "code",
  read_symbol: "code", retrieve_code: "layers",
};
const phaseIcons: Record<string, IconName> = {
  fetching_issue: "link", snapshot: "repo", manifest: "list", indexing: "layers",
  agent: "terminal", evidence_validation: "shield", reporting: "file",
};

function ToolCallCard({ tool }: { tool: ToolTrace }) {
  const args = tool.call.arguments_summary ?? {};
  const summary = Object.entries(args).slice(0, 2).map(([key, value]) => `${key}: ${value}`).join(" · ");
  const result = tool.result;
  const status = result?.result_status ?? "started";
  const preview = result?.message ?? "";
  const truncated = preview.includes("[truncated]") || preview.includes("tool result truncated");
  return <details className={`tool-card tool-card--${status}`}>
    <summary>
      <span className="tool-icon"><Icon name={toolIcons[tool.call.tool_name ?? ""] ?? "terminal"} size={17} /></span>
      <span className="tool-main"><strong>{tool.call.tool_name ?? "未知工具"}</strong><span className="tool-preview" title={summary}>{summary || "无参数摘要"}</span></span>
      <span className="tool-side"><small>#{tool.ordinal}</small><em>{statusLabel(status)}</em>{result?.duration_ms != null && <small>{formatDuration(result.duration_ms)}</small>}</span>
      <Icon name="chevron" size={15} className="tool-chevron" />
    </summary>
    <div className="tool-detail">
      <span className="detail-label">输入参数摘要</span>
      <pre>{JSON.stringify(args, null, 2)}</pre>
      <span className="detail-label">结果摘要{truncated ? " · 已截断" : ""}</span>
      <pre>{result ? preview || "工具没有返回可显示的文本" : "等待工具结果…"}</pre>
      {result?.error_type && <p className="detail-error">错误类型：{result.error_type}</p>}
      <p className="detail-hint">Trace 仅保存有界摘要，展开内容不代表完整工具输出。</p>
    </div>
  </details>;
}

function InvestigationStep({ step, isLast, terminal }: { step: AgentStepTrace; isLast: boolean; terminal: boolean }) {
  const duration = Date.parse(step.last.timestamp) - Date.parse(step.started.timestamp);
  const hasError = step.tools.some((tool) => tool.result?.result_status === "error");
  return <details className="step-card" key={step.number}>
    <summary>
      <span className={`step-number ${hasError ? "step-number--warn" : ""}`}>{step.number}</span>
      <span className="step-title"><strong>Agent Step {step.number}</strong><small>{step.tools.length} 次工具调用{step.modelResponse?.duration_ms != null ? ` · 模型 ${formatDuration(step.modelResponse.duration_ms)}` : ""}</small></span>
      <span className="step-meta">{isLast && !terminal ? "执行中" : hasError ? "含工具异常" : "已结束"}{duration > 0 && <small>{formatDuration(duration)}</small>}</span>
      <Icon name="chevron" size={16} className="step-chevron" />
    </summary>
    <div className="step-content">
      {step.modelResponse && <div className="step-observation"><Icon name="clock" size={15} /> 模型响应 {formatDuration(step.modelResponse.duration_ms)}{step.modelResponse.message && <span> · {step.modelResponse.message}</span>}</div>}
      {step.notes.map((note) => <div className="step-observation" key={note.sequence}><Icon name={note.event_type === "finalization_started" ? "file" : "list"} size={15} /> {eventLabel(note)}</div>)}
      {step.tools.length ? step.tools.map((tool) => <ToolCallCard key={tool.call.sequence} tool={tool} />) : <p className="step-empty">本轮没有工具调用。</p>}
    </div>
  </details>;
}

export function AgentTimeline({ run, events, report, onCancel }: {
  run: InvestigationRun | null;
  events: TraceEvent[];
  report: InvestigationReport | null;
  onCancel: () => void;
}) {
  const { phases, steps } = useMemo(() => buildTraceView(events), [events]);
  const [autoFollow, setAutoFollow] = useState(true);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const isTerminal = !!run && TERMINAL.has(run.state);
  const toolCount = events.filter((event) => event.event_type === "tool_call").length;
  const incompletePhase = [...phases].reverse().find((phase) => phase.started && !phase.finished);
  const failureEvent = [...events].reverse().find((event) => event.event_type === "run_error");
  const failureText = run?.error || failureEvent?.message;
  const inferredFailurePhase = run?.state === "failed"
    ? run.end_reason?.startsWith("github_") || /IssueFetchError|GitHub API/i.test(failureText ?? "")
      ? "fetching_issue"
      : run.end_reason === "commit_not_found" || run.end_reason === "repository_clone_failed"
        ? "snapshot"
        : run.end_reason === "model_error" ? "agent" : undefined
    : undefined;
  const failurePhase = incompletePhase?.name ?? inferredFailurePhase;

  useEffect(() => {
    if (autoFollow && run && !TERMINAL.has(run.state) && scrollRef.current?.scrollTo) scrollRef.current.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [events.length, autoFollow, run?.state]);

  return <section className="panel panel--trace">
    <div className="panel-heading"><div><span className="eyebrow">02 / 实时执行</span><h2><Icon name="terminal" size={22} />Agent 调查轨迹</h2></div>{run && <StatusBadge value={run.outcome ?? run.state} />}</div>
    {run ? <>
      <div className="trace-toolbar">
        <div><span>当前阶段</span><strong>{run.state === "failed" && failurePhase ? `失败于${phaseLabel(failurePhase)}` : phaseLabel(run.phase)}</strong></div>
        <div><span>Agent Step</span><strong>{steps.length || "—"}</strong></div>
        <div><span>工具调用</span><strong>{report?.metrics?.tool_calls ?? toolCount}</strong></div>
        <button className={`quiet-button ${autoFollow ? "is-on" : ""}`} type="button" onClick={() => setAutoFollow((current) => !current)} aria-pressed={autoFollow}>{autoFollow ? "自动跟随：开" : "自动跟随：关"}</button>
      </div>
      <div className="trace-scroll" ref={scrollRef} onClick={(event) => { if (!isTerminal && (event.target as HTMLElement).closest(".step-card summary, .tool-card summary")) setAutoFollow(false); }} onScroll={(event) => { const node = event.currentTarget; if (node.scrollHeight - node.scrollTop - node.clientHeight > 120 && !isTerminal) setAutoFollow(false); }}>
        {phases.length > 0 && <div className="phase-list"><h3>调查阶段 <span>来自实际运行事件</span></h3>{phases.map((phase) => {
          const state = phase.finished ? "complete" : isTerminal ? run.state === "cancelled" ? "cancelled" : "failed" : "active";
          return <div className={`phase-row phase-row--${state}`} key={phase.name}>
            <span className="phase-marker"><Icon name={phase.finished ? "check" : state === "active" ? "clock" : "warning"} size={18} /></span>
            <span className="phase-icon"><Icon name={phaseIcons[phase.name] ?? "list"} size={18} /></span>
            <div className="phase-copy"><strong>{phaseLabel(phase.name)}</strong>{phase.indexEvent?.message && <small>{phase.indexEvent.message}</small>}{phase.details?.map((detail) => <small key={detail.sequence}>{eventLabel(detail)}：{statusLabel(detail.result_status ?? "")}{detail.message ? ` · ${detail.message}` : ""}{detail.duration_ms != null ? ` · ${formatDuration(detail.duration_ms)}` : ""}</small>)}</div>
            <span className="phase-time">{phase.finished ? elapsedBetween(phase.started?.timestamp, phase.finished.timestamp) : state === "active" ? "执行中" : state === "cancelled" ? "已取消" : "未完成"}</span>
          </div>;
        })}</div>}
        {steps.length > 0 && <div className="steps-list"><h3>Agent 多轮调查 <span>{steps.length} 轮真实模型决策</span></h3>{steps.map((step, index) => <InvestigationStep key={step.number} step={step} isLast={index === steps.length - 1} terminal={isTerminal} />)}</div>}
        {events.length === 0 && !isTerminal && <div className="timeline-empty"><Icon name="clock" size={22} /><p>{run.state === "queued" ? "任务排队中，等待执行事件。" : "任务已启动，正在准备执行事件…"}</p></div>}
        {(run.state === "failed" || run.state === "interrupted") && <div className="trace-failure" role="alert"><Icon name="warning" size={18} /><div><strong>{run.state === "interrupted" ? "调查执行中断" : "调查执行失败"}</strong><p>{failureMessage(failureText, run.end_reason)}</p><small>阶段：{failurePhase ? phaseLabel(failurePhase) : phaseLabel(run.phase)}{run.end_reason ? ` · ${run.end_reason}` : ""}</small></div></div>}
        {isTerminal && <div className={`timeline-end timeline-end--${run.outcome ?? run.state}`}><Icon name={run.outcome === "completed" ? "check" : "warning"} size={18} /><span>调查结束：{statusLabel(run.outcome ?? run.state)}{run.end_reason && <small> · {run.end_reason}</small>}</span></div>}
      </div>
      {!isTerminal && <div className="panel-footer"><span>事件按 sequence 去重；断线后可自动重放。</span><button className="danger-button" type="button" onClick={onCancel} disabled={run.state === "cancelling"}><Icon name="stop" size={15} />{run.state === "cancelling" ? "正在取消" : "取消调查"}</button></div>}
    </> : <div className="panel-empty"><Icon name="terminal" size={30} /><h3>尚未选择调查</h3><p>提交 Issue 或选择历史任务，查看真实 Agent 步骤与工具轨迹。</p></div>}
  </section>;
}

import type { TraceEvent } from "./api/client";

export interface TimelineItem {
  event: TraceEvent;
  result?: TraceEvent;
}

export interface PhaseTrace {
  name: string;
  started?: TraceEvent;
  finished?: TraceEvent;
  indexEvent?: TraceEvent;
  details?: TraceEvent[];
}

export interface ToolTrace {
  call: TraceEvent;
  result?: TraceEvent;
  ordinal: number;
}

export interface AgentStepTrace {
  number: number;
  started: TraceEvent;
  last: TraceEvent;
  modelResponse?: TraceEvent;
  tools: ToolTrace[];
  notes: TraceEvent[];
}

export function buildTraceView(events: TraceEvent[]): { phases: PhaseTrace[]; steps: AgentStepTrace[] } {
  const phases = new Map<string, PhaseTrace>();
  const steps = new Map<number, AgentStepTrace>();
  let toolOrdinal = 0;
  for (const event of [...events].sort((a, b) => a.sequence - b.sequence)) {
    if (event.event_type === "phase" && event.message) {
      const phase = phases.get(event.message) ?? { name: event.message };
      if (event.result_status === "started") phase.started = event;
      if (event.result_status === "completed") phase.finished = event;
      phases.set(event.message, phase);
    }
    if (event.event_type === "retrieval_index") {
      const phase = phases.get("indexing") ?? { name: "indexing" };
      phase.indexEvent = event;
      phases.set("indexing", phase);
    }
    const phaseForDetail = event.event_type === "snapshot_cache" ? "snapshot"
      : ["bm25_index", "dense_index", "dense_index_progress", "dense_model", "initial_retrieval"].includes(event.event_type)
        ? "indexing" : null;
    if (phaseForDetail && (event.result_status !== "started" || event.event_type === "dense_index")) {
      const phase = phases.get(phaseForDetail) ?? { name: phaseForDetail };
      phase.details = event.event_type === "dense_index_progress"
        ? [...(phase.details ?? []).filter((item) => item.event_type !== "dense_index_progress"), event]
        : [...(phase.details ?? []), event];
      phases.set(phaseForDetail, phase);
    }
    if (event.event_type === "agent_step") {
      steps.set(event.step, { number: event.step, started: event, last: event, tools: [], notes: [] });
      continue;
    }
    const step = steps.get(event.step);
    if (!step) continue;
    if (!["phase", "run_finished", "retrieval_index"].includes(event.event_type)) step.last = event;
    if (event.event_type === "model_response") step.modelResponse = event;
    if (event.event_type === "tool_call") step.tools.push({ call: event, ordinal: ++toolOrdinal });
    if (event.event_type === "tool_result") {
      const pending = [...step.tools].reverse().find((tool) => !tool.result && tool.call.tool_name === event.tool_name);
      if (pending) pending.result = event;
    }
    if (["budget_reminder", "finalization_started", "assistant_message", "draft_validation"].includes(event.event_type)) step.notes.push(event);
  }
  return { phases: [...phases.values()], steps: [...steps.values()] };
}

export function mergeTraceEvents(current: TraceEvent[], incoming: TraceEvent[]): TraceEvent[] {
  const bySequence = new Map(current.map((event) => [event.sequence, event]));
  for (const event of incoming) bySequence.set(event.sequence, event);
  return [...bySequence.values()].sort((left, right) => left.sequence - right.sequence);
}

export function groupTraceEvents(events: TraceEvent[]): TimelineItem[] {
  const items: TimelineItem[] = [];
  for (const event of events) {
    const previous = items.at(-1);
    if (event.event_type === "tool_result"
      && previous?.event.event_type === "tool_call"
      && previous.event.tool_name === event.tool_name
      && previous.result === undefined) {
      previous.result = event;
    } else {
      items.push({ event });
    }
  }
  return items;
}

export function eventLabel(event: TraceEvent): string {
  if (event.event_type === "phase") return phaseLabel(event.message ?? "");
  if (event.event_type === "tool_call" || event.event_type === "tool_result") {
    return event.tool_name ?? "tool";
  }
  return ({
    run_started: "调查启动",
    run_finished: "调查结束",
    agent_step: "Agent 调查轮次",
    model_request: "请求模型",
    model_response: "模型响应",
    token_usage: "Token 用量",
    assistant_message: "Agent 消息",
    retrieval_index: "代码索引",
    snapshot_cache: "仓库快照缓存",
    bm25_index: "BM25 索引",
    dense_index: "Dense 索引",
    dense_model: "Dense 模型",
    dense_index_progress: "Dense 编码",
    initial_retrieval: "初始代码召回",
    budget_reminder: "收尾预算提醒",
    finalization_started: "生成最终报告",
    draft_validation: "报告格式校验",
    tool_call: "工具调用",
    tool_result: "工具结果",
    snapshot_failed: "仓库准备失败",
  } as Record<string, string>)[event.event_type] ?? event.event_type;
}

export function phaseLabel(value: string): string {
  return ({
    accepted: "已受理",
    fetching_issue: "获取 Issue",
    snapshot: "准备仓库快照",
    manifest: "扫描授权文件",
    indexing: "构建代码索引",
    agent: "Agent 正在调查",
    evidence_validation: "验证源码证据",
    reporting: "生成调查报告",
    finished: "已结束",
  } as Record<string, string>)[value] ?? value;
}

export function statusLabel(value: string): string {
  return ({
    queued: "排队中",
    running: "运行中",
    cancelling: "正在取消",
    cancelled: "已取消",
    succeeded: "调查完成",
    failed: "执行失败",
    interrupted: "运行中断",
    completed: "调查完成",
    insufficient_evidence: "证据不足",
    step_limit: "达到调查限制",
    loop_stalled: "重复搜索已停止",
    model_error: "模型错误",
    tool_error: "工具错误",
    started: "开始",
    loading: "加载中",
    ok: "成功",
    error: "错误",
    denied: "已拒绝",
    built: "已构建",
    cache_hit: "命中缓存",
    snapshot_cache_hit: "命中缓存",
    snapshot_cache_miss: "首次构建",
    snapshot_rebuilt: "损坏后重建",
    loaded: "已加载",
    encoding: "编码中",
    unavailable: "不可用",
    bm25: "BM25 生效",
    dense: "Dense 生效",
    hybrid: "Hybrid 生效",
    received: "已接收",
    recorded: "已记录",
  } as Record<string, string>)[value] ?? value;
}

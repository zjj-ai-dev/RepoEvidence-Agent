import { describe, expect, it } from "vitest";
import { buildTraceView, eventLabel, groupTraceEvents, mergeTraceEvents, statusLabel } from "./events";

describe("trace event handling", () => {
  it("deduplicates replayed events by stable sequence", () => {
    const base = [{ sequence: 2, event_type: "agent_step" }] as never[];
    const merged = mergeTraceEvents(base, [
      { sequence: 1, event_type: "phase", message: "snapshot" },
      { sequence: 2, event_type: "agent_step" },
    ] as never[]);
    expect(merged.map((event) => event.sequence)).toEqual([1, 2]);
  });

  it("uses the real phase or tool name as its label", () => {
    expect(eventLabel({ sequence: 1, event_type: "phase", message: "indexing" } as never)).toBe(
      "构建代码索引",
    );
    expect(eventLabel({ sequence: 2, event_type: "tool_call", tool_name: "grep" } as never)).toBe(
      "grep",
    );
  });

  it("pairs a real tool call with its result for one expandable timeline item", () => {
    const items = groupTraceEvents([
      { sequence: 1, event_type: "tool_call", tool_name: "read", arguments_summary: { path: "a.py" } },
      { sequence: 2, event_type: "tool_result", tool_name: "read", message: "source", duration_ms: 42 },
      { sequence: 3, event_type: "agent_step" },
    ] as never[]);
    expect(items).toHaveLength(2);
    expect(items[0].result?.message).toBe("source");
    expect(statusLabel("step_limit")).toBe("达到调查限制");
    expect(statusLabel("insufficient_evidence")).toBe("证据不足");
    expect(statusLabel("model_error")).toBe("模型错误");
    expect(statusLabel("cancelled")).toBe("已取消");
  });

  it("builds stages and groups repeated tools by the real agent step", () => {
    const trace = buildTraceView([
      { sequence: 7, event_type: "tool_result", step: 1, tool_name: "grep", message: "second", duration_ms: 20 },
      { sequence: 1, event_type: "phase", step: 0, message: "snapshot", result_status: "started" },
      { sequence: 2, event_type: "phase", step: 0, message: "snapshot", result_status: "completed" },
      { sequence: 3, event_type: "agent_step", step: 1 },
      { sequence: 4, event_type: "tool_call", step: 1, tool_name: "grep", arguments_summary: { query: "first" } },
      { sequence: 5, event_type: "tool_result", step: 1, tool_name: "grep", message: "first", duration_ms: 10 },
      { sequence: 6, event_type: "tool_call", step: 1, tool_name: "grep", arguments_summary: { query: "second" } },
      { sequence: 8, event_type: "agent_step", step: 2 },
      { sequence: 9, event_type: "tool_call", step: 2, tool_name: "read" },
    ] as never[]);
    expect(trace.phases[0].started?.sequence).toBe(1);
    expect(trace.phases[0].finished?.sequence).toBe(2);
    expect(trace.steps.map((step) => step.number)).toEqual([1, 2]);
    expect(trace.steps[0].tools.map((tool) => tool.result?.message)).toEqual(["first", "second"]);
    expect(trace.steps[1].tools[0].result).toBeUndefined();
  });
});

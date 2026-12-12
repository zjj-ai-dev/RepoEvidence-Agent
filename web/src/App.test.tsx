import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import App from "./App";

class MockEventSource {
  onmessage: ((event: MessageEvent) => void) | null = null;
  constructor(_url: string) {}
  addEventListener() {}
  close() {}
}

beforeEach(() => {
  vi.stubGlobal("EventSource", MockEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  window.history.replaceState(null, "", "/");
});

describe("investigation workbench", () => {
  it("shows honest empty states when there are no saved runs", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, json: async () => ({ items: [] }) })));
    const { container } = render(<App />);
    expect(container.querySelector(".brand-github")).not.toBeNull();
    expect(container.querySelector(".brand-divider")).not.toBeNull();
    expect(container.querySelector(".brand-logo")?.textContent).toBe("RE");
    expect(container.querySelector(".brand strong")?.textContent).toBe("RepoEvidence");
    expect(container.querySelector(".brand strong")?.textContent).not.toContain("Agent");
    expect(container.querySelector(".form-field--repo svg path")?.getAttribute("fill")).toBe("currentColor");
    await waitFor(() => expect(screen.getByText("本地暂无调查记录。提交 Issue 后会显示在这里。")).toBeDefined());
    expect(screen.getByText("尚未选择调查")).toBeDefined();
    expect(screen.getByText("暂无调查报告")).toBeDefined();
  });

  it("loads persisted run history and presents the real input form", async () => {
    const persistedRun = {
      run_id: "20261211T000000Z-aaaaaaaaaa",
      state: "failed",
      phase: "finished",
      created_at: "2026-12-11T00:00:00Z",
      updated_at: "2026-12-11T00:00:00Z",
      repository_url: "https://github.com/example/project.git",
      commit: "a".repeat(40),
      issue_kind: "text",
      issue_reference: "Persisted issue",
      end_reason: "worker_error",
      error: "IssueFetchError: GitHub API rate limit exceeded",
      last_sequence: 0,
      report_available: false,
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => ({
      ok: true,
      json: async () => url.endsWith("/investigations") ? { items: [persistedRun] } : persistedRun,
    })));

    render(<App />);

    expect(screen.getByLabelText("GitHub 仓库 URL")).toBeDefined();
    expect(screen.getByLabelText("固定 Commit SHA")).toBeDefined();
    expect(screen.getByText("开始调查")).toBeDefined();
    await waitFor(() => expect(screen.getByText("Persisted issue")).toBeDefined());
    expect(screen.getAllByText("执行失败").length).toBeGreaterThan(0);
    expect(await screen.findByText("调查执行失败")).toBeDefined();
    expect(screen.getAllByText(/GitHub API 触发限流/)).toHaveLength(2);
    expect(screen.getByText("失败于获取 Issue")).toBeDefined();
    expect(screen.getByText("阶段：获取 Issue · worker_error")).toBeDefined();
    expect(screen.getByText("调查失败，报告未生成")).toBeDefined();
    expect(screen.queryByText(/正在等待真实执行事件/)).toBeNull();
  });
});

export function repoName(url: string): string {
  const match = url.match(/github\.com\/([^/?#]+\/[^/?#]+?)(?:\.git)?\/?$/i);
  return match?.[1] ?? url;
}

export function shortCommit(commit?: string | null): string {
  return commit ? commit.slice(0, 9) : "—";
}

export function formatDuration(milliseconds?: number | null): string {
  if (milliseconds == null || !Number.isFinite(milliseconds)) return "—";
  if (milliseconds < 1000) return `${Math.round(milliseconds)} ms`;
  const seconds = milliseconds / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} 秒`;
  return `${Math.floor(seconds / 60)} 分 ${Math.round(seconds % 60)} 秒`;
}

export function elapsedBetween(start?: string | null, end?: string | null): string {
  if (!start || !end) return "—";
  const elapsed = Date.parse(end) - Date.parse(start);
  return elapsed >= 0 && Number.isFinite(elapsed) ? formatDuration(elapsed) : "—";
}

export function failureMessage(error?: string | null, endReason?: string | null): string {
  const detail = (error ?? "").replace(/^[A-Za-z0-9_.]+:\s*/, "").trim();
  if (endReason === "github_issue_not_found" || /HTTP 404|not found or not publicly accessible/i.test(detail)) {
    return "未找到该 Issue，或该 Issue 不是公开可访问的内容。";
  }
  if (endReason === "github_network_error") {
    return "连接 GitHub 失败。请检查容器的 DNS、TLS、网络连接或请求超时。";
  }
  if (endReason === "github_auth_failed") {
    return "GitHub API 认证失败（HTTP 401）。请检查后端自己的 GITHUB_TOKEN 配置。";
  }
  if (endReason === "github_forbidden") {
    return "GitHub 拒绝访问该 Issue（HTTP 403）。请确认仓库和 Issue 公开可读。";
  }
  if (endReason === "github_http_error") {
    return `GitHub API 返回非成功状态：${detail || "请检查 Issue 地址和 GitHub 服务状态。"}`;
  }
  if (endReason === "github_invalid_response" || endReason === "issue_url_is_pull_request") {
    return endReason === "issue_url_is_pull_request"
      ? "提供的链接指向 Pull Request，请改用 GitHub Issue 链接。"
      : "GitHub 返回的数据格式不完整，暂时无法读取 Issue。";
  }
  if (endReason === "github_rate_limit" || /rate limit exceeded/i.test(detail)) {
    const metadata = detail.match(/\(([^)]+)\)/)?.[1];
    return `GitHub API 触发限流${metadata ? `（${metadata}）` : ""}。匿名配额恢复后可重试，或在后端配置自己的 GITHUB_TOKEN。`;
  }
  if (endReason === "issue_repository_mismatch" || /Issue URL and repository URL/i.test(detail)) {
    return "Issue 链接与仓库 URL 不属于同一仓库，请检查输入。";
  }
  if (/HTTP 404|not found or not publicly accessible/i.test(detail)) {
    return "未找到该 Issue，或该 Issue 不是公开可访问的内容。";
  }
  if (/network request failed|URLError|TimeoutError|timed out/i.test(detail)) {
    return "连接 GitHub 失败。请检查容器的 DNS、TLS、网络连接或请求超时。";
  }
  if (/invalid JSON|missing Issue title\/body/i.test(detail)) {
    return "GitHub 返回的数据格式不完整，暂时无法读取 Issue。";
  }
  if (/pull request, not an Issue/i.test(detail)) {
    return "提供的链接指向 Pull Request，请改用 GitHub Issue 链接。";
  }
  if (/model|provider|completion|openai|api request/i.test(detail)) {
    return `模型请求失败：${detail || "后端未提供进一步说明。"}`;
  }
  if (endReason === "commit_not_found" || /Unable to resolve revision to a commit/i.test(detail)) {
    return "在仓库中找不到指定的 Commit，请确认 SHA 存在且属于该仓库。";
  }
  if (endReason === "repository_clone_failed" || /GitCommandError|fatal: unable to access/i.test(detail)) {
    return `仓库克隆或 Snapshot 准备失败：${detail || "请检查仓库访问和容器网络。"}`;
  }
  if (endReason === "model_error") {
    return `模型请求失败：${detail || "模型服务返回错误或请求预算已用尽。"}`;
  }
  if (endReason === "service_restart") {
    return "服务重启时任务尚未完成，任务已标记为中断。";
  }
  if (endReason?.includes("cancelled") || endReason === "user_cancelled") {
    return "调查已取消。";
  }
  if (endReason === "tool_error") {
    return `只读工具执行失败：${detail || "请检查 Agent Trace 中的工具结果。"}`;
  }
  if (endReason === "request_timeout") return "任务超过请求时限，已停止执行。";
  if (endReason === "worker_error") {
    return `任务准备或执行失败：${detail || "后端未提供进一步说明。"}`;
  }
  return detail || "任务未能完成，后端没有提供进一步错误说明。";
}

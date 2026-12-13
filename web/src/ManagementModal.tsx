import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { Workspace, WorkspaceInvestigation } from "./api/client";
import { Icon } from "./Icon";

export type ManagementModalState =
  | { type: "create-workspace" }
  | { type: "rename-workspace"; workspace: Workspace }
  | { type: "rename-investigation"; investigation: WorkspaceInvestigation }
  | { type: "delete-workspace"; workspace: Workspace }
  | { type: "delete-investigation"; investigation: WorkspaceInvestigation }
  | { type: "rerun" };

export type ModalValue = { repository_url?: string; name?: string };

function repositoryParts(value: string): string[] {
  try {
    const parsed = new URL(value.trim());
    if (parsed.protocol !== "https:" || parsed.hostname !== "github.com" || parsed.username || parsed.password || parsed.port || parsed.search || parsed.hash) return [];
    const parts = parsed.pathname.split("/").filter(Boolean);
    if (parts.length !== 2 || !parts.every((part) => /^[A-Za-z0-9_.-]+$/.test(part))) return [];
    return parts;
  } catch { return []; }
}

function errorText(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error);
  if (/Failed to fetch|NetworkError|Load failed/i.test(message)) return "无法连接本地服务，请检查 Docker 容器状态。";
  if (/queue|429|capacity|busy/i.test(message)) return "调查队列已满，请稍后重试。";
  if (/409|active|运行中/i.test(message)) return "该调查仍在运行，请等待任务结束后再操作。";
  if (/422|invalid|validation/i.test(message)) return `输入未通过校验：${message}`;
  return `操作失败：${message}`;
}

function titleFor(state: ManagementModalState) {
  switch (state.type) {
    case "create-workspace": return ["新建工作区", "为 GitHub 仓库创建独立的调查空间。", "repo"] as const;
    case "rename-workspace": return ["重命名工作区", "仅修改显示名称，不改变仓库地址。", "code"] as const;
    case "rename-investigation": return ["重命名调查", "仅修改显示名称，不改变调查内容。", "code"] as const;
    case "delete-workspace": return ["删除工作区", "工作区及其调查记录将从列表隐藏，底层文件保留。", "warning"] as const;
    case "delete-investigation": return ["删除调查", "调查记录将从列表隐藏，报告和 Trace 文件保留。", "warning"] as const;
    case "rerun": return ["确认重新调查", "", "history"] as const;
  }
}

export function ManagementModal({ state, onClose, onSubmit }: {
  state: ManagementModalState | null;
  onClose: () => void;
  onSubmit: (value: ModalValue) => Promise<void>;
}) {
  const [repositoryUrl, setRepositoryUrl] = useState("");
  const [name, setName] = useState("");
  const [nameEdited, setNameEdited] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialog = useRef<HTMLDivElement>(null);
  const initialFocus = useRef<HTMLInputElement | HTMLButtonElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;

  useEffect(() => {
    if (!state) return;
    setBusy(false);
    setError(null);
    setRepositoryUrl("");
    setName(state.type === "rename-workspace" ? state.workspace.name : state.type === "rename-investigation" ? state.investigation.name : "");
    setNameEdited(state.type.startsWith("rename"));
  }, [state]);

  useEffect(() => {
    if (!state) return;
    const previous = document.activeElement as HTMLElement | null;
    const frame = window.requestAnimationFrame(() => initialFocus.current?.focus());
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) { event.preventDefault(); closeRef.current(); return; }
      if (event.key !== "Tab" || !dialog.current) return;
      const items = [...dialog.current.querySelectorAll<HTMLElement>("button:not(:disabled),input:not(:disabled),[tabindex='0']")];
      if (!items.length) return;
      const first = items[0]; const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => { window.cancelAnimationFrame(frame); document.removeEventListener("keydown", onKeyDown); previous?.focus(); };
  }, [state, busy]);

  if (!state) return null;
  const [title, subtitle, icon] = titleFor(state);
  const isDelete = state.type.startsWith("delete");
  const close = () => { if (!busy) onClose(); };

  const perform = async () => {
    setError(null);
    let value: ModalValue = {};
    if (state.type === "create-workspace") {
      const parts = repositoryParts(repositoryUrl);
      if (!parts.length) { setError("请输入有效的 https://github.com/owner/repo 仓库地址。"); return; }
      const inferred = parts[1].replace(/\.git$/i, "");
      const finalName = (name.trim() || inferred).trim();
      if (!finalName || finalName.length > 120) { setError("工作区名称需为 1 至 120 个字符。"); return; }
      value = { repository_url: repositoryUrl.trim(), name: finalName };
    } else if (state.type === "rename-workspace" || state.type === "rename-investigation") {
      const finalName = name.trim();
      const max = state.type === "rename-workspace" ? 120 : 160;
      if (!finalName || finalName.length > max) { setError(`名称需为 1 至 ${max} 个字符。`); return; }
      value = { name: finalName };
    }
    setBusy(true);
    try { await onSubmit(value); onClose(); }
    catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  };
  const handleSubmit = (event: FormEvent) => { event.preventDefault(); void perform(); };
  const targetName = state.type === "delete-workspace" ? state.workspace.name : state.type === "delete-investigation" ? state.investigation.name : "";
  const actionLabel = isDelete ? "确认删除" : state.type === "rerun" ? "确认重新调查" : state.type === "create-workspace" ? "创建工作区" : "保存";

  return <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) close(); }}>
    <div className="management-modal" ref={dialog} role="dialog" aria-modal="true" aria-labelledby="management-modal-title">
      <form onSubmit={handleSubmit}>
        <header className="management-modal__header">
          <span className={`management-modal__icon ${isDelete ? "is-danger" : ""}`}><Icon name={icon} size={22} /></span>
          <div><h2 id="management-modal-title">{title}</h2>{subtitle && <p>{subtitle}</p>}</div>
          <button ref={(node) => { if (state.type !== "create-workspace" && state.type !== "rename-workspace" && state.type !== "rename-investigation" && state.type !== "rerun") initialFocus.current = node; }} className="icon-button" type="button" aria-label="关闭弹窗" onClick={close} disabled={busy}><Icon name="x" size={18} /></button>
        </header>

        {state.type === "create-workspace" && <div className="management-modal__body">
          <label className="modal-field"><span>GitHub 仓库 URL <b>*</b></span><input ref={(node) => { initialFocus.current = node; }} autoComplete="url" value={repositoryUrl} onChange={(event) => { const next = event.target.value; setRepositoryUrl(next); if (!nameEdited) { const parts = repositoryParts(next); setName(parts[1]?.replace(/\.git$/i, "") ?? ""); } }} placeholder="https://github.com/owner/repo.git" /></label>
          <label className="modal-field"><span>工作区名称</span><input value={name} maxLength={120} onChange={(event) => { setName(event.target.value); setNameEdited(true); }} placeholder="默认使用仓库名称" /></label>
          <div className="modal-note"><Icon name="list" size={17} /><span>每个工作区固定对应一个 GitHub 仓库，可以在其中使用不同的 Commit 和 Issue 发起多次调查。</span></div>
        </div>}

        {(state.type === "rename-workspace" || state.type === "rename-investigation") && <div className="management-modal__body">
          <label className="modal-field"><span>{state.type === "rename-workspace" ? "工作区名称" : "调查名称"}</span><input ref={(node) => { initialFocus.current = node; }} value={name} maxLength={state.type === "rename-workspace" ? 120 : 160} onChange={(event) => setName(event.target.value)} /></label>
        </div>}
        {state.type === "delete-workspace" && <div className="management-modal__body"><p className="modal-question">确定删除 <strong>{targetName}</strong> 工作区吗？</p><p className="modal-muted">其下的 {state.workspace.investigation_count} 条调查记录将一并从列表移除，底层文件暂时保留。</p></div>}
        {state.type === "delete-investigation" && <div className="management-modal__body"><p className="modal-question">确定删除调查 <strong>{targetName}</strong> 吗？</p><p className="modal-muted">该记录将从历史列表隐藏，报告、Trace 和快照文件暂时保留。</p></div>}
        {state.type === "rerun" && <div className="management-modal__body"><p className="modal-question">重新调查将使用当前填写的参数再次执行。成功后更新当前调查结果，不新增调查记录；如果失败，保留之前的成功报告。</p></div>}
        {error && <div className="modal-error" role="alert"><Icon name="warning" size={16} />{error}</div>}
        <footer className="management-modal__footer">
          <button className="button button--neutral" type="button" onClick={close} disabled={busy}>取消</button>
          <button ref={(node) => { if (state.type === "rerun" || isDelete) initialFocus.current = node; }} className={`button ${isDelete ? "button--danger-solid" : "button--green-solid"}`} type={state.type === "create-workspace" || state.type === "rename-workspace" || state.type === "rename-investigation" ? "submit" : "button"} disabled={busy} onClick={state.type === "create-workspace" || state.type === "rename-workspace" || state.type === "rename-investigation" ? undefined : () => void perform()}>{busy ? "正在处理…" : actionLabel}</button>
        </footer>
      </form>
    </div>
  </div>;
}

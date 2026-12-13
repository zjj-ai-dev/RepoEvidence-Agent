import type { Workspace, WorkspaceInvestigation } from "./api/client";
import { Icon } from "./Icon";
import { StatusBadge } from "./StatusBadge";

type Props = {
  workspaces: Workspace[];
  investigations: WorkspaceInvestigation[];
  selectedWorkspaceId: string | null;
  selectedInvestigationId: string | null;
  expandedIds: Set<string>;
  onExpand: (id: string) => void;
  onSelectWorkspace: (id: string) => void;
  onSelectInvestigation: (item: WorkspaceInvestigation) => void;
  onNewWorkspace: () => void;
  onNewInvestigation: (workspaceId: string) => void;
  onRenameWorkspace: (workspace: Workspace) => void;
  onDeleteWorkspace: (workspace: Workspace) => void;
  onOpenRepository: (workspace: Workspace) => void;
  onRenameInvestigation: (item: WorkspaceInvestigation) => void;
  onDownload: (item: WorkspaceInvestigation, format: "md" | "json") => void;
  onRerun: (item: WorkspaceInvestigation) => void;
  onCancel: (item: WorkspaceInvestigation) => void;
  onDeleteInvestigation: (item: WorkspaceInvestigation) => void;
};

const ACTIVE = new Set(["queued", "running", "cancelling"]);

export function WorkspaceSidebar(props: Props) {
  const currentRuns = props.selectedWorkspaceId
    ? props.investigations.filter((item) => item.workspace_id === props.selectedWorkspaceId)
    : [];
  return <aside className="workspace-sidebar panel" aria-label="工作区与调查历史">
    <div className="sidebar-heading">
      <div><span className="eyebrow">项目导航</span><h2><Icon name="layers" size={20} />工作区</h2></div>
      <button className="button button--compact button--green-outline" type="button" onClick={props.onNewWorkspace}>＋ 新建</button>
    </div>
    <p className="sidebar-help">每个工作区固定对应一个 GitHub 仓库，可在其中管理多次独立调查。</p>
    <div className="workspace-tree">
      {props.workspaces.length === 0 && <div className="sidebar-empty">暂无工作区。新建一个仓库工作区即可开始调查。</div>}
      {props.workspaces.map((workspace) => {
        const active = workspace.id === props.selectedWorkspaceId;
        const expanded = props.expandedIds.has(workspace.id);
        return <section className={`workspace-tree__item ${active ? "is-current" : ""}`} key={workspace.id}>
          <div className="workspace-tree__row">
            <button className="workspace-tree__select" type="button" onClick={() => { props.onSelectWorkspace(workspace.id); props.onExpand(workspace.id); }} aria-expanded={expanded}>
              <Icon name="github" size={19} />
              <span className="workspace-tree__text"><strong title={workspace.name}>{workspace.name}</strong><small>{workspace.investigation_count} 次调查</small></span>
            </button>
            <details className="context-menu"><summary aria-label={`${workspace.name} 工作区菜单`}>···</summary><div className="context-menu__items">
              <button type="button" onClick={() => props.onNewInvestigation(workspace.id)}>新建调查</button>
              <button type="button" onClick={() => props.onRenameWorkspace(workspace)}>重命名</button>
              <button type="button" onClick={() => props.onOpenRepository(workspace)}>打开 GitHub 仓库</button>
              <button className="is-danger" type="button" onClick={() => props.onDeleteWorkspace(workspace)}>删除工作区</button>
            </div></details>
          </div>
          {active && expanded && <div className="workspace-tree__children">
            <button className="tree-new-run" type="button" onClick={() => props.onNewInvestigation(workspace.id)}>＋ 在此工作区新建调查</button>
            {currentRuns.map((item) => <div className={`run-tree-row ${item.investigation_id === props.selectedInvestigationId ? "is-selected" : ""}`} key={item.investigation_id}>
              <button className="run-tree-row__select" type="button" onClick={() => props.onSelectInvestigation(item)}>
                <span className={`run-tree-dot run-tree-dot--${item.state}`} aria-hidden="true" />
                <span className="run-tree-row__text"><strong title={item.name}>{item.name}</strong><small>{new Date(item.created_at).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })} · <StatusBadge value={item.outcome ?? item.state} /></small></span>
              </button>
              <details className="context-menu context-menu--run"><summary aria-label={`${item.name} 调查菜单`}>···</summary><div className="context-menu__items">
                <button type="button" onClick={() => props.onRenameInvestigation(item)}>重命名</button>
                <button type="button" onClick={() => props.onRerun(item)}>按原参数重新调查</button>
                {item.report_available && <><button type="button" onClick={() => props.onDownload(item, "md")}>下载 Markdown 报告</button><button type="button" onClick={() => props.onDownload(item, "json")}>下载 JSON 报告</button></>}
                {ACTIVE.has(item.state) && <button type="button" onClick={() => props.onCancel(item)}>取消调查</button>}
                <button className="is-danger" type="button" onClick={() => props.onDeleteInvestigation(item)}>删除调查</button>
              </div></details>
            </div>)}
            {currentRuns.length === 0 && <p className="tree-empty">此工作区还没有调查</p>}
            {currentRuns.length > 0 && <div className="tree-count"><Icon name="clock" size={13} />{currentRuns.length} 条调查记录</div>}
          </div>}
        </section>;
      })}
    </div>
    <div className="sidebar-footer">仅展示本机保存的工作区与调查记录</div>
  </aside>;
}

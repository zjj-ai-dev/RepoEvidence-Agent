# RepoEvidence Docker Compose

在项目根目录使用 Docker Desktop。两个服务位于独立的 `repoevidence`
Compose 项目和网络：`frontend` 发布 `127.0.0.1:8002:80`，`backend` 只在
内部暴露 8000。Nginx 对 `/api/` 保留路径代理并关闭缓冲，SSE 可持续读取。

## 配置

Workspace/Run 元数据使用独立的 Compose 命名卷 database，容器路径为
/data/db/repoevidence.db。SQLite 不运行独立容器。数据库与 snapshots、indexes、
results 等卷分别挂载；容器重建不会清除工作区名称或软删除标记。

`compose.yaml` 的 backend 明确使用 `env_file: ./env.docker`。该文件已被
`.gitignore` 排除。若新环境尚无该文件，以 `env.docker.example` 为模板创建，
在本机填入本项目的 API Key、Base URL 和模型名称。保留非敏感路径配置：

- `REPOEVIDENCE_SNAPSHOTS_ROOT=/data/snapshots`
- `REPOEVIDENCE_INDEX_CACHE_ROOT=/data/indexes`
- `REPOEVIDENCE_MODEL_CACHE_ROOT=/data/models`
- `REPOEVIDENCE_RESULTS_ROOT=/data/results`

后端启动入口先校验三个必需模型变量；缺失时进程会明确失败，不对外提供
“健康但无法调查”的假状态。项目 `.env` 仅供本地开发，`.dockerignore` 和
`web/.dockerignore` 均排除凭据文件、虚拟环境、结果与缓存。没有 build ARG 密钥。

## 构建与检查

```powershell
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
```

```powershell
Invoke-RestMethod http://localhost:8002/api/v1/health
```

不要将 `docker compose config` 的完整输出复制到日志，它会包含 env 文件值。
任务结果在前端历史记录中可查看；服务重启后刷新同一 `?run=<run_id>` 地址可
重放 Trace。`docker compose logs backend` 可能包含仓库路径和错误摘要，应作为
本地敏感运行资料处理。

持久化 volumes：`repoevidence_snapshots`、`repoevidence_indexes`、
`repoevidence_models`、`repoevidence_results`、`repoevidence_logs`、
`repoevidence_database`。
不要使用 `docker compose down -v`，否则会删除调查历史和引用源码。

## 本机验收记录（2026-12-13）

`repoevidence-backend-1` 与 `repoevidence-frontend-1` 均为 healthy，首页和
`/api/v1/health` 在 `localhost:8002` 返回 200。两个不同仓库的真实 Run 已完成，
报告、Trace 与历史记录仍可访问。具体调查数字见 README 的“真实 Agent 调查”。

完整 Dockerfile 曾成功构建并运行。后续报告导出修复的两次完整重建在依赖下载阶段
中断；当前本机后端镜像基于此前完整镜像添加报告路由变更，未执行一次新的从零构建
验收。新的机器运行 `docker compose up -d --build` 仍依赖 Python/PyTorch 软件源
可用；该本地增量镜像不是从零构建可重复性的证明。

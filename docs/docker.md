# RepoEvidence Docker Compose

在 `E:\RepoEvidence` 使用 Docker Desktop。两个服务位于独立的 `repoevidence`
Compose 项目和网络：`frontend` 发布 `127.0.0.1:8001:80`，`backend` 只在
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
Invoke-RestMethod http://localhost:8001/api/v1/health
```

不要将 `docker compose config` 的完整输出复制到日志，它会包含 env 文件值。
任务结果在前端历史记录中可查看；服务重启后刷新同一 `?run=<run_id>` 地址可
重放 Trace。`docker compose logs backend` 可能包含仓库路径和错误摘要，应作为
本地敏感运行资料处理。

持久化 volumes：`repoevidence_snapshots`、`repoevidence_indexes`、
`repoevidence_models`、`repoevidence_results`、`repoevidence_logs`。
不要使用 `docker compose down -v`，否则会删除调查历史和引用源码。

## 本机验收记录（2026-12-11）

`docker compose config --quiet` 和双镜像 `docker compose build` 通过。空白
`env.docker` 下执行 `docker compose up -d` 时，后端按预期拒绝启动，并明确列出
`REPOEVIDENCE_API_KEY`、`REPOEVIDENCE_BASE_URL`、`REPOEVIDENCE_MODEL` 三项缺失配置；
本项目后端已停止，避免反复重启。

宿主机 `127.0.0.1:8001` 当前被另一项目的 `auth-service-kong-1` 占用。未得到该项目
使用者确认前，不停止其容器。离线验证使用临时 18001 端口和测试占位模型配置：生产
页面与 SPA 路径均返回 200，Nginx 同源 `/api/v1/health` 返回 `ok`，历史接口可达。
五个专用卷的标记在两个独立后端容器间保持可读，随后已移除；两个镜像中未发现
`.env` 或 `env.docker` 文件。临时测试容器均已停止。此记录不是 8001 正式部署或
Docker 内真实模型调查成功的证明。

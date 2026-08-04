# RepoEvidence Architecture

## 当前架构

项目目前只有领域模型和基础工程结构。

后续第一条调用链计划为：

用户输入仓库信息
→ 校验 RepositorySpec
→ 创建本地仓库快照
→ 解析 commit SHA
→ 扫描文件
→ 生成 SnapshotManifest
→ 返回 RepositorySnapshot
# Hetero Knowledge Base

[English](README.en.md) · [从 Microsoft Store 安装](https://apps.microsoft.com/detail/9NRRD306XKD9) · [GitHub 安装包](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) · [Windows 快速入门](docs/get-started-windows.md)

Hetero Knowledge Base 是一个本地优先的多引擎知识库。把工作文档、代码和聊天记录放进同一个可检索的工作区。你和 Agent 可以搜索资料、关联跨会话证据，并在原文里核对结论。

## 能做什么

- **知识检索与引用**。索引文本、Markdown、代码、PDF、Office 文档和支持格式的聊天导出。结合关键词、语义和图关系检索，回读文件、页码、行号或聊天消息。
- **统一多模 SQL**。在一条 SQL 中组合关系筛选、向量检索和图遍历。桌面应用支持查看交互式执行计划。
- **Agent 接入与记忆**。在 DeepSeek Harness 和 ChatGPT 桌面端使用本机插件，也可让 Codex 和 Claude Code 经 MCP 检索和回读。按工作区管理读写权限，保存带证据的项目记忆。
- **维护工作区**。添加多个来源目录，按文件变化增量扫描，查看磁盘占用，并迁移或备份工作区。

源码版本为 **0.9.11**。本版加入大目录分片索引与断点续扫、图像和音视频检索，以及可选的 LLM 定向补搜和重排。商店版以商店显示的版本为准。[多模态检索指南](docs/multimodal-retrieval.md) · [媒体配置](docs/visual-evidence.md)

## Windows 安装与使用

1. 在 Microsoft Store 安装 **Hetero Knowledge Base**，或在 GitHub Release 选择 Windows x64 在线包或完整离线包。
2. 打开应用，在「数据源」添加已有的文档或代码目录，再扫描建立索引。在线版首次建立语义索引时会下载本地 E5 模型，之后复用已校验的模型。
3. 打开「知识检索」，输入资料主题，点结果中的「核对原文」。可在查询页面运行 SQL 并检查执行计划。
4. 需要让 Agent 使用知识库时，在「Agent 接入」选择宿主，按页面说明安装插件或复制远程 MCP 配置。局域网远端的 Codex 或 Claude Code 只需服务 URL 和设备凭据。

默认工作区位于当前 Windows 用户的 AppData 中。普通检索和手写 SQL 无需配置 LLM。选择使用外部模型的查询或维护功能时，授权的节选可能发送到所配置的模型。使用宿主插件时，宿主可用自己的模型处理检索结果。

## 源码和文档

- [Windows 开发环境和源码构建](docs/windows-development.md) · [Linux CLI 与服务部署](docs/linux-deployment.md)
- [Agent 接入](docs/agent-integrations.md) · [远程 MCP](docs/streamable-http-mcp.md) · [自动沉淀项目记忆](docs/automatic-agent-memory.md)
- [多模 SQL 语法](docs/multimodal-sql-agent.md) · [技术架构](docs/architecture.md) · [开发计划](docs/development-plan.md) · [文档索引](docs/README.md)

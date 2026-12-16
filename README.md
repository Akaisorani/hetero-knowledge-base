# Hetero Knowledge Base

[English](README.en.md) · [从 Microsoft Store 安装](https://apps.microsoft.com/detail/9NRRD306XKD9) · [GitHub 安装包](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) · [Windows 快速入门](docs/get-started-windows.md)

Hetero Knowledge Base 是一个本地优先的多引擎知识库。把工作文档、代码和聊天记录放进同一个可检索的工作区。你和 Agent 可以搜索资料、关联跨会话证据，并在原文里核对结论。

## 从问题回到原文

问「Atlas 大目录为什么分批索引？中断后怎么恢复？」桌面端把设计文档和恢复测试里的依据放在回答旁。点击数字引文即可核对原文。

![知识检索页展示带两条引文的回答、来源文件和关联图谱](docs/screenshots/search.png)

## 用一条 SQL 查询多个引擎

下面的查询从 SQLite 读取用户 ID，交给 LadybugDB 计算最短路径。点击计划树里的算子，可以查看 DataFusion 如何传递参数、分批执行。

![统一 SQL 工作台展示实际执行的跨引擎查询、计划树和 GraphApplyExec 详情](docs/screenshots/query-plan.png)

两张截图均来自 Windows 开发版，使用合成数据。第一张使用模拟模型演示引文交互，第二张展示本机实际执行的计划。

## 能做什么

- **知识检索与引用**。索引文本、Markdown、代码、PDF、Office 文档和支持格式的聊天导出。结合关键词、语义和图关系检索，回读文件、页码、行号或聊天消息。
- **统一多模 SQL**。在一条 SQL 中组合关系筛选、向量检索和图遍历。桌面应用支持查看交互式执行计划。
- **Agent 接入与记忆**。在 DeepSeek Harness 和 ChatGPT 桌面端使用本机插件，也可让 Codex 和 Claude Code 经 MCP 检索和回读。按工作区管理读写权限，保存带证据的项目记忆。
- **维护工作区**。添加多个来源目录，按文件变化增量扫描，查看磁盘占用，并迁移或备份工作区。

**当前源码**提供[十种工作场景模板](docs/domain-guides.md)。在「LLM 配置 → 领域知识」追加模板即可使用同义词和原文字段，无需重新索引。[长期项目记忆](docs/memory-organization.md)使用本地 E5 筛选旧记录。配置模型后，记忆整理默认开启，可能将本人的私密记忆标题和正文节选发给该服务。可在「LLM 配置」按工作区关闭。

**GitHub 1.2.0** 新增项目协作和可选的对象存储。可按项目检索、收藏和核对原文，使用内置 Agent 学习跨任务的核验方法，并追踪代码版本、题录和表格位置。还支持按项目邀请同事，共同修订带原文引用的交接记录。[团队协作](docs/team-collaboration.md) · [S3 / OSS 分片存储与只读 MCP](docs/object-storage.md) · [项目与方法使用指南](docs/adaptive-projects.md) · [验证范围与结果](docs/validation-v12.md)

同时提供大目录分片索引与断点续扫、图像和音视频检索，以及可选的 LLM 定向补搜和重排。商店版以商店显示的版本为准。[多模态检索指南](docs/multimodal-retrieval.md) · [媒体配置](docs/visual-evidence.md)

在「知识库管理 → 对象存储」连接阿里云 OSS 或兼容 S3 的私有桶，按需发布整个工作区。可查看请求和传输统计，切换历史版本并回读云端证据。个人本地使用无需云账号。

## Windows 安装与使用

1. 在 Microsoft Store 安装 **Hetero Knowledge Base**，或在 GitHub Release 选择 Windows x64 在线包或完整离线包。
2. 打开应用，在「数据源」添加已有的文档或代码目录，再扫描建立索引。在线版首次建立语义索引时会下载本地 E5 模型，之后复用已校验的模型。
3. 打开「知识检索」，输入资料主题，点结果中的「核对原文」。可在查询页面运行 SQL 并检查执行计划。
4. 需要让 Agent 使用知识库时，在「Agent 接入」选择宿主，按页面说明安装插件或复制远程 MCP 配置。局域网远端的 Codex 或 Claude Code 只需服务 URL 和设备凭据。

默认工作区位于当前 Windows 用户的 AppData 中。普通检索和手写 SQL 无需配置 LLM。配置外部模型后，查询或维护可能将资料节选发给该模型。开发版启用自然语言查询后，桌面文本检索默认请求模型生成回答，可在「知识检索 → 回答设置」关闭。使用宿主插件时，宿主可用自己的模型处理检索结果。

## 源码和文档

- [Windows 开发环境和源码构建](docs/windows-development.md) · [Linux CLI 与服务部署](docs/linux-deployment.md)
- [Agent 接入](docs/agent-integrations.md) · [远程 MCP](docs/streamable-http-mcp.md) · [自动沉淀项目记忆](docs/automatic-agent-memory.md)
- [多模 SQL 语法](docs/multimodal-sql-agent.md) · [技术架构](docs/architecture.md) · [开发计划](docs/development-plan.md) · [文档索引](docs/README.md)

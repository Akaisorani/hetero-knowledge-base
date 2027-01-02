# Hetero Knowledge Base

[English](README.en.md) · [从 Microsoft Store 安装](https://apps.microsoft.com/detail/9NRRD306XKD9) · [GitHub 安装包](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) · [Windows 快速入门](docs/get-started-windows.md)

Hetero Knowledge Base 是一个本地优先的多引擎知识库。把工作文档、代码和聊天记录放进同一个可检索的知识库。你和 Agent 可以搜索资料、关联跨会话证据，并在原文里核对结论。

## 从问题回到原文

问「Atlas 大目录为什么分批索引？中断后怎么恢复？」桌面端把设计文档和恢复测试里的依据放在回答旁。点击数字引文即可核对原文。

![知识检索页展示带两条引文的回答、来源文件和关联图谱](docs/screenshots/search.png)

## 用一条 SQL 查询多个引擎

下面的查询从 SQLite 读取用户 ID，交给 LadybugDB 计算最短路径。点击计划树里的算子，可以查看 DataFusion 如何传递参数、分批执行。

![统一 SQL 工作台展示实际执行的跨引擎查询、计划树和 GraphApplyExec 详情](docs/screenshots/query-plan.png)

v1.5.0 提供[跨库计划优化、营销数据摘要和原表核验示例](docs/federated-cost-optimizer.md)。 [多跳图、同题多份 SQL、自动洞察与事件回放验收](docs/multimodal-planning-validation.md) [公开数据改编测试、跨会话反馈及增量汇总](docs/modal-public-validation.md) [长任务接续、计划反馈与多模引用验收](docs/long-task-validation.md)

两张截图均来自 Windows 开发版，使用合成数据。第一张使用模拟模型演示引文交互，第二张展示本机实际执行的计划。

## 能做什么

- **知识检索与引用**。索引文本、Markdown、代码、PDF、Office 文档和支持格式的聊天导出。结合关键词、语义和图关系检索，回读文件、页码、行号或聊天消息。
- **统一多模 SQL**。在一条 SQL 中组合关系筛选、向量检索和图遍历。桌面应用支持查看交互式执行计划。
- **Agent 接入与记忆**。在 DeepSeek Harness 和 ChatGPT 桌面端使用本机插件，也可让 Codex 和 Claude Code 经 MCP 检索和回读。按知识库管理读写权限，保存带证据的项目记忆。
- **维护知识库**。添加多个数据源目录，按文件变化增量扫描，查看磁盘占用，并迁移或备份知识库。

**领域知识**提供[十种工作场景模板](docs/domain-guides.md)。在「LLM 配置 → 领域知识」追加模板即可使用同义词和原文字段，无需重新索引。[长期项目记忆](docs/memory-organization.md)使用本地 E5 筛选旧记录。配置模型后，记忆整理默认开启，可能将本人的私密记忆标题和正文节选发给该服务。可在「LLM 配置」按知识库关闭。

**表格与课件**。在检索结果中核对[原表统计和单元格引用](docs/table-query.md)，或按[幻灯片](docs/slide-multimodal-index.md)查看正文、图表和公式。图片识别依赖可选模型，精确符号请核对原件。

**协作与对象存储**。可[共享整个知识库](docs/remote-link.md)，请将私人资料放在未共享的库中。也可将专用库发布到 [S3 / OSS](docs/object-storage.md)。[早期项目协作指南](docs/team-collaboration.md)保留供旧版本参考。

同时提供大目录分片索引与断点续扫、图像和音视频检索，以及可选的 LLM 定向补搜和重排。商店版以商店显示的版本为准。[多模态检索指南](docs/multimodal-retrieval.md) · [媒体配置](docs/visual-evidence.md)

在「知识库管理 → 对象存储」连接阿里云 OSS 或兼容 S3 的私有桶，按需发布整个知识库。可查看请求和传输统计，切换历史版本并回读云端证据。个人本地使用无需云账号。

## Windows 安装与使用

1. 在 Microsoft Store 安装 **Hetero Knowledge Base**，或在 GitHub Release 选择 Windows x64 在线包或完整离线包。
2. Windows 在线安装时会勾选 E5、视觉和语音模型。E5 必选，可选模型可在「通用设置」补装或关闭。在「数据源」预览目录并扫描。默认包含所有支持的类型，在「高级扫描设置 → 导入文件类型」勾选或取消单项。
3. 分批目录每发布一批即可搜索。多个目录按批轮换，可查看当前文件、阶段和已用时间。打开「知识检索 → 设置检索范围」选择参与检索的库。搜索后可查看关联图谱、生成综合回答，点击「核对原文」回查引用。
4. 在「通用设置 → 界面语言」切换简体中文和 English。「大数据文件只记录结构和文件信息」逐个文件判断，普通文档仍会收录正文。文本和代码单文件上限为 16 MiB，PDF、Office、CSV 和 TSV 为 128 MiB。超过 2 MiB 的代码按文本切分，保留行号。

默认知识库位于当前 Windows 用户的 AppData 中。普通检索和手写 SQL 无需配置 LLM。配置外部模型后，查询或维护可能将资料节选发给该模型。启用自然语言查询后，桌面文本检索默认请求模型生成回答，可在「知识检索 → 回答设置」关闭。使用宿主插件时，宿主可用自己的模型处理检索结果。

从 Windows 桌面 1.7.1 起，可在「插件市场 → 从 ZIP 安装」导入[模型认证插件](docs/model-auth-plugins.md)。安装前请核对来源和摘要。1.8.8 起插件默认启用，所有知识库共用一个开关，可直接到「LLM 配置」选择插件登录。原有 API Key 可随时切回。

从 v1.8.6 起，在「数据源 → 自动接入」描述要接入的网站、JSON 接口、聊天事件或 Wiki，预览结果后启用。需要写新适配器时，展开「开发自定义连接器」，导出任务给 CodeAgent，或选择在本机启动 Codex 或 DSH。生成的代码请先审核再安装。[自动接入指南](docs/managed-connectors.md)

## 下载与更新

[最新发布](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) 包含 Windows x64 在线和离线安装程序、Linux x86_64 和 aarch64 完整包和 Android APK。Windows 独立版从 1.5.0 开始支持在「通用设置 → 应用更新」检查和下载安装。更早版本请先手动安装当前版本。Microsoft Store 安装的应用通过商店更新。

Linux 在独立目录解包后运行 `./kb update`，仅装连接包时用 `./kb-link update`。Android 在「设置 → 应用更新」操作。自动模式优先 sas207，也可选 GitHub Releases。[更新说明与故障排查](docs/updates.md)

## 跨设备连接与插件配置

v1.8.0 将成员、共享、同步和存储放在「知识库管理 → 知识库中心管理」。[配置中心与 OSS 冷存储](docs/center-storage.md)后，成员仍用原来的中心身份和检索入口。纯本地中心也可以直接使用。

Windows 和 Linux 完整包均已内置[单中心混合联邦](docs/federation.md)。来源电脑可以向中心提供共享库，默认增量同步原件、文本和可用的向量、图谱及视听索引，禁止中心反向写入。中心支持离线混合检索和跨库多跳引用。仅需查询的 Agent 可用轻量包加入中心。

CodeAgent 使用 [codeagent-heterokb.zip](https://github.com/Akaisorani/hetero-knowledge-base/releases/download/v1.8.10/codeagent-heterokb.zip)，插件 ID 为 `heterokb`。用 `/heterokb:hkb-settings` 选择授权库。CodeAgent、Codex、Claude 和 DSH 可以根据项目设计、历史决策或测试证据等问题主动查库，无需输入命令。是否调用由宿主模型决定。可指定只查某个库或本次不查库。

以下步骤对应 [GitHub v1.8.10](https://github.com/Akaisorani/hetero-knowledge-base/releases/tag/v1.8.10)。商店版按商店进度更新。

1. **在资料所在电脑上**，打开「跨设备连接 → 共享本机知识库」，勾选要共享的库，点「共享并生成加入码」。保持应用运行，私下发送完整邀请。共享按整库生效，私人文件请留在未共享的库中。
2. **在另一台电脑上**，打开「跨设备连接 → 加入服务器」，粘贴邀请，选择库并创建用户名。保存只显示一次的身份密钥，换机时使用「已有身份」。在「知识检索 → 设置检索范围」勾选需要的库即可联合检索。
3. **只用 Agent** 也可以直接加入。DSH 在「添加插件」选择 `dsh-heterokb-1.3.6-windows-x64.tgz`，重启后打开 **DSH 设置 → 知识库**。已装旧版请先移除旧插件。Codex 和 Claude Code 解压对应系统的 `heterokb-agent` 包，在解压目录执行下方命令。把 codex 换成 claude 即可切换宿主，Windows 把 `./kb-link` 换成 `.\kb-link.exe`。无桌面环境在第二条后追加 `--terminal`。

```sh
./kb-link install --agent codex
./kb-link configure --agent codex
```

每个宿主分别选择检索范围和记忆权限。已经在本机桌面版加入的库可直接选择。可以在会话中说「只检索已授权的工程库，用混合检索，返回 8 条」。**加入码长期有效，持码人可申请所有已共享库的访问权**。更换加入码不会撤销已有设备，请另行撤销授权。不要把加入码或身份密钥粘贴到聊天中。[安装、网关、权限和故障排查](docs/remote-link.md)

## 源码和文档

- [Windows 开发环境和源码构建](docs/windows-development.md) · [Linux CLI 与服务部署](docs/linux-deployment.md)
- [Agent 接入](docs/agent-integrations.md) · [跨网连接与共享知识库](docs/remote-link.md) · [自动沉淀项目记忆](docs/automatic-agent-memory.md)
- [多模 SQL 语法](docs/multimodal-sql-agent.md) · [技术架构](docs/architecture.md) · [开发计划](docs/development-plan.md) · [文档索引](docs/README.md)

# V0.9.3–V0.9.5 宿主模型与项目记忆

本轮用合成资料、单独的宿主配置和隔离的 Windows、Ubuntu 测试工作区。工作区使用本地向量模型。线上生成式模型交互用回环服务模拟，测试不依赖个人模型账号。历史 V0.9.2 发行物及验收记录保留。[V0.9.2 验收](validation-v0.9.2.md)

## V0.9.3 三个宿主仅配置一个生成式模型

默认连接由宿主模型完成自然语言处理，知识库提供检索、Catalog、参数化 SQL、引用核验和任务准备。连接配置中 `allow_model` 默认为关。需要知识库独立运行查询 Agent 时另行授权。使用 `prepare_agent_task` 可供宿主整理摘要、拟定摄取分类及构建事实候选。确定性的目录扫描和索引发布使用原有摄取入口；经过用户确认且授予 `allow_host_facts` 后，`publish_host_facts` 把宿主生成的事实候选写入已有构建索引。发布会核对证据 ID、版本、原件和原文引句，首批每次处理单一来源。[配置与工具契约](agent-integrations.md)

| 验收 | 实测 |
|---|---|
| Codex CLI 0.166.0 | 由一个回环 Responses 模型驱动。完成检索、任务准备、参数化 SQL、版本回读及三个分析任务的数据准备。 |
| Claude Code 2.1.333 | 由一个回环 Messages 模型驱动，完成相同工具链。 |
| DeepSeek Harness 0.2.1-rc.3 | Windows 随桌面分发的 CLI 和 Ubuntu 官方 npm CLI 分别从同一个 DSH 压缩包安装、发现工具、查询和卸载。两个隔离 headless profile 都沿用宿主模型配置。 |
| 可选 MCP Sampling | 仅对声明能力的连接公告 `run_host_agent`。协议客户端实测宿主模型回调、错误 SQL 草稿重试、用户拒绝和无能力时的提示。事实候选的授权、引文验证和重复发布另经真实 CLI 验证。三个标准宿主的兜底是普通工具循环。 |

三宿主的测试输入使用同一份合成证据。知识库连接均不提供内置模型密钥，测试过程中不公告 `query_knowledge`。回环模型返回确定性的工具调用和 SQL。日常使用时由宿主选择的模型生成这些内容。[Codex 宿主测试](../crates/agent-bridge/tests/codex_model.py) · [Claude 与 DSH 测试](../crates/agent-bridge/tests/model_hosts.py) · [Sampling 实测](../crates/agent-bridge/tests/sampling_host.py)

## V0.9.4 记忆跨设备回读和权限

在工作区连接中用 `scope_id` 绑定项目，再设 `allow_memory: true`。写入需要 profile 写权限，远程设备还需独立写授权。选择 `visibility: project` 时须提供至少一条当前证据，私有记忆限同一所有者与项目。同项目的每个读取方仍须能访问支持证据。引用可来自已索引的文件片段、PDF 页、IM 消息或获准回读的推送快照。

1. Windows 和 Ubuntu 交换主机角色，通过核验主机密钥的 SSH 转发分别写入并读取同一个工作区的项目记忆。
2. 每一端另配对不同读取者，用版本化 ID 回读。在 Windows 主机定位 PDF 第 2 页，在 Ubuntu 主机定位消息 `synthetic-msg-208`。两端都测试真实 E5 语义召回、SQL 关联原文、异项目、同项目无来源授权、私有条目、幂等提交、修订冲突和撤回。
3. 工作区应用在真正的 Windows WebView2 中验证配对、显式保存、查找记忆、打开关联的原始证据与撤回后的空结果。

当前记忆版本、证据关系和 FTS5 索引随 SQLite 事务提交。可通过 `knowledge.memories`、`knowledge.memory_evidence` 关联原始对象，再用原始对象 ID 查询 LadybugDB 关系。Windows 开发构建和最终 Linux 包均验证了全文词项匹配、替代旧记忆、从引用遍历到源文件、原件变化后拦截，以及备份恢复后保留撤回记录。语义模式用当前工作区模型对最多 100 条候选即时计算向量。持久化记忆向量和原生图中的记忆节点留作后续优化。双机脚本另外保留了 V0.9.2 内置 Agent 的两次回环调用作为回归测试。[双机实测](measurements/memory-v095.json) · [记忆生命周期测试](../crates/agent-bridge/tests/memory_lifecycle.py) · [数据与权限设计](agent-memory.md)

## V0.9.5 DSH 自动召回

默认使用显式工具。在指定 DSH profile 设置仓库到项目的本机映射后，插件在宿主步骤开始前查询工作区。召回文本最多 3 条、合计 800 个 UTF-8 字节，作为数据进入当前宿主模型的上下文。Windows 和 Ubuntu 的真实 DSH 请求均检查了匹配项目、其他项目、未登记目录及关闭配置。用户确认保存时，宿主调用现有记忆工具提交带证据的变更。[DSH 安装与配置](../integrations/dsh/README.md)

## 2026-12-04 DSH 桌面基本功能实测

用户在 Windows 上报告三条路径成功。一次查询用 `search_knowledge` 找到合成资料，再用 `get_evidence` 核对文件名、行号、对象 ID、文件版本和原文。一次用 `apply_knowledge_change` 写入测试记录，`get_job` 回读为 `published`、修订号 1。另一次用 `get_catalog` 和 `query_sql` 在 `knowledge.current_objects` 查得 1 条目标片段。

同名文件可来自不同来源，文件版本也可能相同。引用复用 `object_id` 与 `file_version`，显示时可补充来源和位置。`file` 与 `document` 对象提供容器定位，正文类引用在 `chunk` 层。本次记录还有一处约 52K token 的界面读数，统计范围未注明。后续用全新会话复测短问句的单轮用量、工具调用次数、摘录总量和延迟。

最终 Windows 候选包需补测 DSH 重启后的可用性、只读拒写和共享连接撤权。自动召回已在 Windows 和 Ubuntu 的 headless 流程验证，真实桌面的项目匹配和隔离待补。GitHub、npm 与市场分发继续作为发布后的兼容性工作。[V1.0 发布计划](development-plan.md#v10-发布前差距)

## ChatGPT 桌面版接入

提供生成私有 marketplace 和 desktop-only 插件的脚本，复用同一 MCP 桥与技能。已用 Codex 0.166.0 的隔离配置安装，确认其插件详情识别 `heterokb` MCP 声明，并用包内桥验收合成资料检索。本版本记录只包含 CLI 和桥接验证。后来的桌面端到端结果见 [V1.0 验收指导与记录](chatgpt-desktop-acceptance.md#v099-真实桌面实测)。分发包包含桥接程序和本机连接文件的路径。公开提交含本地 MCP 的安装包需要发行渠道批准。[私有插件构建](../integrations/chatgpt/README.md) · [官方发行条件](https://developers.openai.com/plugins/deploy/desktop-only)

## 发行物与自验

发行物放在 `.local/releases/`，包括 Windows 安装包与桥、Linux x86-64 完整包和轻客户端、DSH 插件及桥接源码包。已独立核对每个发行文件的 SHA-256 和 Linux 压缩包内所有文件的清单。Linux 完整包在 Ubuntu 上运行了真实 E5、SQLite/LanceDB/LadybugDB 联合查询、PDF 页码回读和工作区恢复。[校验值](measurements/release-artifacts-v095.json) · [Linux 完整包实测](measurements/linux-v095.json)

全工作区自动回归通过 40 项，3 项专用环境测试按默认设置跳过。Clippy 全目标通过。最终 Windows 安装包在开发机通过新装、从 V0.9.2 升级、旧引用回读、版本显示和卸载保留工作区。安装后的 CLI 哈希与双向跨设备验收使用的 Windows CLI 一致。新装后从选择合成资料到首次打开 PDF 第 2 页用时 3.164 秒。安装包未签名，V1.0 的干净 Windows 安装与升级验收保留。[最终安装包与回归记录](measurements/release-artifacts-v095.json)

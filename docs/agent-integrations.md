# 外部 Agent 接入个人知识库

> 开发版推荐使用[跨设备连接与独立插件](remote-link.md)。共享和加入在同一页完成，Codex、Claude Code 和 DSH 使用同一份知识库列表。以下保留旧版本接口和测试说明。


**V0.9.5 交付状态**　Codex CLI、Claude Code、DeepSeek Harness 已用各自配置的唯一生成式 LLM 完成查询与引用回读。使用 `kb mcp --profile <profile.json>` 接入本机，使用 `kb mcp --remote <credential.json>` 接入已配对的主机。启用 `allow_memory` 后，复用连接的 `scope_id` 绑定项目记忆。[当前验收](validation-v0.9.5.md) · [配对和宿主命令](validation-agent-integrations.md) · [远程工作区设计](remote-workspace.md)

## 谁写 SQL，谁执行

| 查询方式 | 输入及流程 | 对模型的依赖 |
|---|---|---|
| 用户直接写 SQL | 桌面、`kb sql` 或宿主转交 SQL 与独立绑定参数，知识库负责校验、规划和执行 | 直接查询可离线运行 |
| 主 Agent 编写 SQL | 用户要求特定图模式、聚合或自定义过滤时，宿主调用 `get_catalog`，按需取出表、索引、图、关联键与方言规则，再调用 `query_sql`。可在宿主自己的子 Agent 中完成 | SQL 生成用宿主选定的模型，知识库执行复用同一只读前端 |
| 内置 Agent 处理自然语言 | 宿主向 `query_knowledge` 发送问题、工作区 ID 和预算。内置查询 Agent 自行加载可用 Catalog、生成和校验 SQL，结果带回引用 | 使用知识库自己配置的模型。宿主无需加载完整方言或提供模型密钥 |

### 模型只配置一次的接入方式

V0.9.2 的三个宿主都可以用自己的 LLM 理解自然语言、调用 `search_knowledge` 或根据 `get_catalog` 生成 SQL，再通过 `query_sql` 执行并用 `get_evidence` 核对引用。这条路径无需为知识库配置生成式 LLM；SQL 与向量检索仍在工作区主机执行，向量检索使用工作区的本地 Embedding。宿主独立完成工具循环的验收使用了受控模型响应。[三宿主实测](validation-agent-integrations.md)

当前只有启用 `allow_model` 的连接会公告 `query_knowledge`。调用它会检查知识库端 `llm-config`，缺少密钥返回 `model_unavailable`。这条路径覆盖桌面自然语言、CLI、远程调用和无人值守任务，可以沿用现有 API URL、协议和模型。外部宿主的密钥与模型会话由宿主管理。[工具公告代码](../crates/agent-bridge/src/lib.rs) · [内置模型调用](../crates/agent-bridge/src/backend.rs) · [内置 Agent 配置](embedded-agents.md)

新的外部连接默认使用宿主模型。证据问题走检索和引用回读，图模式、聚合和复杂约束再读取方言并生成 SQL。已有连接沿用其配置，选择“知识库内置 Agent”时显式开启 `allow_model`。用 `prepare_agent_task` 生成只含授权范围的任务包，支持 `query`、`intake`、`summarize` 和 `build`。用户审核构建结果后，可在明确授权 `allow_host_facts` 的全库写连接调用 `publish_host_facts`。这时知识库在推进本机步骤和验证成果时使用宿主生成的结果，无需配置知识库 LLM。桌面独立调用或无人值守的模型任务继续沿用知识库 LLM。工作区在各条路径校验摘录、时间预算和执行权限。[方言简明规则](multimodal-sql-agent.md) · [宿主任务验收](validation-v0.9.5.md)

客户端握手声明 `sampling` 后，桥可公告 `run_host_agent`，将有界生成请求交给宿主模型。模型返回 SQL 后由知识库验证、执行；摘要、摄取建议和构建候选返回给用户审核。宿主可以拒绝，桥使用同一连接的权限，超时和取消随外层 MCP 生命周期。Sampling 的协议验收使用合成客户端。标准宿主可直接用上面的工具流程完成相同工作。[MCP Sampling 规范](https://modelcontextprotocol.io/specification/2025-11-25/client/sampling) · [回调验收](validation-v0.9.5.md)

需要逐条证据时，声明 Sampling 的宿主可用 `run_host_agent` 的 `answer` 任务。其他宿主可用 `check_claim_citations` 核对版本化引文并补搜仍缺的证据。Agent 可用 `procedure` 任务提出流程记忆，用按类型过滤的 `recall_memories` 找回已保存流程。 [逐条引用与过程记忆验收](validation-claim-grounding.md)

## MCP、技能和可选的宿主插件

MCP 负责工具发现、输入输出类型、运行和取消。启动参数引用用户建立的连接配置。适配器从配置解析应用端点、工作区白名单和授权，调用本地应用服务。远端连接由相同适配器调用版本化应用 API。SQL、预算、代际读取和证据策略仍由知识库实施。stdio 标准输出专用于协议消息，诊断走标准错误并脱敏。初始化、探测、列工具和断开连接均无写入副作用，适用于会重复启动探测进程的宿主。[MCP 工具协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) · [DeepSeek 客户端的探测行为](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)

可选技能由一份 `SKILL.md` 和按需参考材料构成。正文只描述何时委托内置 Agent、何时自行写 SQL、如何核对引用及保存用户明确要求保存的结论。方言参考以当前引擎报告的版本为准，工作区 Catalog 在调用时获取。普通查询只要求宿主支持 MCP tools。技能、MCP Resources 和各宿主的插件打包可独立启用。三种宿主的安装清单可以不同，核心工具 schema、授权和验收数据共用一份。[Codex 技能](https://developers.openai.com/codex/skills) · [Claude Code 技能](https://code.claude.com/docs/en/skills) · [DeepSeek Harness 技能](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/skills.md)

## 宿主兼容性

下表说明三个宿主的连接方式。经实测的版本、命令与参数以[接入验收](validation-agent-integrations.md)为准。安装时 `command` 使用已安装程序的绝对路径，`args` 逐项传入，适用于中文目录和含空格路径。

| 宿主 | 公开能力及本机依据 | V0.8.1 适配方式 |
|---|---|---|
| Codex CLI | 本机 `codex --version` 为 `0.166.0`。`codex mcp add --help` 确认 `-- <COMMAND>...` 可注册 stdio 服务。CLI 作为第一项实机验收，桌面端是否发现同一工具另行记录。[官方 MCP 指南](https://developers.openai.com/codex/mcp) | 用户可用 `codex mcp add heterokb -- <kb绝对路径> mcp --profile personal` 注册。按需加载查询技能 |
| Claude Code | 官方支持本机 stdio、作用域和项目技能。已在 Claude Code 2.1.333 用隔离配置完成工具调用。[MCP 配置](https://code.claude.com/docs/en/mcp) · [技能配置](https://code.claude.com/docs/en/skills) | 可用 `claude mcp add --transport stdio --scope local heterokb -- <kb绝对路径> mcp --profile <profile.json>`。通过 `/mcp` 核对连接 |
| DeepSeek Harness | 官方 Cordis 桌面产品在本机的版本为 `0.2.1-rc.3`，随附 `dsh.cmd --version` 可复核。该版本安装包内的 `@deepseek-ai/dsh-mcp-client` README 列出 `serverName`、`transport: stdio`、`command`、`args`，并随附 `dsh-skill-filesystem`。上游还提供可在 Settings 管理 MCP 的桌面组合，不同安装版本的界面需实测。[产品](https://deepseek.com/harness/) · [MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md) · [上游管理器](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-manager/README.md) | 提供对应 profile 的 `dsh-mcp-client` 条目，设 `serverName=heterokb`，传入同一程序和参数。实测目标版本的配置作用域、工具发现和禁用。可选技能由宿主扫描配置的技能根目录 |

这里的 **DeepSeek Harness** 指 DeepSeek 官方独立宿主。`deepseek-flash` 是模型标识。知识库已能用 DeepSeek API 运行内置 Agent。Codex 配置 DeepSeek 模型后仍按 Codex 行验收。每份兼容记录都应保存宿主、版本、操作系统、连接模式和实际测试的工具，供升级复验。[DeepSeek 官方宿主](https://github.com/deepseek-ai/deepseek-harness) · [DeepSeek 在 Codex 中作为模型提供方](https://api-docs.deepseek.com/quick_start/agent_integrations/codex/)

### DeepSeek Harness 插件的交付边界

普通查询使用 `@deepseek-ai/dsh-mcp-client`。轻量 DSH bundle 将 MCP 注册写入指定 profile。连接参数引用已授权的本机 profile 或远程凭据，模型沿用宿主现有设置。可用 `dsh plugin --profile <name> add <package>` 安装，使用 `--dump-config` 核对是否注册。也可以沿用手工配置。[本项目 bundle](../integrations/dsh/README.md) · [DSH bundle 发布指南](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/develop/basic/publish.md)

bundle 的可选记忆适配层在 DSH 请求发出前，按登记的本机项目路径调用 `recall_memories`。只有当前连接 scope 与登记项目一致、且仍获准回读时才提供摘要。已有 MCP 写入工具供用户明确保存。知识库继续实施项目、私有归属和支持证据授权。[官方扩展接口](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/cookbook/extension-cookbook.md) · [Agent Memory 设计](agent-memory.md)

## 工具契约与授权

工具名以下表中的短名为准，宿主可在显示时添加服务名前缀。连接建立时服务按授予的能力列出工具，每次执行仍要核对身份、工作区、来源和导出权限。客户端提供的 `workspace_id` 为不透明标识。多个工作区可用时要求显式选择，只有一个授权工作区时可由连接配置绑定。

| 工具 | 输入、结果及权限 |
|---|---|
| `get_catalog` | 接收工作区和所需范围，默认返回方言版本、已授权数据模型、图/索引和连接键摘要。请求 `dialect` 或具体对象时给出相应的版本化规则或字段。供高阶查询按需展开 |
| `search_knowledge` / `query_knowledge` | 分别接收检索文本或自然语言问题、可选的来源/时间范围和上限。前者走本地检索，后者委托内置查询 Agent。模型调用权限按连接配置开启 |
| `query_sql` | 接收 SQL、独立 `params` 数组、`mode=plan\|run` 和预算。仅在允许主 Agent 自写 SQL 的配置中开放。先以被授权的视图绑定字段和来源，再验证只读 SQL 并在相同范围内执行。列权限需覆盖过滤、连接和表达式 |
| `get_evidence` | 接收证据 ID、所引用的版本和可选页/行/消息定位。在读取时复核来源、版本及证据导出级别。返回获授权的定位、限长摘录或结构化的 `stale_evidence`。本地绝对路径按授权显示，远程返回可解析的证据标识 |
| `apply_knowledge_change` | 仅对单独授予写能力的身份开放。可保存用户明确选择的知识记录，例如仓库、Git revision、测试结果与证据齐全的 Linux 测试摘要。也可提交授权的已登记来源变更。每次提交带类型、工作区和 `idempotency_key`，更新记录另带 `expected_revision`。异步受理后返回 `job_id`，发布收据给出记录的 `revision` 与查询可见的 `generation` |
| `get_job` | 按任务 ID 查询属于当前身份及工作区的异步写入进度、结果和可重试状态。配合幂等键处理断线后未知的提交结果 |

一个工具调用返回带版本的 JSON 对象，可经 `structuredContent` 返回，同时为仅展示 `content` 的客户端生成同一精简结果的文本表达。查询包含 `status`、`query_id`、已发布代际、`rows` 或 `citations`、`truncated`。证据保留稳定对象 ID、文件版本和适用的页/行/消息 ID。纯聚合允许只返回行。默认告知结果是否截断，执行器同时限制行数、时间与响应字节。计划树由显式 `mode=plan` 获取。协商失败、非法 SQL、超时、授权撤销、版本冲突、来源失效及证据不足须可区分。证据不足是正常空结果，可以据此向用户说明资料缺口。

默认只读连接可按授权检索、读取非原文结果和证据定位。向宿主返回原文摘录需单独获准，因为宿主可能将工具结果写进模型上下文或对话记录。工作区须从 Catalog、SQL 字段绑定、计划与错误信息到最终响应贯彻同一导出级别。内置 Agent 是否可使用外部模型、索引任务能否分享节选另由知识库配置决定。客户端参数不接受 API Key、任意目录、SQL 文件路径、模型地址、命令行或自选插件清单。聊天导入需用户明确选择要保存的对话片段。索引维护、来源授权、模型配置及设备配对由管理界面处理。查询结果中的文档文本按数据处理。

若宿主承载多人会话，用户身份、来源会话与回答的目的会话必须来自可信的宿主适配层。通用 stdio 连接只拥有连接配置绑定的范围。仅凭模型提供的群名、账号或提示词无法增加可见性。没有可信会话标识的连接应绑定一个已授权范围，或仅开放可共享的来源。群聊的 SQL 聚合、向量召回、图扩展、读取引用及写入收据都使用同一范围。私聊内容进入群聊需要所有者单独授权。

## 本机与跨设备部署

本机连接在宿主进程旁启动 stdio 服务，由适配器把已授权身份与请求传给知识库应用层。V0.9.1 跨设备时只改变连接配置的目标。`/v1/info` 用于协议和能力协商，读工具映射到 `POST /v1/query`，变更映射到 `POST /v1/changes`，任务查询映射到 `GET /v1/jobs/{id}`。配对由应用通过 `/v1/pair` 完成，凭据由适配器读取系统凭据库。远端继续校验来源、权限、预算、版本及幂等键。这样可以在私网或本机隧道中完成 Linux 客户端到 Windows 知识库的验收，宿主始终通过 stdio 交互。具体传输安全和撤权语义见[远程工作区设计](remote-workspace.md)。

## 交付与验收

| 节点 | 用例和通过条件 |
|---|---|
| V0.8.1 协议与三种查询 | 在两个合成工作区执行握手、列工具和取消。固定一个有关系表、向量命中和两跳图路径的问题。比较直接 SQL、主 Agent 的 Catalog→SQL 及内置 Agent 回环模型生成 SQL 三路的对象 ID、版本和定位。关停模型后直接查询与离线检索仍返回相同结果。验证空命中、超时与截断标识 |
| V0.8.1 三个宿主 | 分别在 Codex CLI、Claude Code 和 DeepSeek Harness 的测试配置下注册、发现、调用、禁用和移除。至少一次在每款真实宿主中从自然语言请求得到可核对的引用。分别记录技能启用与关闭时的结果。含空格/中文路径可启动，重复探测、重连和卸载后知识库数据与宿主其他配置保持一致。未取得相应客户端的一行标为待实测 |
| V0.8.1 权限与写入 | 默认读连接拒绝跨工作区、未授权来源、文本导出越权和写调用。停用来源后，旧引用失效。用不同会话的标记句核对群聊、私聊的计数、邻居和响应正文。在显式授权写的连接提交一份合成的测试摘要，相同幂等键与载荷重试只有一条记录。同键异载荷及过期版本返回冲突。查询、证据内容及工具错误均不能触发自动写入 |
| V0.9.1 跨设备 | 用本机 stdio 桥连接私网内已配对的主机。先授只读，验证三路查询的一致性。再为特定工作区授权写一份 Linux 测试报告，在一次断线后用同一键重试，核对主机只发布一次且引用可追溯。撤权后，旧会话和已取得的证据 ID 无法继续读取受限内容。保持应用 API 和协议版本不兼容时的诊断可读 |

验收数据仅需合成文档、合成报告与专用测试连接。当前核查未安装知识库插件、修改宿主配置或调用用户的模型账号。

# 知识库内置 Agent 设计

本文定义后续的 Agent 职责、上下文隔离和模型配置。查询 Agent 依赖已验收且带版本的 [统一多模 SQL 语法](multimodal-sql.md)。知识摄取、构建和维护 Agent 复用同一任务基础设施，可分阶段上线。现有桌面搜索、SQL、扫描和修复继续独立工作，可完全离线运行。

## 1. 主 Agent 与查询 Agent 的边界

主 Agent 调用 `query_knowledge(question, workspace_id, options)`，传入自然语言问题、工作区和可选的结果量或时间范围。主 Agent 沿用自己的上下文。一次调用由独立查询 Agent 处理，初期可以由宿主隔离的 sub-agent 承载，也可以由知识库内置服务承载。先实现可在 GUI 和本地 API 共用的内置任务接口，按宿主能力复用为 sub-agent 工具。

外部宿主已可通过 MCP 读取授权的 Catalog 摘要、自行编写多模 SQL，或直接转交用户提供的 SQL。用宿主模型处理自然语言，再调用检索或 SQL 工具，只需配置宿主的生成式 LLM。桌面自然语言查询、直接调用 `query_knowledge` 和内置后台 Agent 使用知识库侧的模型配置。远程连接时知识库主机执行工具并校验工作区、来源、字段和原文返回范围。模型配置与工作区本地 Embedding 分开。候选记忆可以由宿主或内置 Agent 整理，再通过知识库统一的审批与发布流程保存。[模型路由与兼容性](agent-integrations.md#模型只配置一次的接入方式) · [Agent Memory](agent-memory.md)

查询 Agent 单独装载引擎报告的方言版本和本次允许访问的 Catalog 摘要。语法包包含产生式、参数作用域、合法与非法示例、预算和错误码。Catalog 摘要提供已有表、向量索引、图模式、字段类型和允许使用的映射键。执行器的方言能力和校验结果是最终依据，避免向模型提供当前版本尚未支持的语句。

```mermaid
flowchart LR
    A[主 Agent 或 GUI] -->|问题与工作区| Q[独立查询 Agent]
    C[版本化语法包和 Catalog] --> Q
    Q -->|候选 SQL 和绑定参数| E[校验、计划和只读执行]
    E -->|结果或结构化诊断| Q
    Q -->|回答、证据和查询状态| A
```

1. 将自然语言需求转成 SQL 和类型化参数。用 `validate` 或只规划模式检查语法、可访问对象、列绑定和类型；可依据结构化诊断有限次修订。遇到缺少数据、对象歧义或能力不足时，在响应中说明原因。
2. 以当前工作区范围执行通过校验的只读 SQL。查询超时、取消和结果预算沿用执行引擎。执行结果以结构化数据处理，源文档中的内容作为证据。
3. 返回 `status`、结构化行或摘要、来源引用、`query_id`，以及超限或部分展示的状态。引用保留对象 ID、文件版本与适用的页码/行号。SQL、版本及计划可由用户在 GUI 或诊断详情查看；工具的默认返回保持简洁，主 Agent 无需加载语法包和候选 SQL 的修订历史。

## 2. 知识生命周期职责

各角色可以共用同一模型配置和任务运行器。模型负责提出方案、解释失败和辅助提取；文件读取、索引变更、代际发布和回滚由现有确定性工具执行，并遵循工作区配置。任务工具处理重试、权限和状态，模型输出作为类型化任务参数校验。

| 角色 | 工作 | 工具与产出 |
|---|---|---|
| 查询 Agent | 识别可用数据，生成并执行多模 SQL，整理带证据的结果 | Catalog、校验/EXPLAIN、只读查询；返回结果、证据和查询 ID |
| 摄取 Agent | 为用户选定的来源建议文件类型、排除规则、分类和提取策略，调用导入任务 | 来源预览、扫描和 `ingest`；记录文件及版本、来源、解析错误和任务 ID |
| 构建 Agent | 建议分块、标签、实体或候选关系，调用索引构建或模型迁移任务 | 类型化候选记录需含来源与提取依据；确定性工具去重、验证并原子发布可查询代际，沿用 `reembed` 等入口 |
| 维护 Agent | 根据状态与任务日志识别变更、索引缺失和失败重试，调用增量扫描、校验或修复 | 调用 `status`、增量扫描、`repair`；以文件 Hash 和作业标识保证重试幂等，报告差异、失败及发布代际 |

周期任务由用户设置的工作区策略和现有调度器触发。常规增量更新沿用已有授权与规则。涉及扩大来源范围、主动外发原文或重建业务配置的任务，由对应工作区操作授权。生成的实体关系和事实记录保留证据区间、模型版本和置信度，发布前按规则验证字段与引用。构建失败时继续读取上一已发布代际，维护工具可接续或重试失败任务。

## 3. 用户配置的 LLM API

- 在本机设置中配置提供方、端点、模型、凭据引用和超时，可为全部角色复用一份配置，也可按角色覆盖。引入最小 LLM Provider 接口，首版支持一类 HTTP 请求格式及测试替身，后续再增加厂商接口。凭据通过系统凭据存储读取，项目文件、任务日志和提示词只使用引用。
- LLM API 与本地 Embedding 独立。配置的模型只用于已启用的 Agent 工作流，CLI 多模 SQL 和本地 E5 索引无需 LLM。配置外部模型时，由工作区设置控制允许发送的字段。查询角色按任务发送问题、必要的 Schema 和经配置允许的证据，索引任务只提交所需片段。禁用或缺少 API 配置时，现有本地功能可继续使用。
- 每次任务记录角色、请求/任务 ID、工作区、方言与模型版本、耗时、状态及可用的用量统计。Agent 超时、远端 API 错误和索引任务错误分别可诊断，记录不包含凭据，原文记录按工作区设置执行。

### 为工作区设置领域知识

在桌面「Agent 配置 → 领域知识」填写当前工作区的专业术语、内部别名、分类口径或优先查找的文档类型。例如「CRE 指客户回放环境。评审纪要里的『同意发布』表示已批准。」可以在首次扫描前设置。输入上限为 8 KiB UTF-8。清空并保存即可停用。

字段随本机内置 Agent 的查询规划、摄取规划和授权后的事实提取请求发送给所选 LLM 服务。Agent 用它理解工作区术语，事实及引用由原文和 Catalog 支撑。连接配置决定地址和凭据，工具和摘录由工作区授权校验。此设置仅适用于本机内置 Agent。文本随工作区备份和迁移，更新后的背景用于下一次请求和新提取。

```powershell
$context = 'CRE 指客户回放环境。'
$context | kb agent-context --mode save --data-dir .local/demo
kb agent-context --mode show --data-dir .local/demo
```

Windows PowerShell 5.1 可以在写入前令 `$OutputEncoding = [System.Text.UTF8Encoding]::new($false)`，以便通过管道传递中文。

内网 SSO 或专用模型请求格式可沿 [企业认证与插件](plugin-platform.md) 分阶段接入。

## 4. 交付顺序

1. **查询 Agent。** 先以固定模型响应或测试替身验证版本选择、上下文隔离、错误修订、超时和证据返回，再接入用户配置的 LLM API。验收时主 Agent 只传自然语言，内置 Agent 仍可完成三引擎联查和最短路。语法版本不匹配时返回明确诊断。
2. **摄取与构建 Agent。** 以合成授权目录验收从来源预览到可查询代际的过程，验证同一作业重试幂等、原件保持完整及生成结果来源可核对。
3. **维护 Agent。** 以新增、修改、删除和故障注入验收增量更新、失败修复、取消和恢复。查询读到的只能是已成功发布的代际。

## 5. 首版接口

`kb catalog` 返回机器可读的表、索引、图、关联键和发布索引摘要。主 Agent 可使用导出内容自行生成 SQL，也可以调用 `kb ask --question TEXT` 将生成、校验和本地执行委托给内置查询 Agent。`kb ask --mode plan` 返回生成 SQL 和结构化计划。`kb sql --params JSON_ARRAY` 将 `$1` 等变量与查询文本分开传入。三条途径使用同一个只读 SQL 前端。桌面提供 SQL 编辑器、Catalog 复制和自然语言查询入口。

默认使用 `https://api.deepseek.com`、`deepseek-flash` 和 Chat Completions。桌面「LLM 配置」可选择 OpenAI Chat Completions、OpenAI Responses 或 Anthropic Messages，填写 Base URL、模型和 API Key，也可从原 UTF-8 密钥文件导入。保存后的配置位于当前 Windows 用户的凭据管理器，查询 Agent 和索引 Agent 复用。连接测试使用当前表单做一次模型调用，无需工作区数据。更换服务地址的源站时，需要为新服务填写密钥。保存后 API Key 栏为空，可留空更新同一服务的其他设置。

CLI 的 `kb llm-config --mode show|save|test` 使用同一份配置。一次性调用也可传 `--protocol`、`--api-url`、`--model` 和 `--key-file`，或通过环境变量配置。通用 API Key 变量为 `KB_LLM_API_KEY`，DeepSeek 官方地址也接受 `DEEPSEEK_API_KEY`。服务通常使用 HTTPS，本机回环服务可用 HTTP。查询 Agent 只向服务发送问题、语法、Catalog 和必要的规划诊断，知识库结果在本地组装。[DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion/) · [Responses](https://api-docs.deepseek.com/guides/responses_api/) · [Anthropic Messages](https://api-docs.deepseek.com/guides/anthropic_api/)

`kb index-agent --role ingest|build|maintain --instruction TEXT` 使用同一份模型配置选择索引工具。默认 `--mode plan`，`--mode run` 执行工具。`ingest` 需要 `--root`，维护重扫需要 `--root` 和 `--extensions`，改用模型需要 `--model-dir`。规划请求包含用户指令、操作选项和工作区状态摘要。构建角色另支持 `extract_facts`，运行时通过用户选定的根目录、单次节选授权和本地引用校验确定可发布的记录。[V0.6 证据模型、查询与调度](validation-v0.6.md)

## 6. V0.5 查询执行与诊断

查询 Agent 先从当前工作区和已注册的关系源生成 Catalog。普通 SQL 参数在构造 `LATERAL` 算子前绑定，避免绑定后字段可空性变化。Agent 通过只读与 Catalog 校验后保留物理计划，运行模式直接执行该计划。计划模式只返回计划。两种模式共用一次请求的超时，运行模式最多返回 100 行。

模型输出 JSON 无效或 SQL 未通过校验时，可以在总时间预算内修订，最多请求三次。HTTP 错误、响应超时与校验后的执行失败分别返回，执行失败时不会再调用模型。查询返回查询 ID、模型、方言版本、尝试次数及总耗时。证据路径、文件版本和节选来自执行结果，在本地返回给调用方。

本机回归使用回环模型替身。依次返回无效 JSON、无效字段和合法 SQL，合法语句从 SQLite 用户行出发，经 LanceDB 召回案例，再驱动 LadybugDB 两跳内最短路查询，返回证据路径和版本。测试同时核对模型请求没有带入合成原文与文件名。另覆盖只生成计划、HTTP 401、响应体超时和计划成功后的数据源执行失败。可以在完成工作区构建后复验。

```powershell
cargo test --workspace --offline --locked --test llm_config
```

桌面回归用单独的 Windows 测试凭据和回环模型替身，从「使用我的工作区」发起自然语言查询。确认 Agent 看到设置中的合成行为表与外部插件表，返回两侧的计数，并能从计划树查看两个关系引擎的原生算子。

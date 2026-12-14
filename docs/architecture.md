# 可插拔多引擎个人知识库：需求分析与总体技术方案

本文保留早期总体设计。当前源码进度见[开发计划](development-plan.md)和[验收记录](validation-v12.md)。

**轻量部署原则**　默认单机、单工作区，不要求创建账号或配置云端。团队共用时由主机维护者签发、撤销设备凭据，按项目限定来源，提供可选的[离职设备清理](team-collaboration.md)。计算节点需要弹性扩缩时，使用[独立的对象存储发布与读取工具](object-storage.md)。已发布的索引和原件作为不可变快照留在存储端，查询节点使用可丢弃的本地工作区。在线协作写入仍由原主机串行提交。

> **文档状态**：保留初版开发基线，2026-12-02 补充工作 IM、外部 Agent 和跨设备工作区设计。当时的开发版为 V0.6.0。<br>
> **目标平台**：Windows 优先，支持离线单机使用；后续增加 Windows/Linux 客户端和可选自托管服务。<br>
> **核心方向**：统一 SQL / Multi-Engine Compute / 多模态知识检索 / 可插拔引擎<br>
> **技术基线**：Rust + Apache DataFusion + SQLite + LanceDB + LadybugDB；桌面端考虑 Tauri 2<br>
> **说明**：本文区分“已确定的架构决策”“计划实现的自定义能力”和“后续探索”。所列 `GRAPH_EXPAND`、`VECTOR_SEARCH`、`BatchApplyExec` 等是本项目拟设计的接口或算子，不应视为 DataFusion 的现成内置功能。

## 1. 项目概述

### 1.1 一句话定位

构建一个**面向个人工作资料、本地优先的多引擎知识库**。设计文档、项目群与私聊、代码、测试记录可以来自不同设备。知识库在用户选定的主机上维护工作区，桌面和获授权的 Agent 通过统一查询读取证据，也可将新知识提交到工作区。单台 Windows PC 可以独立完成导入与查询。

本项目同时有两重目标：

1. **产品目标**：先交付离线 Windows 桌面版，再让用户把同一工作区开放给自己的其他设备与代码 Agent，使项目决定、实现和测试结果可以跨机相互追溯。
2. **技术研究目标**：以真实业务负载验证统一 SQL、可扩展查询引擎、嵌入式异构计算、参数化跨引擎执行和可插拔 Engine Adapter；后续平滑演进到远程与分布式 Fragment。

### 1.2 背景与痛点

个人开发知识分散在文件目录、设计文档、代码库、聊天导出、Agent 记忆等多个载体中。传统文件搜索依赖路径和关键词；纯向量 RAG 擅长语义相似匹配，却较难可靠恢复**“设计文档 → 特性 → 代码符号 → 文件 → 历史讨论”**一类显式关系，也不便对来源、时间、版本、结构化属性做关联查询。

项目拟将三类互补能力组合：

- **关系**：精确元数据查询、聊天/记忆管理、索引状态与任务管理。
- **向量/全文**：设计与代码片段的语义检索、候选召回和重排。
- **图**：文件目录、代码依赖、函数调用、特性实现、文档与聊天间关系的多跳遍历。

**重要假设**：图增强可能改善关联信息覆盖度和可解释性，但不保证必然优于纯向量 RAG，必须保留 Baseline 并通过可重复评测验证。

### 1.3 已确定的核心决策（ADR 摘要）

| 编号 | 决策 | 原因 |
|---|---|---|
| ADR-01 | **Standalone 优先**，Windows 为第一目标平台 | 最终用户不应安装 Docker 或多套数据库服务 |
| ADR-02 | **DataFusion 作 General Query Engine，不充当 OLTP 持久化数据库** | 复用 SQL/计划/Join/Aggregate，避免自行实现事务存储 |
| ADR-03 | **SQLite 存储关系数据和系统 Catalog** | 单机嵌入式、持久化、事务与频繁小更新便利 |
| ADR-04 | **LanceDB 作独立嵌入式向量引擎** | 支持语义检索，且有利于验证异构执行 |
| ADR-05 | **LadybugDB 作独立嵌入式图引擎** | 复用图遍历与 Cypher，不自造图数据库；须尽早验证 Windows 构建/发行 |
| ADR-06 | **不 Fork 上游内核作为初版前提** | 优先使用原生 API、Rust crate、Adapter；只有有明确瓶颈时才修改开源引擎 |
| ADR-07 | **先 CLI 查询闭环，再统一 SQL，再 GUI 与插件管理** | 控制首版范围，避免同时攻克 Parser、GUI、索引和打包 |
| ADR-08 | **嵌入式与远程引擎共享能力接口** | 保留后续外接 PostgreSQL/Neo4j/Qdrant 与分布式执行的扩展路径 |
| ADR-09 | **只索引用户授权目录，默认本地数据处理** | 隐私、安全和产品可信性 |
| ADR-10 | **统一多模 SQL 显式表达查询子句和参数依赖** | 使用 `VECTOR_TABLE`、`GRAPH_TABLE` 和 `LATERAL` 组合引擎，由计划器选择等价的批量执行 |
| ADR-11 | **查询 Agent 按方言版本独立装载 SQL 语法和当前 Catalog** | 主 Agent 使用自然语言接口；摄取、构建和维护 Agent 后续复用用户配置的 LLM API 和任务运行器 |
| ADR-12 | **项目群、私聊按会话登记和授权** | 消息的修订、可见范围和原始出处随证据传递，项目归属本身不授予私聊读取权 |
| ADR-13 | **外部 Agent 通过共用的 MCP 工具接入** | 宿主配置负责注册工具，按需加载的简短 skill 指导调用，三条查询途径共用执行与证据契约 |
| ADR-14 | **每个工作区指定一台负责发布代际的主机** | 多设备通过应用服务并发读、提交类型化写任务，主机协调写入和版本。用户可选择 Windows 主机或后续无桌面 Linux 主机 |

## 2. 应用场景与需求分析

### 2.1 数据来源

初版优先支持：

- **开发设计文档**：Markdown、TXT、可解析的代码仓库内文档；PDF/DOCX 通过独立 Parser 后续扩展。
- **代码文件**：按扩展名和仓库配置识别；支持文件、函数/类/模块级实体，必要时按语法或窗口切 Chunk。
- **工作 IM**：显式导入选定的项目群和私聊。现有显式聊天 JSON 能生成会话和消息，普通文本可作文件检索。后续正规化导出渠道、账号、会话类型、发送者、回复线程、编辑及撤回版本，将提到的设计章节、代码符号、附件和测试结果连回原消息。[工作 IM 数据模型与样本](work-im.md)
- **Agent Memory**：可版本化的项目决策、任务交接、验证结果和用户偏好。记忆保留作用域、创建者、有效期及版本化证据，可与代码、文档和 IM 消息联合查询。[Agent Memory 设计](agent-memory.md)
- **文件系统**：用户指定根目录下的路径、层级、文件版本、修改时间、Hash 等。

后续按插件接入：Git 仓库元数据、Issue/PR、外部笔记、PostgreSQL、在线文档、时序日志、流式数据等。初版不做未经授权的聊天平台抓取或全盘自动扫描。

### 2.2 典型用户查询

**Q1：特性全景检索**<br>
“跨 Stream 参数传递特性是如何设计、实现和测试的？列出设计文档、关键代码及历史讨论。”

预期：向量/关键词检索设计 Chunk → 图扩展到 Feature、Symbol、File、Conversation → SQLite 补全来源和时间 → 融合排序 → 返回可追溯证据。

**Q2：代码反查设计**<br>
“这个函数/模块属于哪个特性？有哪些文档解释它的设计，以及讨论过它的聊天记录？”

预期：Code Symbol → `DEFINED_IN`/`IMPLEMENTS` → Feature → `DESCRIBES`/`DISCUSSES`。

**Q3：依赖影响分析**<br>
“修改某模块，可能影响哪些文件和功能？有哪些相关设计约束？”

预期：静态导入/调用图多跳遍历 + 相关文档检索；明确静态分析的不完备性。

**Q4：时间与来源限定**<br>
“只看最近三个月某仓库中已更新的设计和对话记录。”

预期：结构化过滤、时间排序、向量/图结果关联。

**Q5 工作 IM 决策回溯。** “这个阈值是谁在项目群确认的？设计改到哪一节，哪个测试能证明已实现？”返回带消息版本的决定、对应文档位置、代码与测试证据。另一个项目和私聊中出现相同术语时，查询始终受调用方的会话授权约束。[工作 IM 设计](work-im.md)

**Q6 跨设备读写。** Linux 上的代码 Agent 在动手前查 Windows 知识库中的设计和已授权群聊。例如合成项目群 `group-17` 的消息 `101` 确认“每条回执最多尝试三次，首次发送也计入”。Agent 在 Linux 仓库运行 `test_budget_exhausted`，把仓库修订、执行结果和这条消息的引用写回。Windows 用户此后能从原决定查到这次测试。私聊 `dm-52` 的同号消息属于另一个演练。反向部署时，Windows 推送文档和聊天更新，Linux 主机索引本地代码，Windows 也能查询它们。[合成证据标注](../fixtures/work-im/cases/qrels.json) · [远程工作区设计](remote-workspace.md)

### 2.3 需求分级

| 优先级 | 功能 | 初步完成标准 |
|---|---|---|
| P0 | 选择索引目录、读取文件、解析 Markdown/代码 | 能批量导入并记录来源路径/版本 |
| P0 | SQLite 元数据 + LanceDB Chunk/Embedding + LadybugDB 实体关系 | 三套存储均可持久化、重启恢复 |
| P0 | 向量候选 → 图扩展 → 关系元数据的跨引擎闭环 | CLI 能返回可追溯来源 |
| P0 | 稳定逻辑 ID、增量更新、删除同步、失败恢复 | 无悬空对象或有可修复状态 |
| P0 | 本地优先与安全默认值 | 仅索引授权根目录，敏感文件默认排除 |
| P1 | 统一 SQL / 多模子句 / `EXPLAIN` | SQL 可直接指定向量检索和图模式，并按左侧结果参数化驱动另一引擎 |
| P1 | Windows GUI、文件浏览、关系图与 RAG 展示 | 无需用户另装数据库/开发环境 |
| P1 | Hybrid Retrieval、Rerank 与基准评测 | 可对比向量 Baseline 和图增强 |
| P1 | Engine Registry 与统一 Adapter | 可新增内嵌/外部 Adapter，核心少改或不改 |
| P1 | IM 决策与项目证据 | 根据群或私聊的授权范围，从一条决定追溯到文档、代码和测试，消息更新后能复核引用 |
| P1 | 外部代码 Agent 接入 | Codex、Claude Code、DeepSeek Harness 分别在真实宿主上调用同一组知识工具，读取引用并按单独授权提交记录 |
| P1 | 跨设备工作区服务 | Windows 与 Linux 互作主机和客户端，完成查证据、提交新知识、查询发布状态及反向复查 |
| P2 | 外部 PostgreSQL、Neo4j、Qdrant、时序/流引擎 | 按能力协商接入 |
| P2 | 跨引擎 CBO、自适应执行 | 可比较多种正确的物理计划 |
| P2 | 分布式异构 Fragment、Arrow Flight | 多进程/多节点 Exchange、调度与故障处理 |
| 探索 | Agent 自动生成引擎/算子 | 在沙箱内通过语义和性能验证后受控发布 |

### 2.4 非目标（首版明确不做）

- 不实现新的关系数据库、图数据库或 ANN 索引底层算法。
- 不实现生产级分布式事务、跨引擎强一致快照或自动集群部署。
- 不保证任意 SQL 自动识别和下推所有 Graph/Vector 表达式。
- 不把全部文件内容复制到数据库作为唯一原始数据；原始文件仍以文件系统为准。
- 不默认启用云端 Embedding/LLM 上传，不静默读取所有聊天或 Agent 数据。
- 不在 V0.1 开发复杂的通用插件商店、插件热加载器和自动代码生成引擎。

## 3. 总体架构

```text
┌─────────────────────────────────────────────────────────────┐
│ Windows Desktop / CLI / MCP Server（后续）                   │
│ Tauri GUI：搜索、问答、SQL、图谱、索引状态、配置               │
└───────────────────────────┬─────────────────────────────────┘
                            │ Application API
┌───────────────────────────▼─────────────────────────────────┐
│ General Engine（Rust + DataFusion）                          │
│ Query API / SQL / Catalog / Logical Plan / Optimizer         │
│ BatchApplyExec / VectorSearchExec / GraphExpandExec          │
│ Join / Aggregate / Sort / Result Assembly                    │
├───────────────────────────┬─────────────────────────────────┤
│ Engine Registry + Adapter SDK + Capability Contract          │
├───────────────┬───────────┴────────────┬────────────────────┤
│ SQLite        │ LanceDB                │ LadybugDB          │
│ Relation/Meta │ Vector/Chunk Index     │ Graph/Traversal    │
│ Embedded      │ Embedded               │ Embedded           │
└───────────────┴────────────────────────┴────────────────────┘
                            ▲
┌───────────────────────────┴─────────────────────────────────┐
│ Background Ingestion                                       │
│ Directory Scan/Watch → Parse → Chunk → Embed → Link Extract  │
│ → Index Jobs / Versioning / Reconciliation                  │
└───────────────────────────▲─────────────────────────────────┘
                            │
                   用户授权的本地目录
```

### 3.1 各层职责

**桌面与服务层**：提供选择目录、检索、RAG 问答、引用跳转、手工关系编辑、数据库状态查看。GUI 与内核分离，CLI/未来 MCP 共用 Rust Core。

**General Engine**：负责统一 Catalog、SQL/扩展表函数、关联参数绑定、查询优化与结果归并。复用 DataFusion 的关系算子，**不**负责替代各专用引擎的存储或执行算法。

**Engine Adapter**：把逻辑能力映射到具体引擎原生 API，并将结果转换为 Arrow `RecordBatch` / Stream；声明能力边界与语义约束。

**Ingestion**：将文件和记录转换为稳定对象、Chunk、Embedding 和可追溯关系，管理增量变更、重试、删除和索引一致性。

### 3.2 嵌入式也是跨引擎

本项目将 **Multi-Engine** 定义为：不同数据模型的操作交给各自独立的查询/索引执行实现，而不是按是否独立进程判断。

- **In-Process Heterogeneous Execution**：DataFusion → LanceDB → LadybugDB → SQLite，数据在内存中交换，可验证参数化执行、算子映射、Join、代价与执行顺序。
- **Out-of-Process / Distributed Execution**：后续 Adapter 通过 RPC/Arrow Flight 调用远端引擎，可验证 Shuffle、跨进程故障、远程取消、节点调度等。

Standalone 无法充分验证网络通信和跨节点调度，但完全能验证首要的异构逻辑/物理算子执行模型。

### 3.3 设备、宿主与工作区的边界

下图是拟开发的 Windows 主机场景。粗粒度的网络请求止于工作区应用服务。SQL、批量图遍历、向量召回和代际发布继续在工作区一侧执行。Linux 做主机时交换两端角色。V0.6.0 已有本地 CLI、桌面和内置 Agent，图中的 MCP 桥接、网络服务与设备来源同步均列入后续开发。

```mermaid
flowchart LR
    IM["Windows 选定的群聊、私聊和设计文档"] --> Host["Windows 工作区服务"]
    UI["Windows 桌面"] --> Host
    Agent["Linux 上的代码 Agent"] -->|本机 MCP stdio| Bridge["知识库工具桥接"]
    Bridge -->|HTTPS 查询、提交测试记录| Host
    Code["Linux 授权仓库和测试产物"] --> Sender["Linux 来源同步客户端"]
    Sender -->|HTTPS 提交来源变更| Host
    Host --> Core["授权范围内的 SQL、摄取和代际发布"]
    Core --> DB["SQLite / LanceDB / LadybugDB"]
```

主机保存工作区权威状态。每台设备只登记自己能读取的来源，跨机引用使用稳定的来源、对象和版本标识；Windows 盘符和 Linux 挂载点由来源设备解析。权限在服务端约束检索候选、关系边、SQL 及返回的证据，也约束向量、片段与摘要等派生数据。远程读写默认关闭，打开后在指定网络上使用加密连接和可撤销的授权。端点选择、离线状态、证据能否复核、最近成功发布的代际均应对用户可见。[服务与写入契约](remote-workspace.md) · [Agent 工具契约](agent-integrations.md)

工作资料有两道不同的交付边界。设备获准把某个会话索引到工作区，决定的是主机可以保存什么；允许把哪段引文交给外部 Agent，决定的是哪些内容可能进入该宿主配置的模型上下文。两者在来源设置中分别表达。受限会话的文字、标题、邻接关系和计数都遵守同一可见范围。内置 Agent 的模型配置、远程设备的身份凭据、外部宿主自己的模型密钥由各自一端管理。[外部 Agent 接入](agent-integrations.md) · [IM 会话权限](work-im.md)

## 4. 多引擎技术选型与边界

| 组件 | 选型 | 主要职责 | 初版策略 |
|---|---|---|---|
| General | Apache DataFusion（Rust） | SQL、Logical/Physical Plan、关系 JOIN/Agg | 依赖库，不 Fork |
| Relational | SQLite | Catalog、文件元数据、会话、消息、任务、记忆 | 内嵌、持久化；适配 DataFusion |
| Vector | LanceDB / Lance | Chunk 向量及相关索引、Top-K 检索 | 内嵌 API + 自定义 Provider/Operator |
| Graph | LadybugDB | 属性图、Cypher、多跳关联 | 内嵌 API；优先验证 Windows 可用性 |
| Data Exchange | Apache Arrow | 统一 Schema、Batch 和列式交换 | 优先减少复制，但不假设天然零拷贝 |
| File parsing | Rust Parser + Tree-sitter（可选） | Markdown、代码结构与符号 | 增量增加语言 |
| Embedding | 可替换的本地 Provider | 文本/代码向量化 | 首版允许 mock/固定模型；云端显式选择 |
| GUI | Tauri 2 + Web UI | Windows 客户端 | 在查询闭环稳定后实现 |
| External | PostgreSQL、Neo4j、Qdrant 等 | 远程扩展引擎 | 后续作为独立 Adapter |

> **实现前置核验**：锁定一组兼容的 DataFusion/Arrow/LanceDB/LadybugDB 版本，运行 Windows x64 clean-build、运行测试与打包测试，尤其核对 LadybugDB 原生库/Rust API、编译工具链、许可证、动态库分发和实际线程安全约束。版本号在验证后记录到 `Cargo.lock`、构建说明及发布清单，不在此未经测试地承诺具体组合。

## 5. 统一知识对象与数据模型

### 5.1 原则

1. 使用应用生成的**全局稳定逻辑 ID**，不同引擎共享 ID；不要以 Lance 物理 Row ID 或图内部节点 ID 跨引擎关联。
2. 一切结果都应能追溯到文件路径、消息 ID、行号/页码、内容版本和提取证据。
3. 原始文件是事实来源，索引是可重建派生状态；聊天导出与 Agent 记忆应保留原始来源引用。
4. 将“确定的结构关系”和“模型推断的语义关系”区分存储，后者保存 `confidence` 与证据。
5. 文件移动、重命名、重新切 Chunk、Embedding 模型更换都应可增量处理。

### 5.2 SQLite 逻辑表（建议）

```text
sources(source_id, kind, root_uri, config, enabled)
files(file_id, source_id, path, content_hash, size, mtime, version, status)
documents(doc_id, file_id, document_type, title, language, version)
chunks(chunk_id, doc_id, ordinal, start_offset, end_offset, text_hash, version)
code_symbols(symbol_id, file_id, qualified_name, kind, span, parser_version)
conversations(conv_id, source_id, title, started_at)
messages(message_id, conv_id, role, content, created_at, source_ref)
memories(memory_id, title, content, created_at, provenance)
index_jobs(job_id, object_id, target_engine, operation, version, state, retries)
index_versions(engine, active_generation, status, updated_at)
```

可根据实际性能进行规范化和增减；初期不用一次实现所有表。代码片段与聊天消息也可以进入统一 Chunk 表，只需保留 `source_kind` 和 `object_id`。

### 5.3 LanceDB 向量记录（建议）

```text
chunk_id, object_id, source_kind, content, embedding,
embedding_model, embedding_version, content_hash, index_generation
```

检索采用稳定的 `chunk_id` / `object_id` 与其他引擎 JOIN。索引重建时可通过 `index_generation` 管理可见版本。

### 5.4 LadybugDB 图模型（建议）

节点：`File`、`Document`、`Chunk`、`Feature`、`Function`、`Class`、`Module`、`Conversation`、`Message`、`Memory`。<br>
边：`CONTAINS`、`DEFINED_IN`、`IMPORTS`、`CALLS`、`IMPLEMENTS`、`DESCRIBES`、`MENTIONS`、`DISCUSSES`、`RELATED_TO`、`DERIVED_FROM`。

推断边至少保留：`evidence_object_id`、`method`、`confidence`、`extractor_version`。语义推断关系默认不等同于编译器确认的引用关系。

### 5.5 统一 ID 示例

```text
SQLite:   symbol_id = S123, file_id = F456
LanceDB:  chunk_id  = C789, symbol_id = S123
Ladybug:  (:Function {symbol_id: 'S123'})-[:DEFINED_IN]->(:File {file_id: 'F456'})
```

### 5.6 Agent Memory

工作区主机保存记忆 ID、修订和作用域。已发布的记忆以统一对象进入关系、全文、向量和图索引，使用版本化边链接原始资料。读取权限覆盖记忆及支持其正文的证据。撤回或撤销授权在旧代际的读路径也生效。桌面、MCP 和已配对设备提交同一类记录，并共享版本、引用和发布回执。[字段、权限和验收](agent-memory.md)

## 6. 文件导入、解析和索引生命周期

```text
授权目录 → 初始扫描 → 文件识别/排除 → 内容 Hash / Version
       → 文档/代码解析 → Chunking → Embedding → LanceDB
                            └── Entity/Relation Extract → LadybugDB
       → SQLite Catalog / Index Job → Index Reconciliation
```

**文件目录**：扫描得到目录层级，新增、修改、删除通过文件事件 + 周期性校验组合发现。Windows 的文件监听不能替代全量对账。

**代码**：优先利用 Tree-sitter/AST 构造 `File → Symbol`、`IMPORTS` 等确定性关系；函数调用图可能受动态调用、宏、反射影响，必须带完整性说明。

**文档/聊天**：规则、路径、术语、标识符和 Embedding 可生成候选关联；LLM 仅用于辅助抽取并保留证据，不将高相似度自动视为确定关系。

**Chunk 策略**：文档按标题/段落，代码优先按语法边界（函数/类），超长对象再按 Token 窗口切分并保留定位范围；记录 Chunk 算法和版本。

**Embedding**：本地模型优先，模型名称、维度、归一化/距离度量和版本必须进入索引元数据；更换模型时新建代际索引，不混用不同向量空间。

**索引一致性**：SQLite 保存权威 Catalog 与任务状态；三库之间无共享原子事务。采用幂等任务、版本标记、重试、对账和失败修复；查询只消费声明为有效的索引代际。不要承诺单机多个引擎天然共享 ACID 快照。

**删除与移动**：明确 `delete`、`move`、`rename`、内容更改的状态机；删除既要更新 Catalog，也要回收向量和图中的派生索引，并支持崩溃后补偿。

## 7. 跨引擎查询设计

### 7.1 用户查询执行链

示例问题：“某个分布式查询特性有哪些设计文档、关联代码和历史讨论？”

```text
User Query
    ↓ Query Embedding / Keywords
VectorSearchExec(LanceDB): TopK(document/code chunks)
    ↓ candidate object IDs + similarity scores
BatchApplyExec → GraphExpandExec(LadybugDB)
    ↓ (root_id, related_id, relation, evidence)
BatchLookupExec(SQLite): file/message metadata
    ↓ Arrow RecordBatch
DataFusion: Join / Dedup / Rank / Filter / Project
    ↓ evidence bundle (file path, symbol, line span, message ref)
RAG Context Builder → Answer with citations
```

要保留可选的“向量 + 全文 + Rerank”路径作为检索 Baseline，不强制每个查询走图扩展；图扩展应有跳数、类型、节点数和时间预算限制。

### 7.2 逻辑算子层

传统：`Scan`、`Filter`、`Project`、`Join`、`Aggregate`、`Sort`、`Limit`。

拟扩展：

- `VectorTopK(input, query_vector, metric, k, filter, approx_properties)`
- `GraphExpand(seeds, pattern, min_hops, max_hops, dedup_semantics)`
- `BatchLookup(input_keys, key_column, projection)`
- `BatchApply(outer, parameter_binding, inner)`
- `RemoteSubplan(engine_id, subplan)`（远程阶段可选）

这些是项目自定义语义，**不能过早将 ANN Top-K 退化成 `Scan + DistanceUDF + Sort + Limit`**，否则可能丢失近似检索、过滤顺序与索引能力信息。

### 7.3 物理算子层

| 算子 | 工作 | 初版实现 |
|---|---|---|
| `VectorSearchExec` | 调用 LanceDB 原生 ANN/向量检索，输出 ID/Score | Adapter 调用 |
| `GraphExpandExec` | 接收多个起点执行图遍历，输出根与邻居关联 | Adapter 调用 |
| `BatchLookupExec` | 将对象 ID 批量下推 SQLite | 参数化 SQL |
| `BatchApplyExec` | 收集并发参数 Batch，触发内侧引擎，保留关联 ID | V0.2 实现 |
| `JoinExec`/`AggregateExec` | 跨引擎结果关联、去重、排序/聚合 | 尽量复用 DataFusion |
| `ParameterExchangeExec` | 跨进程/节点参数交换 | 后续增加 |
| `ResultExchangeExec` | 跨进程/节点结果回传/分区 | 后续增加 |

**关键约束**：`TableProvider::scan` 用于生成计划，真实数据库 I/O 应在 `ExecutionPlan::execute()`/异步输出流阶段进行；不要在规划阶段执行完整远程/图查询。

### 7.4 BatchApply 语义

```text
Outer RecordBatch(chunk_id, object_id)
      ↓ collect/deduplicate parameters
ParameterBatch(batch_id, root_id, parameter_id)
      ↓ execute GraphExpand in one batch
Inner Results(root_id, related_id, relation)
      ↓ correlate by root_id, not output arrival order
Arrow Stream → DataFusion join/rank
```

- 嵌入式通过 Rust API/线程池调用；远程通过 RPC / Arrow Flight 等实现相同抽象。
- Batch 应支持并行请求、背压、超时、取消、分页与有限 in-flight 数量。
- 图遍历结果保留 `root_id`，并在每个根用户范围内去重；共享邻居不能跨根用户误删。
- 对同步原生引擎调用使用专门阻塞线程池，不阻塞通用异步 Executor。

### 7.5 SQL 形态与逐步实现

**V0.1**：用显式 Rust/CLI 编排先验证正确性，不为完整 SQL 语法开发阻塞。

```rust
// 说明性伪代码，非现成 crate API
let hits = lance.vector_search(question_embedding, 100).await?;
let links = graph.expand_batch(hits.object_ids(), 1, 2).await?;
let metadata = sqlite.lookup_batch(links.related_ids()).await?;
let evidence = general.join_rank(hits, links, metadata).await?;
```

**V0.2 已交付**：通过 `vector_search`、`knowledge_evidence` 和 `fraud_neighbors` 等扩展表函数规划专用算子，外层 SQL 可做过滤、聚合和 `JOIN`。预编排流程内部可传递批量参数；SQL 作者还不能把左关系列传给任意图或向量子查询。[V0.2 验证记录](validation-v0.2.md)

**V0.3.x 优先设计**：通过 `VECTOR_TABLE` 和 `GRAPH_TABLE` 描述向量与图计算，用 `LATERAL` 将已有行的字段绑定到下游引擎参数。普通关系主键等值连接可优化为参数化回查。统一 Catalog 暴露向量空间、图模式及关系查找能力，Apply 将 SQL 的逐行关联编译为按批执行。保留旧表函数的调用兼容性。原方案中的 `LATERAL GRAPH_EXPAND(..., h.object_id, ...)` 对应由命中列驱动 `GRAPH_TABLE` 的图模式。[语法、示例和规划设计](multimodal-sql.md)

### 7.6 优化策略及正确性边界

初期实现固定的 `VectorTopK → Batched GraphExpand → BatchLookup → DataFusion Join`。后续枚举：

1. 小结果集：集中式/嵌入式 Batch Lookup。
2. 中大结果集：批量参数化与并行子计划。
3. 多重关联重叠：先去重关联 ID、复用 Lookup/评分，再 JOIN 回根对象。
4. Graph-first / Vector-first：由选择率、Fanout、代价及查询语义决定。

**语义底线**：全局 Top-K 后过滤与先过滤再 Top-K 通常不等价；近似 ANN 的召回特性必须显式记录。图去重粒度、路径长度、路径方向、NULL 与权限过滤不可随意重排。

关系型子计划先按同一数据源识别候选，由适配器验证语义和权限，再将可下推部分编译成原生 SQL。V0.3.x 先落地 SQLite 的 `COUNT` 聚合下推，V0.4 将能力契约用于外部关系引擎，V1.x 比较跨引擎候选计划的总成本。[异构查询优化与聚合下推设计](heterogeneous-query-optimization.md)

## 8. 插件与引擎扩展架构

企业模型认证、虚拟来源、消息与摄取适配器，以及 GitHub 插件市场的设计见[插件平台](plugin-platform.md)。

### 8.1 三类部署方式

| 模式 | 含义 | 例子 |
|---|---|---|
| Embedded | 随 App 内嵌或一起打包，进程内 API 调用 | SQLite、LanceDB、LadybugDB |
| Managed | 程序自动部署、启动并管理独立服务 | 后续 PostgreSQL、Neo4j、Qdrant |
| External | 连接用户已有实例，不管理其生命周期 | 后续现有 PostgreSQL/Neo4j |

### 8.2 三档能力等级

- **L1 Data Access**：Schema、Scan、Batch Lookup、过滤/列裁剪下推。
- **L2 Specialized Operator**：`VectorTopK`、`GraphExpand`、时序窗口、文本搜索等专用算子。
- **L3 Fragment Execution**：接受可序列化子计划、独立执行并流式返回结果；后续研究。

每个插件声明可支持的算子、Schema、过滤语义、索引、参数化与结果流能力；注册成功不代表支持全部 SQL 操作。

### 8.3 核心接口（概念模型）

```rust
// 伪代码：真实代码应采用 Result/async/trait object/能力协商等约束
trait EngineAdapter: Send + Sync {
    fn capabilities(&self) -> EngineCapabilities;
    fn get_schema(&self, object: &str) -> Result<Schema>;
    async fn execute_operator(
        &self,
        operator: SpecializedOperator,
        params: ParameterBatch,
    ) -> Result<ArrowBatchStream>;
    // 可选：远程 Fragment 下推
    async fn execute_fragment(&self, plan: SerializedFragment)
        -> Result<ArrowBatchStream>;
}
```

**插件注册 ≠ 任意原生代码热加载**。初版适配器编译进程序，由 Registry 运行时启停/配置；后续新增 Adapter 可走独立进程服务和稳定 RPC 协议。避免将未经验证的 DLL 直接加载进长期运行的应用进程。

### 8.4 Plugin Manifest（示例）

```yaml
plugin:
  id: ladybug
  version: 0.1.0
  api_version: 1
engine:
  model: graph
  mode: embedded
capabilities:
  - graph_pattern_match
  - graph_expand
  - batched_seed_lookup
limits:
  supports_fragment_execution: false
```

建议为插件增加 health、资源要求、版本兼容、Schema/算子能力、许可提示、数据目录管理与生命周期状态。后续 `engine add/remove/doctor` 由 Engine Manager 管理；删除插件默认不删除用户持久数据。

## 9. Windows Standalone 产品与安装方案

### 9.1 用户体验目标

```text
下载安装包（MSI / setup.exe）
→ 安装并启动
→ 选择授权索引目录
→ 选择本地 Embedding 模型 / 允许的外部服务
→ 后台建立索引（显示进度与错误）
→ 搜索 / 查看关联图 / RAG 问答 / SQL 高级模式
```

终端用户**不需要安装** Rust、Python、Docker、C++ 编译器或额外的数据库服务器。

### 9.2 工程模块边界

Tauri 仅负责 UI 和桌面集成；Rust Core 独立作为库，可以被 CLI、测试和未来 MCP Server 复用。可根据启动稳定性决定将 Core 直接嵌入 Tauri 后端，或封装为本地 Sidecar 服务。

建议数据目录（示意）：

```text
%LOCALAPPDATA%/YourApp/
  catalog.db
  vectors/
  graph/
  models/
  cache/
  logs/
  config/
```

不应自行改动用户原始文件；索引失败允许重建。支持用户自定义数据目录、导入/导出、卸载时保留数据。

### 9.3 本地开发 vs Docker Compose

- **主路径：Embedded Windows 开发**。直接测试最终桌面形态和跨引擎内存执行。
- **辅助路径：Docker Compose**。用于外部 PostgreSQL/Neo4j/Qdrant Adapter 测试，不是 Windows Standalone 用户的依赖。
- 早期进行 Windows clean-build / MSI 安装 / 动态库打包 / WebView2 兼容测试，以免临近发布时发现本地引擎不能正常分发。

## 10. 推荐代码仓结构

```text
pc-knowledge-engine/
├── crates/
│   ├── core/                 # API、配置、工作空间
│   ├── catalog/              # 统一 ID、SQLite Schema、版本与任务
│   ├── ingestion/            # Scanner、Watcher、Parser、Chunker
│   ├── embedding/            # Embedding Provider 接口
│   ├── query/                # DataFusion Session、计划/执行
│   ├── operators/            # VectorSearch/GraphExpand/BatchApply
│   ├── adapter-sdk/          # Engine Capability、Batch、错误协议
│   ├── adapter-sqlite/
│   ├── adapter-lance/
│   ├── adapter-ladybug/
│   ├── retrieval/            # 召回、图增强、融合排序、证据组装
│   └── cli/
├── apps/
│   └── desktop/              # Tauri + Web UI（V0.3）
├── examples/
│   └── feature-trace/        # 文档→代码→聊天示例
├── fixtures/                 # 脱敏/合成测试语料
├── benchmarks/              # Baseline vs Graph RAG
├── tests/                    # Cross-engine / recovery / E2E
├── docs/                     # ADR、SQL 设计、插件协议、用户指南
└── Cargo.toml
```

**仓库策略**：只维护自身代码和锁定依赖，不复制多个数据库的完整源码；若需修改上游，优先提独立补丁或有界 Fork，并记录维护成本。

## 11. 分阶段开发计划与验收

### V0.0：环境与技术冒烟（先决条件）

**任务**：建立 Rust Workspace，锁定依赖；验证 Windows x64 编译运行 DataFusion、SQLite、LanceDB、LadybugDB；创建/读取/持久化最小表，检查退出与重新启动。

**验收**：无需 Docker，可在 Windows 本机一次运行一个 Smoke Test，三库建表、写入、查询和重启恢复成功；有可复现的构建命令与依赖版本清单。

### V0.1：多引擎知识检索闭环（首要里程碑）

**范围**：

1. CLI 导入一小组 Markdown、代码和显式聊天记录。
2. SQLite 建立对象、文件、Chunk、消息与 Index Job 表。
3. 固定本地 Embedding Provider 或测试向量，将 Chunk 写入 LanceDB 并执行 Top-K。
4. 根据文件包含、代码符号及少量人工/规则关联，在 LadybugDB 建图。
5. 调用图引擎批量扩展候选 `object_id`，再从 SQLite 批量取元数据。
6. 用 DataFusion 或其关系算子归并为 `EvidenceBundle`，含分数、路径、位置、关联证据。

**验收**：一条 CLI 命令完成“文档/代码语义召回 → 图关联 → 元数据补全 → 来源列表”；至少有多对多关系、共享邻居、缺失对象、重复边的正确性测试；支持重启后查询。

### V0.2：真正的统一查询入口

**范围**：实现 `VectorSearchExec`、`GraphExpandExec`、`BatchLookupExec`、`BatchApplyExec`，在 DataFusion 的计划与执行层组合；选择 UDTF、Logical Extension 或简单内部 DSL 作为第一步，后续再导出 SQL 语法。

**验收**：一条统一查询可以执行三种引擎的子计划；`EXPLAIN` 可说明算子归属、参数流、Batch 数量；与 V0.1 返回结果一致；支持超时和取消。

### V0.3：完整 PC 知识库应用

**范围**：Tauri GUI、选择目录、增量索引、排除规则、搜索结果、关系浏览、RAG Context 与引用跳转；本地模型管理和可选云 Provider。

**验收**：Windows 安装包一键安装使用；普通用户无需配置各数据库；新增/修改/删除文件后可增量修复索引；出错后可查看任务与重试；离线工作正常。

### V0.3.x：统一多模 SQL 子句与跨引擎参数绑定

**范围**：只读 SQL 方言、版本化语法指南、向量检索子句、图模式与最短路、相关参数绑定及批量主键回查。展示计划中的驱动列、参数和批统计。详见 [统一多模 SQL 设计](multimodal-sql.md)。

**验收**：在一条新编写的 SQL 中让关系文本驱动向量检索、命中键驱动图匹配、邻居键驱动关系回查。用另一条 SQL 验证图结果可以驱动向量查询。校验结果与参考实现一致，并对照逐参数和完整物化两种基线。GUI 沿用可交互计划树。[开发计划](development-plan.md#统一多模-sql-实施顺序)

### V0.4：插件化与外部引擎验证

**范围**：Engine Registry、能力声明、Adapter SDK、Plugin Manifest；演示在不修改核心查询代码的情况下切换或新增图/关系 Adapter；可选 PostgreSQL、Neo4j 等外部插件。

**验收**：插件安装/注册/停用/诊断有明确流程；不同适配器满足一致性测试；已有数据库文件安全保留。

### V0.5+：查询与知识生命周期 Agent

查询 Agent 对主 Agent 提供自然语言接口，在独立上下文按方言版本加载语法包和请求涉及的 Catalog，生成、校验、执行只读 SQL 并返回引用。后续摄取、构建和维护角色通过工作区任务调用导入、索引发布和修复工具。用户可配置 LLM API，手写 SQL、本地查询和确定性索引流程不依赖该配置。[内置 Agent 设计](embedded-agents.md)

### 工作 IM、Agent 接入与跨设备里程碑

V0.7 加入合成工作对话真值；V0.8 交付会话授权、消息版本与跨资料追踪。V0.8.1 让三个 Agent 宿主在本机通过 MCP 完成同一案例。V0.9.1 由 Linux 客户端远程读写 Windows 主机，V0.9.2 交换角色验收无桌面 Linux 主机。两阶段都用真实两端复验。分布式查询执行继续按下列研究方向推进。[开发顺序与验收](development-plan.md#后续里程碑与验收)

后续外部 Agent 接入优先沿用宿主已配置的 LLM，通过 MCP 调用知识库的检索、参数化 SQL 和引用读取。预计先交付 DSH 安装包和显式的记忆管理，再为 DeepSeek Harness 提供按项目选择启用的自动召回。[模型路由](agent-integrations.md#模型只配置一次的接入方式) · [新增里程碑](development-plan.md#宿主模型与-agent-memory-里程碑)

### V1.x：研究增强（不阻塞首版）

- Cross-Engine CBO：Graph-first vs Vector-first、Batch 尺寸和结果复用的代价选择。
- 可序列化异构 Fragment、Remote Adapter、Arrow Flight/IPC、分布式 Exchange。
- 更完整的 SQL/PGQ 或 Cypher 组合、时间序列/流式插件。
- Agent 辅助生成自定义算子/Adapter：必须受限沙箱验证、语义对照测试、人工/策略批准后上线。

### 11.1 初版原型的实施顺序（历史）

1. 实测 LadybugDB/LanceDB 在同一个 Rust/Windows 构建中能否稳定共存。
2. 定义 `object_id`、`chunk_id`、`source_ref` 和统一 `EvidenceBundle`。
3. 制作包含 10～30 份设计/代码/聊天条目的脱敏 Fixture，并人工标注关联真值。
4. 跑通单一查询链：LanceDB Top-K → LadybugDB 关联 → SQLite Lookup → DataFusion Merge。
5. 固化集成测试后，再把流程抽象成 DataFusion 自定义算子。

## 12. 测试与质量指标

### 12.1 正确性

- 三库重启持久化，ID 映射一致，文件路径及来源跨度可追溯。
- 图遍历的方向、深度、根关联、去重严格符合声明语义。
- Chunk 更新/删除/重索引后，不应静默返回已经失效的引用。
- 多引擎执行结果与小数据集的人工 Reference 实现一致。
- SQL/Batch 执行可处理中途取消、空结果、重复 ID、NULL、超长文档等情况。

### 12.2 检索质量

至少准备两条可复现的基准：

- **Baseline**：向量或向量 + 全文 + Rerank，不使用图扩展。
- **Enhanced**：相同初始召回 + 图关联扩展 + 跨引擎 JOIN + Rerank。

建议记录：Recall@K、nDCG@K、证据定位准确率、答案引用正确率、P50/P95 查询延迟、索引耗时、磁盘和内存占用。先记录实测基线，再制定可量化性能目标，避免未经 Benchmark 预设硬性倍数。

### 12.3 执行引擎观测指标

`query_id`、算子执行时间、输入/输出行数、Batch 数、Graph Fanout、去重前后数量、索引命中、Adapter 转换字节数、内存峰值、错误/取消和等待时间。后续 Remote 模式再增加 RPC 数与网络字节数。

## 13. 安全、隐私与稳定性

- **默认本地**：只处理用户选定的目录，明确是否允许在线模型 API；提示外发数据范围。
- **敏感内容**：默认排除 `.env`、密钥、凭据、Token 文件、Git 私钥等；允许用户定制排除规则和删除索引。
- **数据权限**：打开源文件、导出上下文、索引网络路径等操作遵守系统权限；RAG 不应越过源对象的访问约束。
- **模型与图推断**：保留 provenance/confidence，不把生成关系当作客观事实。
- **故障隔离**：对原生数据库库调用增加限额、超时、panic/错误处理；后续可用独立 Sidecar 提高隔离。
- **数据恢复**：SQLite 任务日志、幂等索引作业、定期一致性校验及备份/重建文档。
- **插件安全**：初版采用内置、锁定版本的 Adapter；第三方插件实施签名/来源验证、权限约束与用户确认，避免自动执行不可信代码。

## 14. 主要技术风险与应对

| 风险 | 影响 | 对策 |
|---|---|---|
| Windows 原生依赖打包复杂 | 无法真正一键安装 | V0.0 优先进行 clean-build 与安装包冒烟 |
| DataFusion、LanceDB、LadybugDB 依赖和 Arrow 版本冲突 | 编译/运行问题 | 锁定兼容版本；必要时 Adapter 边界做受控转换 |
| 图构建误匹配 | RAG 噪声变大 | 确定性关系优先，推断关系附证据/置信度，设置跳数预算 |
| Chunk/符号 ID 随文件变更漂移 | 引用失效 | 稳定逻辑 ID + 内容 Hash + 版本映射与补偿更新 |
| 三引擎缺少跨库事务 | 部分索引不一致 | SQLite Job Journal + Index Generation + Retry/Reconcile |
| 嵌入式引擎阻塞异步线程 | UI/查询卡顿 | 专用 Blocking Pool、限流、后台索引任务 |
| 图查询 Fanout 爆炸 | 延迟/内存失控 | Batch 上限、节点扩展上限、深度限制、超时与候选剪枝 |
| 自动图关联未带来收益 | 产品复杂度收益不足 | 维护相同检索任务的 Baseline/Enhanced A/B 评测 |
| 一开始把插件框架做得过于通用 | 开发延期 | 先做三个内置 Adapter；通用 SDK 在 V0.4 整理 |

## 15. 待决问题及默认处理

| 问题 | 当前默认决策 | 何时确认 |
|---|---|---|
| 首个 Embedding 模型 | 用可替换 Provider；V0.1 可以用固定小模型/测试向量 | V0.0/V0.1 |
| 首批支持的代码语言 | 先以 Rust/Python/C++ 中一两种为测试 Fixture，具体按样本决定 | V0.1 |
| 全文索引落在哪一层 | 先可复用 SQLite FTS 或 LanceDB 支持的检索路径，以实测为准 | V0.2 |
| SQL 扩展语法 | V0.2 表函数保留；V0.3.x 候选为 `VECTOR_TABLE`、`GRAPH_TABLE` 与 `LATERAL` | 锁定依赖版本的绑定和规划原型 |
| Ladybug 原生库链接方式 | 以 Windows clean-build 与最终安装包稳定性决定 | V0.0 |
| Graph 关系实体规范 | 先用 File/Chunk/Symbol/Feature/Message 最小集合 | V0.1 |
| GUI 技术栈 | 优先 Tauri 2，不作为 V0.1 前置依赖 | V0.3 |
| 外部数据库优先级 | PostgreSQL / Neo4j 作为 External Adapter 优先候选 | V0.4 |

## 16. 项目完成定义

**MVP（V0.1）完成**：个人 PC 上无 Docker、无外部数据库服务，CLI 可以导入本地开发文档/代码/聊天示例，生成 SQLite、LanceDB、LadybugDB 三类索引，执行一次真实跨引擎检索并返回带来源证据的结果，重启后继续可用。

**产品初版（V0.3）完成**：Windows 用户可通过安装包运行；选择目录后自动增量索引，通过 GUI 查设计、代码与历史聊天关系，并为 RAG 提供可追溯 Context；能够查看并修复索引异常。

**统一多模 SQL 初版（V0.3.x）完成**：用户可直接组合向量、图与关系查询子计划，按 `LATERAL` 把上游列绑定到下游参数。方言规范随版本发布，银行链路和最短路用例可在 CLI 与桌面计划树中复验。

**引擎平台初版（V0.4）完成**：不修改 General Engine 的核心查询代码，即可新增/替换至少一个 Adapter，并由 Registry 声明能力、统一查询入口调用和执行契约测试。

**跨设备个人工作区的完成标准（拟验收）**：同一组合成 IM、设计、代码与测试，分别以 Windows 和 Linux 为工作区主机运行。两端能读取本次获准的证据，通过幂等写任务追加测试记录，再从另一端查到同一个记录 ID 和发布版本。撤销私聊范围或设备凭据后，新请求立即遵从新授权。各宿主的实际版本、网络中断重试以及未支持项随验收记录公布。

---

## 附录 A：推荐研究/项目资料

- [Apache DataFusion](https://datafusion.apache.org/)：SQL、逻辑计划、物理执行、扩展接口。
- [Apache Arrow](https://arrow.apache.org/)：列式表示、RecordBatch、数据交换。
- [LanceDB](https://lancedb.com/) 与 [Lance](https://lance.org/)：嵌入式向量与多模数据索引。
- [LadybugDB GitHub](https://github.com/LadybugDB/ladybug)：嵌入式图查询及 Rust/Windows 集成需以锁定版本验证。
- [SQLite](https://www.sqlite.org/)：关系元数据和事务持久化。
- [Tauri](https://tauri.app/)：Windows 桌面端和安装包。
- [Apache Calcite](https://calcite.apache.org/)：后续参考跨引擎 Convention、Converter 和代价优化。

## 附录 B：后续讨论时保持不变的设计原则

1. **产品优先 Standalone，研究重点仍是 Multi-Engine Compute。**
2. **General Engine 统一计划与组合，专用引擎保留各自的最佳算法。**
3. **跨引擎关联优先 Batch 参数化，不做逐行同步往返。**
4. **Adapter 是引擎能力层，不要求所有插件直接执行通用物理 Fragment。**
5. **真实业务数据与来源证据优先，图增强效果必须通过 Baseline 对照。**
6. **避免过早 Fork、过早分布式和过早建设大型插件系统。**

# 异构查询优化与关系聚合下推

V0.9.2 已以同一条银行三模查询和项目证据链 SQL 对比逐参数、批处理和完整物化。银行查询批处理把回表调用从 63 次减到 5 次，将最大输入批限制为 32 行。分别记录冷进程与同进程预热成绩。[本轮基准](validation-v0.9.2.md#跨引擎参数化执行)

本文细化 [总体架构 §7.6](architecture.md) 的跨引擎优化路线。首个验收目标是让 `SELECT COUNT(*) AS user_count FROM fraud.user_behavior` 由 SQLite 完成聚合。查询语法和三个调用入口共用同一优化规则。V0.4 已验证 SQLite、PostgreSQL 和外部关系插件，下面的扫描计划来自 V0.3.3。[实现边界与测量](validation-v0.4.md)

## 当前计划的边界

以 8,192 个合成图用户的工作区复验，统一 SQL 和对原生 SQLite 行为表的只读 `COUNT(*)` 均返回 **8,160**。统计对象是行为表有记录的用户。当前计划如下。

```text
ProjectionExec（输出别名 user_count）
  AggregateExec（DataFusion 按输入行计数）
    ProjectionExec（零列，保留行数）
      CooperativeExec（DataFusion 流的协作式调度）
        SqliteRelationScanExec（SQLite 主键分页）
```

回退路径的 `SqliteRelationScanExec` 每页读取最多 256 行以及行为表的四个列，构造 Arrow 批次。`ProjectionExec: expr=[]` 去掉所有列，仍保留批次的行数。`AggregateExec` 汇总这些行。原有 `Provider::scan` 接收投影索引，用 Scan 上方的 DataFusion 投影实现，过滤和 LIMIT 参数在此路径被忽略。扫描接口的参数不包含上层聚合表达式。`SqliteApplyExec` 的主键批量回查沿用原有逻辑改写。[扫描 Provider](../crates/core/src/unified.rs) · [SQLite 旧扫描](../crates/core/src/unified/multimodal/adapters.rs) · [DataFusion 的 TableProvider 接口](https://docs.rs/datafusion-catalog/54.1.0/datafusion_catalog/trait.TableProvider.html)

## 下推计划与适配器契约

在 DataFusion 已绑定、表达式和类型已解析的逻辑计划上识别可下推的连续子树。先生成同一数据源的候选，逐层扩展投影、谓词及聚合，通过语义检查后选择覆盖范围合适的子树。V0.4 加入同源 JOIN 时，需要在等值连接拆成 `SqliteApplyExec` 等专用算子之前比较候选，否则已拆分的逻辑树会掩盖原本可用的同源计划。CLI、GUI 与 Agent 通过同一计划入口。物理规划沿用现有 DataFusion 扩展接口，生成一个执行原生查询并返回 Arrow 批次的节点。

| 契约 | 要求 |
|---|---|
| 数据源归属 | Catalog 为登记对象提供引擎和实例标识、原生表名、类型与权限约束。同源要求同一原生连接可见、兼容的快照和权限。两个 SQLite 文件通常分开规划。 |
| 能力与等价性 | 适配器按操作、表达式和输入类型声明 `Exact`、`Inexact` 或 `Unsupported`。`Inexact` 的初版用途是保留全部可能匹配行的预过滤，并由 DataFusion 重检。若剩余过滤仍可能改变聚合输入，聚合留在 DataFusion。 |
| 计划编译 | 适配器将已绑定逻辑片段编译为自己的方言，以 Catalog 标识符构造 SQL，以绑定参数传值。输出字段顺序、别名、Arrow 类型和可空性须与原逻辑子树匹配。查询继续受只读、访问范围、超时和取消约束。 |
| 执行与回退 | 普通 EXPLAIN 仅显示计划，不执行原生 SQL。不支持的片段在规划时保留 DataFusion 算子。选定的原生查询在运行失败时传播错误，避免在已输出部分结果后隐式重新执行。 |

V0.4.1 的进程插件用清单声明已验证的精确能力。宿主以同一关系编译器生成原生 SQL，调用插件执行并将结果转换为 Arrow。基础扫描由每个插件实现。未声明或不可精确翻译的操作保留在 DataFusion。[插件协议与能力表](engine-plugin-sdk.md)

首个查询的目标计划如下。DataFusion 仍可负责输出别名或客户端排序等后续操作。

```text
SqliteQueryExec [SQLite]
  SELECT COUNT(*) AS user_count FROM "user_behavior"
  输出 user_count: Int64 NOT NULL
```

聚合在源端读取并计数，跨执行边界只返回一行。在嵌入式 SQLite 中可减少分页、类型转换和 Arrow 批次构造；在远端关系库中还能减少传输字节和往返次数。源端仍承担查询计算，过滤选择率低或分组接近每行一个组时，收益要取决于实测。成熟联邦系统也会在计划中展示实际发送到数据源的 SQL。[Databricks 联邦查询](https://docs.databricks.com/aws/en/query-federation/database-federation#view-system-generated-federated-queries)

## 首版范围与语义

- `fraud.user_behavior` 作为首个关系源。实现列裁剪、可证明等价的整数比较谓词、全局 `COUNT(*)`，随后增加 `COUNT(列)` 和整数键 `GROUP BY`。下推必须保留逻辑表的行可见性。例如当前合成行为表按正整数 ID 分页，原生查询要确认该约束已由数据契约保证，或显式保留相同范围。`knowledge.objects` 的启用来源、代际与应用侧派生字段单独建模后逐项开启能力。
- `COUNT(*)` 计所有可见行，`COUNT(列)` 跳过 NULL。全局空输入返回一行 0，带分组的空输入返回零行。聚合函数名称、类型和 NULL 规则须经对照测试。`SUM` 的整数溢出、浮点精度，文本的排序规则及 SQLite 动态类型等需要单独验证，再开放 `SUM`、`AVG`、文本分组或 `DISTINCT`。[SQLite 聚合函数语义](https://sqlite.org/lang_aggfunc.html)
- 同源片段可作为异构计划的一个输入。分区或多源的部分聚合可后续引入，只合并定义明确且等价的中间状态，例如对独立分区的计数求和。跨引擎 JOIN、`LEFT JOIN` 补空和相关 `LATERAL` 存在行倍增或依赖限制，重排和预聚合须证明等价。同样，向量 Top-K 与其外层过滤的先后顺序按原查询保留。

## 实施与验收

| 阶段 | 交付 | 验收 |
|---|---|---|
| V0.3.x | SQLite 逻辑片段识别、参数化原生 SQL、`COUNT` 及支持的投影/谓词；随后实现整数 `GROUP BY` | 同一快照比对原生聚合与原 DataFusion 路径；覆盖空表、NULL、过滤边界、不支持的谓词、取消。银行 `COUNT(*)` 只有一个原生请求，SQLite 只返回一行，计划中无 DataFusion 聚合。 |
| V0.4 | 复用能力契约验证外部关系源，优先 PostgreSQL；增加有条件的同连接 JOIN 与聚合组合 | 用关闭下推的等价 DataFusion 计划做 A/B。同一数据、参数与快照对比结果、下推范围、原生调用数、跨边界行数/字节、首行延迟和 P50/P95。 |
| V1.x | 有约束的跨引擎代价优化 | 使用统计信息估计基数、选择率、分组数和图 fan-out，比较源端计算、连接/RTT、编解码与传输、DataFusion 剩余计算的总成本。统计信息不足时沿用规则选择并标注依据。按 `LATERAL` 依赖、Top-K、排序和快照语义限制计划枚举。 |

EXPLAIN 与 GUI 计划树展示引擎、下推操作、原生 SQL 模板及剩余算子。参数值和凭据不进入计划文本。EXPLAIN ANALYZE 分开报告原生执行耗时、返回行数与字节及数据交换耗时；本机测试记录实际 Arrow 交换量，远端同时记录可测量的传输量。指标用于区分减少数据交换和降低端到端时延两个效果。

# 统一多模 SQL 设计与语法草案

设计草案基于 DataFusion 54.1.0。首版实现标记为 `multimodal-sql/0.1`。[当前可执行语法](multimodal-sql-agent.md)供手写 SQL、主 Agent 和内置查询 Agent 共用。部分设想的表名和执行路径仍是设计示意，实际使用 `kb catalog` 核对已登记对象，银行端到端查询以 [可执行示例](../fixtures/fraud/fraud-multimodal.sql) 为准。

## 1. 设计决策

任意引擎产出的表可以进入 SQL 的 `FROM`、CTE 和 `JOIN`。通过 `LATERAL` 显式声明右侧依赖左侧的一行，向量检索、图匹配和关系查找共享同一种参数传递方式。业务筛选、评分和工作流由 SQL 作者写在语句中。`knowledge_evidence` 和 `fraud_neighbors` 继续兼容已有调用，并可在实现等价后复用通用执行算子。

Databricks 官方示例用 `LATERAL` 把关系列传给 `VECTOR_SEARCH` 的 `query_text` 或 `query_vector`。本项目借鉴这种依赖关系与每个输入独立 Top-K 的语义。Databricks 文档分别描述 AI Search 表函数和 Lakehouse Federation 的外部数据源下推，两者提供不同的参考。Databricks 的 `NEAREST BY` 也说明了逐行请求的吞吐限制。本项目用显式子句保留算子语义，再按适配器能力合批。图子句采用 SQL/PGQ 风格的有限子集，复用 `GRAPH_TABLE`、`MATCH` 和 `COLUMNS` 结构。[Databricks VECTOR_SEARCH](https://docs.databricks.com/gcp/en/sql/language-manual/functions/vector_search#text-queries-on-indexes-with-embedding-source-columns) · [Databricks Lakehouse Federation](https://docs.databricks.com/aws/en/query-federation/database-federation) · [Databricks NEAREST BY](https://www.databricks.com/blog/nearest-join-scaling-vector-search-databricks-runtime) · [DuckDB 图查询示例](https://duckdb.org/docs/current/guides/sql_features/graph_queries)

## 2. 最小语法

以下 EBNF 定义扩展产生式。关键字大小写不敏感。`identifier`、`qualified_name`、字符串及数值字面量沿用 SQL 的分词和引用规则。扩展关系必须显式取别名。

```ebnf
extension_relation = ( vector_table | graph_table ), "AS", identifier ;
extension_join = "CROSS JOIN LATERAL", extension_relation
               | "LEFT JOIN LATERAL", extension_relation, "ON TRUE" ;

vector_table = "VECTOR_TABLE", "(", qualified_name,
               "QUERY", ( "TEXT" | "VECTOR" ), "(", query_input, ")",
               "TOP", positive_integer, ")" ;
query_input = scalar_literal | qualified_column | parameter_marker
            | "ARRAY", "[", number, { ",", number }, "]" ;
qualified_column = identifier, ".", identifier ;
parameter_marker = "$", positive_integer ;

graph_table = "GRAPH_TABLE", "(", qualified_name, "MATCH", graph_pattern,
              "WHERE", key_binding, [ "AND", key_binding ],
              "COLUMNS", "(", graph_column, { ",", graph_column }, ")", ")" ;
graph_pattern = vertex, edge, vertex
              | identifier, "= ANY SHORTEST", vertex, edge, "{", "1", ",", positive_integer, "}", vertex ;
vertex = "(", identifier, ":", identifier, ")" ;
edge = "-[", [ identifier ], ":", identifier, "]->"
     | "<-[", [ identifier ], ":", identifier, "]-" ;
key_binding = qualified_column, "=", ( scalar_literal | qualified_column | parameter_marker ) ;
graph_column = ( qualified_column | "PATH_LENGTH", "(", identifier, ")" ), "AS", identifier ;
```

- **作用域。** 独立 `FROM` 扩展关系使用字面量或客户端绑定的 `$1` 等参数。`LATERAL` 右侧可引用同一 `FROM` 内已出现在左侧的关系，包括此前扩展子句的输出。图变量只在本次 `MATCH`、`WHERE` 和 `COLUMNS` 内可见，且不能与左侧别名同名。首批扩展支持 `CROSS JOIN LATERAL` 与 `LEFT JOIN LATERAL … ON TRUE`。每行相关参数可以先在 CTE 中通过类型转换或计算得到，再在扩展中引用其列名。任意含扩展关系的相关子查询、跨查询块的扩展参数引用，以及任意 `ON` 表达式随后按需求扩展。客户端参数不参与对象名或模式语法的构造，向量参数按目标空间校验类型与维度。
- **Vector。** `QUERY TEXT` 接收文本，用索引声明的本地模型编码。`QUERY VECTOR` 接收数值数组或向量列，检查元素、有限值和固定维度。绑定的向量列必须具有兼容向量空间的 Catalog 登记，手写字面量按目标索引的空间解释。索引名及正整数 `TOP` 在规划期解析。返回索引声明的检索列及保留列 `distance`（越小越近）和 `rank`（从 1 开始）；初版使用精确检索，等距且位于 Top-K 边界的记录可任选。排序在每个输入内计算，最终输出顺序由外层 `ORDER BY` 指定。首批版本在 SQL 外层对已召回的结果过滤。候选集预过滤和近似召回需定义各自语义后再开放。
- **Graph。** 先支持单边有向匹配和单边类型的无权、有界 `ANY SHORTEST`。前者每条匹配边产生一行，可投影节点和命名边的标量属性。后者每对满足约束的端点最多一行，可投影端点标量属性和 `PATH_LENGTH`（边数），有同长路径只返回一种。首批不投影整条路径，也不支持 `ALL SHORTEST`、边权重、无向、多段模式或不设上界的遍历。`WHERE` 左值必须是已登记的端点主键，右值为同类型常量或 `LATERAL` 左侧列。必须绑定起点，终点可选。无匹配时返回空集。正整数上限还受引擎能力和工作区预算限制。
- **关系回查。** 优先支持 `JOIN` / `LEFT JOIN` 登记关系表的主键等值查找，满足等值语义且右侧适配器声明批量查找能力时，可按左侧键下推。也支持受限形态 `LEFT JOIN LATERAL (SELECT … FROM 已登记表 AS t WHERE t.主键 = 左关系.列) AS r ON TRUE`，投影为右表列，可改写成同一逻辑的主键 `LEFT JOIN`。一般关系查询继续由 DataFusion 规划。
- **NULL、重复与错配。** 扩展输入为 `NULL` 时按右侧空集处理，`CROSS JOIN LATERAL` 过滤该左行，`LEFT JOIN LATERAL` 产出一行空值补位。重复参数可以合并执行，输出仍按每一条左行的 SQL 多重集语义恢复。一条参数失败使整条查询失败，预算超限返回具体错误。平台不会把非法类型、维度或预算问题解释为空结果。

### Catalog 约定

关系列、向量索引及图各有自己的命名和能力声明。向量索引登记结果键、向量空间、维度、度量、模型与可投影字段。图登记节点标签、边标签、端点方向、主键及属性。关系表登记键、类型及批量读取能力。`object_id`、`chunk_id` 和 `user_id` 的业务含义由 Catalog 描述；跨域关联通过显式映射表，例如工单对象键到用户 ID。规划器按类型绑定，应用和 Agent 应查 Catalog 验证业务键，避免因两个 ID 恰好有同一类型就误连。规划可读取 Catalog 描述，读取数据和打开索引代际租约在执行阶段完成。同一查询的知识库图与向量索引固定到同一个已发布代际。

## 3. 示例

### 关系 → 向量 → 图 → 关系

下面用设想的 `fraud.query_signals` 和 `fraud.case_users` 表说明参数依赖。查询先按每条预警信号召回前三个相似工单，再以**命中工单映射出的用户**为根查两跳邻居，最后回查每位邻居的行为分。当前版本可直接运行的示例以 CTE 提供信号和工单映射，使用已登记的 `fraud.support_cases`、`fraud.social`、`fraud.user_behavior` 和 `knowledge.objects`。[可运行的银行 SQL](../fixtures/fraud/fraud-multimodal.sql)

```sql
WITH active_signals AS (
  SELECT signal_id, query_text FROM fraud.query_signals WHERE active = TRUE
), hit_users AS (
  SELECT q.signal_id, h.case_object_id, h.distance, c.user_id
  FROM active_signals AS q
  CROSS JOIN LATERAL VECTOR_TABLE (
    fraud.support_cases QUERY TEXT (q.query_text) TOP 3
  ) AS h
  JOIN fraud.case_users AS c ON c.case_object_id = h.case_object_id
)
SELECT h.signal_id, h.case_object_id, h.distance, h.user_id,
       g.neighbor_id, g.hops, b.behavior_score
FROM hit_users AS h
LEFT JOIN LATERAL GRAPH_TABLE (
  fraud.social
  MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{1,2}(n:Person)
  WHERE a.id = h.user_id
  COLUMNS (n.id AS neighbor_id, PATH_LENGTH(p) AS hops)
) AS g ON TRUE
LEFT JOIN LATERAL (
  SELECT u.behavior_score
  FROM fraud.user_behavior AS u
  WHERE u.user_id = g.neighbor_id
) AS b ON TRUE
ORDER BY h.signal_id, h.distance, h.case_object_id, g.neighbor_id;
```

这是跨引擎追踪明细。若用来做欺诈复核，可显式在后续 SQL 过滤根用户自身、按用户和邻居去重，再计算邻居风险比例。孤立用户及查不到行为记录的邻居按需要保留。验收通过计划和请求计数确认只有 `active_signals` 进入向量查询。

### 指定端点对的最短路

`fraud.path_requests` 表示假设的请求表，列为 `request_id`、`source_id` 和 `target_id`。当终点不可达时，保留请求行并令 `hops` 为 `NULL`。当前随仓库提供的示例用 `VALUES` 构造请求。[可运行的最短路 SQL](../fixtures/fraud/shortest-path.sql)

```sql
SELECT r.request_id, p.hops
FROM fraud.path_requests AS r
LEFT JOIN LATERAL GRAPH_TABLE (
  fraud.social
  MATCH route = ANY SHORTEST (a:Person)-[:Knows]->{1,8}(b:Person)
  WHERE a.id = r.source_id AND b.id = r.target_id
  COLUMNS (PATH_LENGTH(route) AS hops)
) AS p ON TRUE;
```

### 图 → 关系 → 向量

下例假设调用方提供含 `user_id` 和 `case_summary` 的关系表 `fraud.case_texts`。先按图中的一跳关系找用户，再让对应工单摘要驱动向量检索。实际编写查询时，从当前 Catalog 选择关联表或用 CTE 提供这两列。

```sql
WITH neighbor_cases AS (
  SELECT g.neighbor_id, t.case_summary
  FROM GRAPH_TABLE (
    fraud.social
    MATCH (a:Person)-[:Knows]->(n:Person)
    WHERE a.id = 2
    COLUMNS (n.id AS neighbor_id)
  ) AS g
  JOIN fraud.case_texts AS t ON t.user_id = g.neighbor_id
)
SELECT n.neighbor_id, h.case_object_id, h.rank
FROM neighbor_cases AS n
CROSS JOIN LATERAL VECTOR_TABLE (
  fraud.support_cases QUERY TEXT (n.case_summary) TOP 2
) AS h;
```

## 4. 编译与执行

V0.3.1 原型已能把普通关系 `LEFT JOIN LATERAL` 改写成等值左连接，并为没有匹配的输入返回 `NULL`。当时 `fraud_neighbors` 要求常量。自 V0.3.2 起，已实现的 `GRAPH_TABLE … MATCH` 和 `VECTOR_TABLE` 可直接绑定左侧输入列。[参数化执行验证](validation-v0.3.2.md)

```mermaid
flowchart LR
    A[SQLite 预警文本] -->|文本参数| B[LanceDB 每条预警 Top-K]
    B -->|工单对象键| C[SQLite 工单到用户映射]
    C -->|命中用户 ID| D[LadybugDB 批量图匹配]
    D -->|邻居 ID| E[SQLite 批量行为查找]
    E --> F[DataFusion 排序与结果]
```

1. **解析和绑定。** 对数据查询和 EXPLAIN 使用同一入口。用锁定的 sqlparser 分词，按表关系位置解析两个扩展，保留节点与原始区间；常规 SQL 交给 DataFusion。已读本地锁定源码，sqlparser 0.62.0 在 `LATERAL` 后按派生表或普通函数参数解析，当前 `Dialect` 没有自定义表因子的回调。首个原型可把扩展节点映射成带元数据的内部 AST 载体，由 `RelationPlanner` 接管并沿用 DataFusion 解析列和类型。载体只由前端产生、按位置标识并保留原别名，用户 SQL 无法自行引用；避免正则替换 SQL 和向通用表函数下发原始子句文本。若现有规划入口无法保留左输入或阻止错误去相关，由项目接管含扩展的 FROM/JOIN 绑定，再把已绑定的关系接回 DataFusion。两条路线均无需先 Fork 引擎。原型必须验证混合普通 JOIN、CTE、同名别名、嵌套和 `LEFT JOIN` 的列可空性。
2. **逻辑计划。** 扩展节点携带绑定后的 Catalog 对象、输入表达式及输出 Schema。显式的相关 Apply 持有左输入、参数槽、内侧算子和 `CROSS` / `LEFT` 类型。保留依赖列供物理计划使用，防止谓词下推或投影剪枝破坏依赖。`ExtensionPlanner` 负责产生物理计划。先只做可证明语义等价的优化，包括左侧先过滤、列裁剪、关系等值批量回查。
3. **批处理和关联。** 每个输入批为左行分配内部行号，将 `(行号, 参数槽值)` 编成类型化 Arrow 列。按完整参数元组去重，给唯一请求生成请求号，并保留请求号到左行号的多对多映射。适配器必须返回请求号或可无歧义恢复请求号的键，并声明每批完成边界。Apply 在批内以请求号关联结果，必要时补空，按批释放关联状态。查询级缓存若启用，按目标、模式、完整参数、权限和索引代际区分，并限制容量。即使原生引擎乱序返回，也不会把一条预警或路径请求的结果串到另一条。
4. **原生执行。** LanceDB 0.40.0 的本地锁定源码包含 `add_query_vector` 和返回 `query_index` 的测试；原型对照实际数据确认同索引同参数组合下的逐输入 Top-K 后再启用合批，兼测只有一个请求和无命中。图适配器把受支持的模式从已验证 AST 生成参数化 Cypher，优先验证按起点或端点对合批和每对端点的最短路。SQLite 对可下推键执行参数化批量查找，重复邻居键合并访问后按左行恢复。能力不足时使用有界逐参数回退，或在无等价执行时明确报错；保留真实调用计数。
5. **限额和展示。** 分别限制输入批行数、参数字节、并行请求、图跳数与扩展量、中间批内存和最终行数，沿用截止时间和取消信号。取消后停止发新批；已启动的阻塞原生调用结束前保留相应租约。普通 EXPLAIN 展示驱动列、目标引擎、模式、批策略及回退方式，不执行数据查询。EXPLAIN ANALYZE 和 GUI 计划树提供实际输入行、唯一请求、批次数、原生调用、峰值中间行及输出。点击 Apply 可读到“哪一列驱动哪个参数”，叠加相关依赖信息而不要求重做现有计划树。

## 5. 分段验收

| 步骤 | 可验证产物 | 完成条件 |
|---|---|---|
| M1 语法及绑定 | 同一 CLI 入口的语法、绑定和物理计划原型 | 验证左列可绑定到参数槽，缺少 `LATERAL`、未来别名、类型错误及不支持语法均有带位置的错误；验证只规划不执行；原 SQL 仍通过 |
| M2 矢量及图链路 | `VECTOR_TABLE`、`GRAPH_TABLE`、通用 Apply，端点对例子 | 常量与列参数均可驱动；每个输入独立 Top-K；重复、乱序、空集、NULL、无路径、同长路径及上限与参考结果一致 |
| M3 三引擎与可观测性 | 银行案例、SQLite 批量回查、CLI/GUI 计划树、语法手册 | 向量命中决定图根集合，图结果决定 SQLite 查找键；改动预警文本后图请求随命中变化；另验收图输出驱动向量查询；支持取消；对照批量和逐参数基线 |

性能实验用相同合成数据、相同查询语义和结果校验，分别对照逐参数原生调用与分阶段完整物化。报告预热方式、样本数、P50/P95、三个引擎调用次数、去重前后键数、峰值中间行/内存。验证批处理降低调用或物化开销，并如实呈现时延随根数和图密度改变的情况。旧银行样例的 354 ms 属于另一条查询，继续保留为历史基准。

## 6. 提供给 Agent 的语法契约

本节连同第 2 节是首版语法指南的基础。发布时将 EBNF、支持能力、合法/非法示例、错误码与方言版本形成可单独加载的语法包。对外发布版本必须对照同版本引擎的 `validate` / EXPLAIN 和合成工作区验收，示例随测试一起维护。未来查询 Agent 按引擎返回的版本加载对应语法包及本次 Catalog 子集，向主 Agent 暴露自然语言工具契约。[内置 Agent 设计](embedded-agents.md)

- 先取得可访问的关系、向量索引、图标签、键和参数类型。依赖外列时显式写 `LATERAL`，并使用 `别名.列`。
- 对向量用 `QUERY TEXT` 或 `QUERY VECTOR`，为每条输入声明 `TOP`。把 SQL 外层过滤视为对召回结果过滤。
- 对图声明标签、方向、起点键、允许跳数和所需 `COLUMNS`。可达性未知且需要保留请求行时使用 `LEFT JOIN LATERAL … ON TRUE`。
- 不合规样例包括缺 `LATERAL` 却引用 `q.query_text`、`TOP q.limit`、用无上界的 `*`、引用不存在的图边标签、用 `knowledge_evidence` 伪装成任意图查询。诊断优先给出源区间、错误码、期望类型或所需能力。

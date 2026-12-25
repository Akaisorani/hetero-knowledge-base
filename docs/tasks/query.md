# 04　异构执行引擎、NL2SQL 与数据洞察

[协作索引](../workstreams.md) · 已补原表排除、数值比较和无法完整解析时拒算的回归。**下一步用独立业务表测试跨库同名表和日期范围**，先确定时区、财务月份和明细排序规则，再扩展相对时间、前 N 条及并列项。

## 当前实现与设计

| 路径 | 实现与适用范围 |
| --- | --- |
| 本地表格 | [路由](../../crates/core/src/tables/route.rs) 选择已发布来源，核验哈希。[计算](../../crates/core/src/tables/sql.rs) 重新读原件，内存 SQLite 用参数查询、定点整数、分类汇总、极值及受限双表核对。索引摘要供发现。详见[表格专项](../table-query.md)。 |
| 统一查询 | [统一 SQL](../../crates/core/src/unified.rs) 及[多模算子](../../crates/core/src/unified/multimodal/)处理关系、向量、图、文本、IM 和事实。[引擎 SDK](../../crates/engine-sdk/src/lib.rs) 描述能力和可选统计，关系执行器负责下推、批量回查与本地组合。 |
| 自然语言与计划 | [策略](../../crates/cli/src/agent/strategy.rs) 约束候选。语义、权限和输出形状先于成本。[连接顺序](../../crates/core/src/unified/multimodal/relational/order.rs) 只对符合条件的 3 至 6 个叶子枚举连通子集。[反馈](../../crates/core/src/unified/learning.rs) 用成功执行记录校准。 |
| 数据洞察 | [外部源洞察](../../crates/cli/src/insights.rs) 生成可审核的摘要，桌面可对适用的排名问题查询原库。PostgreSQL 分组增量维护有独立实验。不能据此推断普通 Excel 或所有 SQL 视图均支持增量刷新。 |

## 依赖与交付

[02](ingestion.md) 维护工作表行号、索引目录和发布版本。本卡维护计算口径、`kb table`、`kb sql` 与 `kb ask` 的执行语义。[03](retrieval.md) 消费原文与统计证据。[06](desktop.md) 维护 `table_analysis` 的展示、条件及计算依据。涉及 [05](memory.md) 的历史反馈不得跨库和跨身份复用。[07](qa.md) 独立计算真值及比较结果。

## 已知问题与待办

1. 本地表格路由依赖文件名、列名和分类值匹配。[条件解析](../../crates/core/src/tables/sql/conditions.rs) 支持「华南排除撤销后金额合计」「金额为负」「金额>=-1.50且金额小于0」。排除只移除指定值，保留空分类。比较值按列精度转为定点整数。视图的 conditions 列出实际条件，params 对应 SQL 绑定，rows 是原表行数，matched_rows 是筛选后行数。此类筛选仅列筛选后的统计。识别到范围、否定等限定却无法完整执行，或问前 N 条明细，返回 notice。未覆盖任意自然语言、嵌套条件和多表筛选，普通摘要仍可同时显示全表与分类统计。
2. 每次统计有重读与建表成本。测冷启动与连续查询，决定是否需要按库、来源、版本和访问范围失效的只读缓存。确认 Excel 日期、未计算公式、空值、零、负数、冻结表头和重复键语义。
3. 全局计划只探索有界候选。补测高倾斜键、多跳高出度图、参数上限、缺失统计及真实网络延迟。把估算与实际传输量分列，按相同题意比较快慢 SQL。外部能力缺失时验证保守回退。
4. [公开数据改编](../modal-public-validation.md) 和 [联邦实测](../federated-cost-results.md) 的口径有限。尚无完整官方榜单、跨公网或商业系统同条件结论。

## 验收标准与证据

- 同一输入的统计与独立计算逐值相等。未执行条件须说明或要求澄清。原件变化、禁用、越权与同名表不得静默换源。详见 [07](qa.md)。
- 同语义计划比较列类型、空值、重复行及结果多重集，有序问题另比顺序。在正确性相同前提下报告耗时分布、往返、返回行、边界字节、峰值内存及计划选择。只测到估值时标明估值。
- 增量汇总对插入、更新、跨组移动、删除和重复执行逐组比对全量重算。失败时保留上次有效版本。

```powershell
cargo test -p kb-core --locked --offline --lib tables::
python -B apps/desktop/tests/table_conditions.py $kb
python -B scripts/verify-event-knowledge.py $kb target/debug/kb-sqlite-plugin.exe --model $model
python -B apps/desktop/tests/table_limits.py $kb
```

v1.8.2 在合成出库流水中把「排除撤销」算成仅计撤销，返回 2000.00，正确值为 96.80。[专测](../../apps/desktop/tests/table_conditions.py) 从 0/9 到 9/9，含 5 项精确统计、4 项拒算。同名文件歧义、按来源限域和未知来源均通过，尚未跨库。首轮候选 SHA-256 前缀 48be18fc6cf8，[表格回归](qa.md) 本地 E5、模拟回答、普通和分片各 18/18。追加否定措辞及 matched_rows 后 Rust 单测 4/4，涵盖空状态、重复交易、空结果、精度溢出及极值定位。第二轮候选 90418b15a0bf 重跑专测仍为 9/9，同名来源检查均通过。

`fb70c49` 记录的复测中，事件验证通过，覆盖本地事件批次、网页快照、手册、公告更新与重复冲突。使用已有 debug 示例插件和 release CLI。表格边界结果见[上轮记录](../table-query.md)。PostgreSQL 仅用[隔离实验库](../federated-cost-optimizer.md)，按[复测清单](../multimodal-planning-validation.md)回放。增量脚本需要测试账户、专用连接和合成基础表，`fb70c49` 记录的复测中，未执行。

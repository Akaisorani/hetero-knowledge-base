# 多模执行、反馈记忆与增量汇总验收

本轮在 Windows 上用同一台机器、同一批数据和前后两份 debug 二进制做对照。基线为[第二轮实现](multimodal-planning-validation.md)。PostgreSQL 17.12 运行于回环地址。测试结果适用于下述改编任务。未执行官方完整榜单，也没有跨公网测量。

## 1. 计划、批量参数与多跳图

对相同 SQL 最多比较两个候选。外部扫描使用表统计、带宽、往返、过滤和分组估计。本地 SQLite、事实扫描、原文验证和兼容算子附带本地估价。向量 Apply 区分文本编码与现成向量、常量与逐行输入，计入 Top K。图 Apply 计入方向、跳数、是否已绑定终点、预计返回量和往返。估计输出继续传给上层参数化算子。通过 `kb sql --mode costed` 或 `kb ask` 查看 `optimization` 下的 `local`、`apply`、`boundary_bytes` 和 `estimated_us`。字节和时间是估计值，不能当作链路计量。

批量候选从 1 到 128。带峰值度数统计的图可以放宽原先 32 个参数的上限。第一版将度数逐层相乘，在有环小图三跳拆成 623 次请求，退化到 1228 ms。现在对分层最短路使用可达点数上限，对已指定终点的点对查询保留批内去重。对 DISTINCT 改写前后的参数输入校验有序列名、限定名与字段类型，允许优化器改变函数依赖标注。缺失统计使用保守先验。知识图与记忆图还没有和样例社交图一样的度数分布采集。图像、音视频经现有向量、文本和证据算子计价，尚未为视觉推理和转写分别拟合成本。模型没有枚举任意查询树或学习所有引擎的真实耗时。

[LDBC SNB 实现库](https://github.com/ldbc/ldbc_snb_interactive_v1_impls)小型测试图含 184 个点、825 条关系。映射为连续编号，双向导入，按样例引擎最低要求补足至 256 个用户，行为字段为合成值。取前 224 个种子，按起点对比去重终点数与最短距离总和，三个深度均与独立 Python BFS 的 184 行完全一致。计划外预热一次，表中时间为五次执行中位数。

| 可达距离 | 原生调用 | 旧版 ms | 新版 ms |
|---|---:|---:|---:|
| 一跳 | 8 → 2 | 33.81 | 21.56 |
| 两跳 | 14 → 4 | 76.42 | 49.70 |
| 三跳 | 20 → 6 | 147.34 | 109.82 |

[DuckDB TPC-H](https://duckdb.org/docs/stable/core_extensions/tpch) 和 [TPC-DS](https://duckdb.org/docs/stable/core_extensions/tpcds) 只用于生成事实表分布。用 SF 0.2 的 lineitem 和 store_sales 映射三个整数列到 PostgreSQL，按供应商或商品编号连接本地 SQLite 合成用户。跨源查询求金额总和与数量最大值。连接前按键预聚合不同指标列，连接后保留最终分组。重复指标列与缺少键统计时走原路径。四组前后结果多重集散列一致，另验 costed 与旧版逐行一致。预热一次取三次执行中位数。输出行是所有关系算子合计，包括本地行。

| 事实表与本地键 | 关系输出行 | 旧版 ms | 新版 ms |
|---|---:|---:|---:|
| lineitem 全部 | 1,200,224 → 2,255 | 2019.95 | 131.38 |
| lineitem 取五分之一 | 239,974 → 451 | 402.12 | 112.93 |
| store_sales 全部 | 577,351 → 3,855 | 958.85 | 171.80 |
| store_sales 取五分之一 | 115,830 → 771 | 213.75 | 82.02 |

## 2. 先确定题意再比较执行代价

自然语言查询在生成前区分全量统计、语义候选内排名、图遍历以及原文核验。生成后检查物理算子、明确列出的字段数量、计数粒度、金额单位、最大值与二元标记。可疑草稿进入原有三次机会内的定向纠正。仍有歧义时查看 `strategy_warning`。这些规则是提示，不能证明答案语义正确。

[BIRD Mini-Dev](https://github.com/bird-bench/mini_dev) 选择 1361、1362、1378、1380、1409、945、977。将两库所需列导出为 PostgreSQL 整数投影。两版都提供金额单位、日期格式、0/1 标记、比赛边界和计数口径。仅用原库 SQLite 标准 SQL 的单值答案判分。每题可生成三次，模型为 DeepSeek Flash，每轮重新发起请求。两轮旧版 5/7、3/7，修订后 7/7、7/7。旧版每题端到端中位数分别 3.79、1.02 秒，新版 0.77、1.07 秒，包含服务波动，无法证明稳定的生成加速。中间版本曾 7/7 后又回落到 5/7，错误包括把标志当金额、擅加分类过滤和截断小数。此组参与迭代，样本小且已给出字段映射，不能外推到未知模式。

另取三条中文组合问题，参考 SQL 按列顺序及所有行判分。图题统计 50 个种子的三跳终点及距离，跨库题要求对筛选用户做两项聚合，向量题限语义前五再比较地区连续月份增长额，回读获胜片段及版本。前两轮分别 2/3、3/3。中间版本曾出现图种子 DISTINCT 规划失败和额外返回文件名。修复后两轮均 3/3，全部首次生成通过。跨库聚合约 2.66、2.67 秒降至 0.99、1.24 秒。向量题为 4.66、4.24 秒对 5.44、4.04 秒，单次冷启动仍可能更慢。时长含模型生成与执行，独立回读另计。最终又补充了本地阶段成本统计，随后运行的是执行回归，未把缓存的模型输出计作新一轮生成。

桌面常驻进程回放同一问题的六种草稿，首次 2438 ms，预热后中位数 178 ms，全部命中预期金额。这个数字不含在线模型耗时。还用模拟模型验证配置撤回以及工作区切换。Edge 组件测试覆盖中英文、排名与增长、放弃路由和过期引用。未进行人工桌面验收。

## 3. 关系型反馈记忆

在当前库的 SQLite 中以授权范围、问题散列、任务、片段和版本保存投票。先查精确问题，再查去掉礼貌前缀和部分同义写法的问法。保留数字、词序和否定词。单个任务多次重试只算一次。跨问法至少需要两个不同任务，反对票阻止转移，补入漏召片段还要重新检查授权和当前版本。窗口为 90 天，最多 10000 条。不保存原始问题、摘录和路径。这个机制依赖可信反馈和恰当的任务编号，不能将相关投票直接当作事实。

[HybridQA](https://github.com/wenhuchen/HybridQA) dev 前 32 题，逐题保存表格行与每行前四个链接的前 750 字符，共 479 份文档、1562 个片段。只看表头和行可找到 10 题的答案字符串，附链接后在完整文档中可找到 27 题，要求在题目对应表的已索引片段前 700 字符内出现时只剩 22 题。统计 Top-3 是否返回至少一个符合该规则的片段 ID。命中数字或人名不保证推导正确，指标不能代替答案准确率。

单独从向量前 60 取前三，与先按给定表 ID 限定再取前三，均为 17/32。后过滤无法恢复未进入候选的证据。混合模式用英文礼貌前缀改写提问，限定三条、零跳。对有标记但未命中的两题，按原问题给出模拟人工漏召反馈，每次用不同任务 ID，重新开启进程后提问。不同阶段使用同一份索引副本，旧版也读取两票。

| 状态 | 命中 | 中位耗时 ms |
|---|---:|---:|
| 无反馈 | 20/32 | 52.4 |
| 一次纠正 | 20/32 | 55.0 |
| 两次纠正，旧版 | 20/32 | 54.4 |
| 两次纠正，新版 | 22/32 | 54.6 |

新增命中为零基序号 0、21，无原命中丢失，首条结果没有变化。证明了已纠正过的同一需求可跨会话复用。实验使用答案标记模拟反馈，不能说明对新题自动泛化。授权隔离、版本不匹配、反对票、同一任务不重复计票另有单测。MCP 生命周期还验证了替换、回读、图遍历、过期和备份恢复。

## 4. 按分组增量刷新

[PostgreSQL 17 REFRESH MATERIALIZED VIEW](https://www.postgresql.org/docs/17/sql-refreshmaterializedview.html) 重新执行定义查询并替换内容，CONCURRENTLY 改善并发读取。需要通用增量维护时可评估 [pg_ivm](https://github.com/sraoss/pg_ivm) 的适用查询范围。SQLite 的[普通视图](https://www.sqlite.org/lang_createview.html)保存 SELECT 定义。本轮选择无需安装扩展的专用分组汇总表。

[生成器](../scripts/postgres-insight-ddl.py)只输出待审核 SQL。需管理员在独立测试库评估后部署。Hetero KB 的查询连接仍只读。例子为 `python scripts/postgres-insight-ddl.py public campaign_sales sales_rollup region_id month_id amount`。首次建索引、加锁并建立全量汇总。后续按语句取得变更前后受影响的维度和期间，只重新聚合相关分组。删除最后一行时旧组消失，空键排除，金额为空仍计入样本总数。支持 TRUNCATE。

清单在 PostgreSQL 连接的 tables 中增加以下声明，列顺序是使用契约，按名称读取，可以只授权汇总表。

```json
{
  "name": "sales_summary",
  "schema": "public",
  "table": "sales_rollup",
  "columns": ["region_id", "month_id", "amount", "kb_samples", "kb_valid", "kb_low", "kb_high"],
  "insight_rollup": true
}
```

在「数据源 → 添加数据库 → 自动数据洞察」选择该表，界面按清单固定维度、期间、指标。手动和定期刷新共用同一逻辑。客户端仍取全部分组，最多 4096 组，按内容更新变化的摘要。未启用该声明的源沿用全表聚合。源端撤权不能自动回收本地导出的知识，改变访问范围前需要停用相关来源并处理既有摘要。

[集成验收](../scripts/verify-incremental-insights.py)在独立 schema 复制百万条交易。372 组、31 份文档，七次查询中位数全量 114.89 ms，汇总读取 0.31 ms。单次插入、跨分组修改、置空键、删除分别 4.08、6.63、1.69、4.57 ms，含写入与同步维护。所有步骤与全量重算相同，恢复后发布摘要散列一致。同组并发写入和清空后再比对也通过。读取耗时不含初始化、写入、索引与模型。最终复跑全量 130.20 ms，汇总读取 0.43 ms，四次写入耗时 1.70 至 13.57 ms。两轮均为独立测试库，写入是单次观测，不能据此推断尾延迟。

限制为普通整数表、READ COMMITTED、无继承、无分区、无行级策略。写入角色需要读取完整基表和维护目标表的权限，目标表的读取权限单独分配。不可绕过触发器修改数据。组内重算有索引但热点超大组仍可能慢。汇总表写入串行化，高并发写库宜考虑异步变更队列。初建占用额外空间和锁。权限或表结构改变前先暂停并重新审核。

## 复测

使用独立空目录 LAB 与隔离的本机 PostgreSQL 测试用户 kbtest，按[测试库说明](federated-cost-optimizer.md)准备基础数据及合成摘要库 LAB/campaign-index。设置 KB_TEST_POSTGRES_DSN。准备 psycopg、DuckDB 的 tpch 与 tpcds 扩展、本地 multilingual-e5-small。输入放在 LAB，以下散列为本轮 SHA-256 前 16 位，便于核对版本。

- [knows.csv](https://raw.githubusercontent.com/ldbc/ldbc_snb_interactive_v1_impls/main/postgres/test-data/dynamic/person_knows_person_0_0.csv) 为 143c5c0c0ade2658。
- [hybrid.json](https://raw.githubusercontent.com/wenhuchen/HybridQA/master/released_data/dev.json) 为 424272b233735a70。取前 32 项的 table_id，从 [WikiTables-WithLinks](https://github.com/wenhuchen/WikiTables-WithLinks) 的 tables_tok、request_tok 分别取同名 JSON，按零基序号保存为 tables_tok0.json 与 request_tok0.json 等。
- [bird-old.json](https://huggingface.co/datasets/birdsql/bird_mini_dev/resolve/main/archive/bird_mini_dev_2025-07-04/data/mini_dev_sqlite-00000-of-00001.json) 为 88ceb0710163cae4。[Mini-Dev 数据包](https://bird-bench.oss-cn-beijing.aliyuncs.com/minidev.zip) 中 student_club.sqlite 为 eb89bcfe97eefa38，formula_1.sqlite 为 79770caf966707e3。

执行 `python scripts/bench-modal-public.py LAB ACTION --kb NEW --before OLD`，依次将 ACTION 换为 prepare、graph、tpc、hybrid、memory。prepare 仅在全新测试库执行一次，创建 modal14 schema。hybrid 可指定 --model。bird 与 mixed 另需显式 --key-file，调用在线模型产生费用。仅用公开题、合成库和测试清单。生成记录按可执行文件的文件名缓存在 LAB，独立复跑需使用新文件名。增量维护运行 `python scripts/verify-incremental-insights.py NEW`。不把数据、密钥或生成记录放进仓库。

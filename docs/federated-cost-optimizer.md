# 联邦查询代价优化与可核验数据洞察

## 目标和验收顺序

1. 建立可复现实验。用独立 PostgreSQL 服务保留百万条交易，SQLite 保存 8192 个用户，Ladybug 保存社交关系，E5 索引摘要。用旧版或关闭下推的同版作为对照。
2. 明确每个执行器保证的语义和可接受的参数，再看它自己的优化器倾向。检查能力缺失、未知字段、错误统计、列别名、NULL 和重复键。
3. 在一次 SQL 内比较同源合并、分开读取、本地连接和参数化回查，先压缩边界，再考虑优化本地计算。检查多表、跨图、稀疏和稠密选择。
4. 用自然语言生成 SQL，在真实引擎执行后对照有序结果。生成成功、语法通过、首行正确都不足以判定正确。
5. 在数据所在位置聚合，保留能重新执行的来源 SQL。检索提供线索，原表负责验证数值和排序。

[Databricks Lakehouse Federation](https://docs.databricks.com/aws/en/query-federation/performance-recommendations) 提供了部分谓词下推、连接下推和并行读取的产品参照。[Trino 的动态过滤](https://trino.io/docs/current/admin/dynamic-filtering.html)说明运行时收集连接键的应用场景。[PostgreSQL FDW](https://www.postgresql.org/docs/current/postgres-fdw.html)提供远端估价的实现参照。这里实测的是本项目自身的版本对照，未接入上述商业服务或独立 Trino 集群。

## 外部引擎契约

沿用 manifest v1 和进程协议 v1。旧清单仍可加载。示例见 [campaign.json](../fixtures/federation/campaign.json) 与 [插件协议](engine-plugin-sdk.md)。协议区分三类信息。

- 执行语义由连接声明。除原有投影、比较、计数、分组、同连接等值内连接之外，支持 `integer_extrema`、`count_distinct`、`checked_integer_sum`、`ordered_limit`、`parameterized_keys`。外部进程必须逐项声明。带检查的求和要求 PostgreSQL 方言，溢出报错。分组聚合还要求已有的计数与分组能力。Top-K 要求显式 NULL 顺序。仅对绑定整数和列做受支持的改写。
- 成本模型来自表的可选 `optimizer`。行数、各键不同值数、扫描和点查时间、往返延迟、吞吐、参数上限独立描述。缺失 `lookup_us` 表示不假定存在索引路径。统计是估计，永远不作为查询结果。未提供统计仍可做精确的单源下推。
- 数据流向由各键的 `allow_bind` 单独控制，默认关闭。开启会将其他输入中命中的非空键传给该目标列所在的执行器，包含从图遍历得到的 ID。只向有权接收这些值的引擎开放。公开的查询计划不打印绑定值。使用原始表和列的血缘判定，别名无法借用授权。远程受限 Agent 查询不开启这条物理改写。

```json
{
  "rows": 1000000, "scan_us": 55000, "rtt_us": 15000,
  "bandwidth_mib_s": 80, "max_bind_keys": 2048,
  "keys": {"owner_id": {"distinct": 8195, "lookup_us": 1285, "allow_bind": false}}
}
```

用已配置连接环境的 psql 采集建议值。这个脚本读取 pg_stats 和 EXPLAIN JSON，不执行被估价的 SELECT。提供实测或预算中的扫描时间与链路参数。它按点查和扫描代价的比例换算微秒，探测值固定为 1，存在数据倾斜时要另选代表性样本复核。输出只供审阅，粘贴到对应表的 optimizer 后单独决定权限。

```sh
python scripts/profile-postgres.py public.campaign_sales owner_id region_id --scan-us 55000 --rtt-us 15000 --bandwidth-mib-s 80
```

## 计划选择

对可完整编译的单源树，优先下推同连接 JOIN、过滤、聚合和有序截断。无法整体下推时只按最外层 AND 分离可执行部分，不拆开 OR。内置适配器支持整数 IN、BETWEEN、正字面量作除数的取余。PostgreSQL 还支持单分支 SUM(CASE WHEN 条件 THEN 整数列 END)，不把条件挪到 WHERE，以免移除整个分组。外部进程遇到未声明语义在本地保留残余过滤。

跨源连接在满足条件时对 3 至 6 个叶子的连通子集做动态规划，考虑原 SQL 顺序之外的左右子树组合。要求有统计的基表、可解析列、内连接和显式等值条件。基数近似用两侧行数乘积除以较大的键基数，过滤暂按 25% 估计。同引擎可合并时用子树输出替代两个子输入的边界费用。每个子集保留一种估计成本最低的组合，恢复原输出列序和限定名。无法可靠改写时交给原计划。没有枚举任意物理属性的所有组合，也没有训练选择率模型。

单分区 BIGINT 等值内连接可在两侧寻找允许绑定的原生片段。按单键时预期节省选择候选，再读取驱动端。只累积最多 65536 行、8 MiB 或配置键数（上限 8192），按输入批检查，可能多持有最后一批。超限时回放前缀并接上剩余流，不截断。完整键集为空时跳过远端。有键时比较下列费用。

- 扫描估价约等于一次往返、扫描时间与全量投影传输时间之和。
- 回查估价约等于一次往返、远端访问时间、估计命中数据和绑定参数传输时间、参数解析时间之和。命中比例取实际不同键数除以估计基数，上限为 1。索引访问成本按点查累加，限制在比例扫描与整表扫描成本之间。
- 只在有收益时发送一个绑定参数集合。原 HashJoin 保留重复行、剩余条件和投影。计划中可查 AdaptiveKeyJoinExec，执行报告的 multimodal.relational.decisions 给出 bind、cost_scan、budget_scan 或 empty。KB_SQL_ADAPTIVE=off 关闭连接枚举和动态回查。KB_SQL_PUSHDOWN=off 用于检查本地计算。

目前成本不含并发排队、跨地域带宽抖动和复合键相关性。执行器协议仍以 BIGINT 为主，外部插件有独立报文大小限制。不能把每次请求次数当作网络包数。图执行和嵌入阶段由已有批调度负责。

## 复现和使用

在隔离的空测试库依次执行 [postgres.sql](../fixtures/federation/postgres.sql) 和 [campaign.sql](../fixtures/federation/campaign.sql)，设置 KB_TEST_POSTGRES_DSN。两个 PostgreSQL 连接名仅用于模拟跨连接边界，指向同一服务。工作目录应是独立的空测试目录。Python 3.10 以上可运行。

```sh
python scripts/benchmark-federated-plans.py --kb target/release/kb.exe --work .local/plan-lab --repeats 5
```

传入 --baseline OLD_KB 可指定旧版二进制。可选 --llm-key-file PATH 会将合成问题及目录结构发给 DeepSeek 并产生 API 费用。脚本校验 SQL 行多重集摘要，NL2SQL 则按指定的列序及行序对照。SQL 工作负载见 [cases.json](../fixtures/federation/cases.json)，自然语言问题见 [questions.json](../fixtures/federation/questions.json)。

将 KB_ENGINE_MANIFEST 设为 fixtures/federation/campaign.json 后可生成摘要。输出目录必须尚不存在，父目录须存在。只在有权读取并保存聚合结果的本地知识库中使用，摘要导入后受目标库权限控制，源库撤权不会自动清理已导出的文件。

```sh
kb insights --table remote.sales --dimension region_id --period month_id --metric amount --label "全国营销销售额（单位 分）" --output .local/sales-summary
kb ingest --root .local/sales-summary --data-dir .local/sales-kb --model-dir .local/models/multilingual-e5-small
kb sql --data-dir .local/sales-kb --file fixtures/federation/verified-insight.sql --params '["哪个地区12月销售额异常上升？"]'
```

insights 按指定整数维度与期间聚合，支持改用渠道等维度。每次最多 4096 个分组，超限拒绝生成不完整报告。缺少远端聚合能力时拒绝下载明细。报告含计数、缺失、极值、总额、份额、相邻期差值、中位数及异常候选。期间必须是连续整数，跨年宜用连续月份编号。候选值不能证明原因。使用 --output 时只生成新的本地快照。桌面端和 --managed yes 模式使用受管快照，更新策略见[第二轮设计和验收](multimodal-planning-validation.md)。

[验证查询](../fixtures/federation/verified-insight.sql)在专用于本次摘要的库中召回前五个片段，验证文件版本，按文件名关联原表的地区聚合，计算第 12 期变动并排序。它回答的是候选范围内的问题。要求全局最大或完整排名时应先对原表排名，再找说明和引用。开放知识库中不能把文件名当作可信的业务主键。普通解释问题继续用混合检索，需要金额、分布、时间、连接或严格范围的任务更适合 SQL，桌面混合检索已为受管摘要启用部分精确排名与增长额路线。

## 回归入口与下一阶段

- [实测报告](federated-cost-results.md)列出了常规链路、限速测试、NL2SQL、引用复核和失败案例。
- 执行 `python scripts/verify-insight-retrieval.py --kb target/release/kb.exe --data-dir .local/sales-kb`。脚本按合成数据公式独立计算六个月的真实排名，统计混合检索命中率并逐条回读。可选 --llm-key-file PATH 用真实模型检查向量、引用与原表聚合题。
- 对使用 kbtest 用户且允许回环免密码的隔离测试服务，执行 `python scripts/benchmark-federated-link.py --kb target/release/kb.exe --baseline OLD_KB --work .local/plan-lab --port PG_PORT --rtt-ms 30 --mib-s 12 --repeats 3`。只用于前述合成数据。脚本不记录报文内容。
- [第二轮开发与验收](multimodal-planning-validation.md)覆盖多跳、同题异构 SQL、桌面洞察、记忆和流式事件。
- 后续优先考虑把原表授权、视图定义和知识库快照绑定，自动识别过期、撤权及数值变化。再引入多列相关性和热点、实测反馈、外部优化器按候选估价、参数化聚合以及更大连接图的搜索预算。网络测量要扩展到两台机器和不同硬件，使用相同数据与计算预算再比较其他产品。

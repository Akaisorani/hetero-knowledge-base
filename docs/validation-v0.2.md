# V0.2 统一查询与银行欺诈筛查验证

日期为 2026-11-28。数据由 `kb fraud-init` 在新目录生成。SQLite 存储失败交易次数、跨境消费标记及由此计算的行为分数，LadybugDB 存储有向社交关系。合成图包含多个路径通往同一邻居、跨候选共享邻居、环路、孤立候选和缺失行为特征的图节点。

2026-11-30 用户确认手动执行基准命令结果正常，统一查询中位耗时为 354 ms。该结果对应原关系与图联合查询。

## 查询语义

[`fraud.sql`](../fixtures/fraud/fraud.sql) 调用 `fraud_neighbors(70, 2, 256)`，含义为筛选行为分数至少为 70 的用户，每批处理至多 256 个候选，查找一至两跳的有向邻居。以候选和邻居的组合去重，排除根用户自身。另按邻居 ID 去重回查键，回查时保留缺失特征，并将同一个邻居重新关联到每位候选。孤立候选的邻居数为零。SQLite 批量主键查询只接收当前批的未缓存 ID，查询级先进先出缓存最多保留 4,096 个 ID 的行为分数或缺失状态。

外层 SQL 统计每位候选的邻居数、具有行为数据的邻居数以及高分邻居数。示例复核分为自身行为分的 60% 加上 40 倍的高分邻居比例，比例以有行为数据的邻居为分母，没有可用邻居时取零。复核分达到 65 时标记为需要复核。该阈值及权重是合成场景参数，输出表示是否进入人工复核。

## 计划与数据流

DataFusion 负责 SQL 解析和关系算子。专用表函数产生物理执行计划，实际数据库访问在流被拉取时发生。参见 [DataFusion 物理执行接口](https://docs.rs/datafusion/54.1.0/datafusion/physical_plan/trait.ExecutionPlan.html)。

```text
DataFusion 聚合、评分和排序
  BatchLookupExec                 SQLite 按去重键批量查回特征
    BatchApplyExec               每次交付一批根 ID
      内部 GraphExpandExec       LadybugDB 中逐跳扩展，合并同批前沿键
      输入 SqliteCandidateScanExec   SQLite 按主键分页并筛选行为分
```

图扩展与参数传递融合为同一个物理节点，`EXPLAIN` 显示底层引擎、关系、步数、根批大小和回查方式。普通 `EXPLAIN` 的运行计数均为零。`EXPLAIN ANALYZE` 执行查询，在 JSON 的 `fraud` 字段提供真实批数、请求数、返回行数、回查键数和最大批大小。

每条流同时执行一批，按下游需求拉取下一批，避免交接完整的候选和邻居列表。DataFusion 最终聚合、排序和 CLI 输出仍有自身内存开销。按批统计的峰值关联数反映专用算子间的中间数据规模。

知识库的 `VectorSearchExec` 调用 LanceDB 原生 Top-K。其下游 `KnowledgeEvidenceExec` 复用已有批量图扩展、SQLite 证据补全、源文件校验和 DataFusion 排序。现有 `search` CLI 与 SQL 表函数共享这一证据逻辑。SQL 入口为只读，接受表函数的常量配置与外层 SQL 组合。V0.2 的批量绑定针对已注册表函数，任意 CTE 或相关 `LATERAL` 子计划的参数绑定、分布式执行和代价优化留给后续。

SQLite 执行适配器构造的参数化 SQL，LadybugDB 执行适配器构造的单跳 Cypher，LanceDB 执行适配器通过 Rust 查询 API 发起的向量 Top-K。DataFusion 执行跨引擎的关系算子，专用物理算子控制分批和回查。外层 SQL 的任意谓词尚无通用下推。当前 SQL 入口也未实现 `GRAPH_TABLE` 或用户自定义图模式。锁定的 LadybugDB 版本已验证原生 `SHORTEST` 可在合成社交图上返回最短路径长度，可作为后续图查询扩展的执行能力。

## 复验

```powershell
.\target\debug\kb.exe sql --fraud-dir .local/fraud-v02 --file fixtures/fraud/fraud.sql
.\target\debug\kb.exe sql --fraud-dir .local/fraud-v02 --query ("EXPLAIN ANALYZE " + (Get-Content fixtures/fraud/fraud.sql -Raw))
.\target\debug\kb.exe fraud-bench --fraud-dir .local/fraud-v02 --repeats 5 --batch-size 256
```

若工作区里尚无合成数据，先运行 `kb fraud-init --fraud-dir PATH --users 8192`，其中 PATH 必须是新目录。

基准每种方式预热一次，正式测量 5 次并轮换顺序，比较完整的评分结果。三段式基础版本用三条原生请求，按候选、整批图关系、回查特征的顺序执行，前两步用内存 JSON 交接。全局去重版本保留类型化的候选和关联集合，回查前将邻居 ID 全局去重，省去前两步的 JSON 转换。两种基线使用同一 SQL 评分和最终 JSON 输出。

`kb sql` 默认超时 30 秒，支持 `--timeout-ms` 和 Ctrl-C。SQLite 在进度回调检查取消，LadybugDB 每次原生查询获得剩余时间预算，算子在批间和扩展过程中检查取消。ONNX 推理中的原生调用可以继续到本次调用返回，CLI 在错误返回后只给读操作线程短暂的退出宽限。

## 本机结果

Windows 开发构建，三种方式使用相同的 256 MiB LadybugDB 缓冲池上限。两种规模的完整评分、邻居计数、复核标记及顺序在三种方式中全部一致。

| 合成图用户数 | 候选用户数 | 统一查询中位数 | 三段式中位数 | 三段式全局去重中位数 |
|---:|---:|---:|---:|---:|
| 8,192 | 2,568 | 392 ms | 853 ms | 626 ms |
| 32,768 | 10,359 | 1,805 ms | 3,329 ms | 2,376 ms |

| 合成图用户数 | 统一查询最大单批关联数 | 三段式完整关联数 | 统一查询回查键总数 | 三段式回查键总数 | 三段式全局去重回查键总数 |
|---:|---:|---:|---:|---:|---:|
| 8,192 | 12,239 | 106,816 | 1,856 | 106,816 | 1,856 |
| 32,768 | 12,293 | 427,264 | 7,424 | 427,264 | 7,424 |

统一查询分别处理 11 和 41 个候选批，执行 22 和 82 次逐跳图查询。基础三段式还产生约 1.26 MB 和 5.75 MB 的完整 JSON 交接数据。统一方式和类型化的全局去重方式都没有完整 JSON 交接，后者仍持有完整关联集合。统一方式复用了批内、跨批的邻居分数，回查键总数与全局去重基线相同，最大单批回查键为 232。

128 用户一批时，32,768 用户测试的峰值关联进一步降至 6,676 条。统一查询耗时 2,377 ms，全局去重基线耗时 2,325 ms。综合两个规模的实测，样例和基准选择 256 作为默认批大小。时延随图结构、批大小和引擎内存配置变化。

19 项默认测试、1 项单独运行的真实模型测试和 Clippy 均通过。测试覆盖孤立根、循环中排除自身、跨根保留共享邻居、缺少邻居特征、空输入、`LIMIT` 提前停止、三段式结果等价和既有知识库证据兼容。实际演练验证 DDL 拒绝、1 ms 超时、超时后重新查询及正在执行的查询收到 Ctrl-C 后退出。真实 PDF 工作区的 SQL 与原 `search` 返回相同的 12 条证据，核对了对象 ID、关系、分数、路径和页码。

可在 `.local/reports` 查看 `v02-fraud-8192-b256.json`、`v02-fraud-32768-b256.json`、`v02-explain-analyze.json` 和 `v02-tests.log`。

## 向量、关系和图联合查询

在 8,192 个合成用户的银行场景中，用本机 Release 版重新验证了 7 份英文客服记录。中文查询描述酒店退房后押金重复入账，LanceDB 以本地 multilingual-e5-small 的真实 384 维向量返回 Top-3。SQL 用样例中的文件名与用户 ID 映射关联业务身份。SQLite 行为表的分数门槛为 70，LadybugDB 扩展一至两跳，SQLite 回查去重后的邻居行为分数，DataFusion 按用户 ID 合并两路结果。样例将语义分用于选择和排列客服记录，复核分继续使用原有的自身与邻居行为公式。

| 合成用户 | 语义分 | 自身行为分 | 两跳高分邻居／行为已知邻居 | 复核分 | 结果 |
|---:|---:|---:|---:|---:|---|
| 1284 | 0.786 | 80 | 36／52 | 75.69 | 进入复核 |
| 1281 | 0.763 | 80 | 0／0 | 48.00 | 低于复核线 |
| 121 | 0.757 | 0 | — | — | 未通过行为门槛 |

用户 1284 的两跳邻居总数为 53，其中 1 人缺少行为特征。只查一跳时有 3 名邻居，高分邻居为 0，复核分为 48.00。用户 1287 与 1284 的自身分和高分邻居比例相同，客服记录是账单申请，因此没有进入此次语义 Top-3。用户 121 的行为分 0 来自单独的对照查询，联合查询中门槛未通过的业务字段保留为 `NULL`。

`EXPLAIN` 显示 `VectorSearchExec`、`SqliteCandidateScanExec`、`BatchApplyExec` 内的 `GraphExpandExec`、`BatchLookupExec` 和按用户 ID 匹配的 `HashJoinExec`。执行时观察到 11 个候选批、22 次逐跳图查询和 1,856 个 SQLite 邻居回查键。图分支按行为门槛独立处理 2,568 个候选，向量分支与图分支在 DataFusion 中汇合。该计划验证三类数据联查，向量命中 ID 下推为图起点属于后续优化。

更新样本后，同一 SQL 在新 CLI 进程的单次实测为 1.97 秒，包含本地模型加载和文本推理。此前用户报告的 354 ms 来自只使用关系和图的基准。

```powershell
./scripts/verify-fraud-hybrid.ps1
```

脚本准备或更新独立的合成客服记录索引，断言三引擎计划、联合结果、低行为分对照、语义不相关对照和一跳对照。查询源文件为 [fraud-hybrid.sql](../fixtures/fraud/fraud-hybrid.sql)，JSON 报告为 `.local/reports/v02-hybrid-result.json`、`v02-hybrid-plan.json`、`v02-hybrid-control.json` 和 `v02-hybrid-one-hop.json`。

# 事实表按来源下推与有效引文计数

2026-12-02 在 Windows 11 开发机用合成材料运行 `python scripts/evaluate-fact-pushdown.py --report .local/reports/fact-pushdown.json`。两个授权目录分别放入 8 份和 80 份不同文件。HTTP 模拟服务仅监听本机，使用临时模拟凭据，通过正式 `index-agent`、引句校验和 SQLite 发布路径生成 176 条实体记录、704 条关系记录。发布后修改第一个目录的一份原文，保留已发布代际。两条查询都绑定第一个目录的 source_id，每种策略交替运行五次，分别启动新的 CLI 进程。[脚本](../scripts/evaluate-fact-pushdown.py) · [逐次测量与实际物理计划](measurements/fact-pushdown.json)

| 查询 | 下推 | 可验证结果 | SQL 中位 | CLI 中位 | 进程读取次数 / 字节 | 峰值工作集中位 |
|---|---|---|---:|---:|---:|---:|
| 关系引文与来源 | 关 | 56 行 | 74.06 ms | 95.30 ms | 925 / 1,618,039 | 43.46 MiB |
| 关系引文与来源 | 开 | 56 行 | 41.47 ms | 63.61 ms | 270 / 850,689 | 41.77 MiB |
| 有效引文 COUNT | 关 | 56 | 72.65 ms | 95.48 ms | 925 / 1,618,039 | 45.11 MiB |
| 有效引文 COUNT | 开 | 56 | 39.27 ms | 60.13 ms | 270 / 850,689 | 42.69 MiB |

详情用 `SELECT evidence_id, predicate, quote, path, file_version FROM knowledge.relations WHERE source_id = $1 ORDER BY evidence_id, predicate`；计数用 `SELECT COUNT(*) AS current_quotes FROM knowledge.relations WHERE source_id = $1`。两种模式逐行相等，每条引文均在选中目录中七份未变原件里重放。该 COUNT 统计的是 7 个证据对象各支持 8 项关系的记录；按文件数统计会得到 7。另一个来源的 640 项关系和发生变化的 8 项关系均未返回。

`KB_SQL_PUSHDOWN=off` 的计划先读取已发布且能回源的事实，再做来源过滤和聚合。开启时，关系详情算子接收来源键并选取关系数组；计数算子对通过原件校验的文件读取相应 JSON 数组长度，再交给 DataFusion 汇总。测量中的读取次数和字节数来自 Windows 进程 I/O 计数器，包含进程内的各类读取；峰值来自进程工作集。两者均为完整进程观测值，不能分摊到单个 SQLite 页或断言等量的物理磁盘读取。此试验只测单机这两种计划。

# V0.4 关系下推与 PostgreSQL 联邦查询

本阶段交付 V0.3.x 的 SQLite 下推和 V0.4 的关系适配器首版。统一 SQL、查询 Agent 和桌面物理计划共用这套规则。[异构优化设计](heterogeneous-query-optimization.md)

## SQLite 复验

```powershell
.\target\debug\kb.exe sql --fraud-dir .local/fraud-v02 --mode plan --query 'SELECT COUNT(*) AS user_count FROM fraud.user_behavior'
.\target\debug\kb.exe sql --fraud-dir .local/fraud-v02 --query 'SELECT COUNT(*) AS user_count FROM fraud.user_behavior'
```

计划应包含 `SqliteQueryExec`，模板显示 `COUNT(*)`。CLI 的 `multimodal.relational` 报告原生关系请求数、边界输出行数、Arrow 批次的内存字节数和边界耗时。将 `KB_SQL_PUSHDOWN` 设为 `off` 可以复验原分页扫描和 DataFusion 聚合路径。无等价翻译的谓词、聚合或连接继续在 DataFusion 执行。`EXPLAIN ANALYZE` 的原生关系节点提供实际请求数和输出行数。

## 注册 PostgreSQL

`KB_ENGINE_MANIFEST` 指向 JSON 清单，桌面可在「索引管理」选择同一个文件。数据库连接字符串保存在清单 `dsn_env` 指定的环境变量中，桌面应用从启动环境继承该变量。连接字符串不出现在 Catalog 或执行计划中。应用启动和普通计划生成只读取清单，实际执行时才连接 PostgreSQL。应用以只读会话执行查询，非回环连接使用由系统信任验证的 TLS。

```powershell
$env:KB_ENGINE_MANIFEST = (Resolve-Path fixtures/federation/postgres.json).Path
# 将 KB_TEST_POSTGRES_DSN 设为测试库的连接字符串
.\target\debug\kb.exe catalog
.\target\debug\kb.exe sql --mode plan --query 'SELECT COUNT(*) AS n FROM remote.accounts'
.\target\debug\kb.exe sql --query 'SELECT COUNT(*) AS n FROM remote.accounts'
```

[示例清单](../fixtures/federation/postgres.json) 的 `remote` 是 SQL schema，每个登记表将可访问的列映射到原生 schema/table。首版 PostgreSQL 列契约为 `BIGINT`，列按可空处理；使用已声明的列名和只读数据库账号。将连接项设置为 `enabled: false` 可停用它。生效范围为下一次请求。

在一次性合成数据库用 [合成数据脚本](../fixtures/federation/postgres.sql) 创建测试表，给查询账号授予两张表的 `SELECT` 权限。使用锁定的 Rust 环境运行以下命令即可对照新旧路径。

```powershell
cargo test --workspace --offline --locked --test federation -- --include-ignored
```

Registry 按连接名创建驱动，通过同一个 Arrow 执行接口接入优化器。同连接整数等值内连接可与过滤、计数和分组一起下推。不同连接或不同数据库的计划只在各自支持的范围内下推，最终连接留在 DataFusion。新增内置驱动需要实现适配器接口和登记驱动名。V0.4.1 新增进程插件，外部适配器可以独立构建和注册。[插件 SDK v1](engine-plugin-sdk.md)

## 本机对照

Windows 开发构建，PostgreSQL 17.12 运行在临时回环实例，对同一份合成数据交替执行开启和关闭下推的查询。每条路径预热一次、正式执行 5 次。表中耗时是 CLI 内部记录的中位数，TCP 字节包含连接启动和请求的双向协议流量。SQLite 的字节数为引擎边界 Arrow 批次的内存统计。

| 查询 | 关闭 → 开启，原生请求 | 关闭 → 开启，边界行数 | 关闭 → 开启，字节 | 关闭 → 开启，中位耗时 |
|---|---:|---:|---:|---:|
| SQLite 用户 `COUNT(*)` | 33 → 1 | 8,160 → 1 | 274,432 → 104 Arrow 字节 | 37.58 → 10.99 ms |
| PostgreSQL `COUNT(*)` | 1 → 1 | 8,192 → 1 | 123,610 → 806 TCP 字节 | 39.55 → 32.53 ms |
| PostgreSQL 同源 JOIN、过滤和分组 | 2 → 1 | 16,384 → 2 | 496,330 → 1,256 TCP 字节 | 65.92 → 39.72 ms |

三组结果均完全相同。SQLite 计数返回 8,160，PostgreSQL 计数返回 8,192，同源分组返回两行计数 3,274 和 3,275。另对照了 `COUNT(列)` 跳过 NULL、空结果、SQL 参数绑定、不可翻译的谓词、关闭清单连接和 SQLite/PostgreSQL 混合连接。普通 EXPLAIN 在缺少 PostgreSQL 连接变量时也能生成计划。桌面已验证清单保存、两个引擎的原生算子及详情、查询结果和关系源请求统计。本机回环时延仅供此场景对照。

## V0.4.1 独立插件验证

SQLite 参考插件从临时目录单独启动，经清单登记两张合成表。`COUNT(points)` 加绑定参数时，启用及关闭下推均返回 2，跨进程行数从 5 减少到 1。同插件的等值连接、过滤和分组计数合并为一次原生请求。内置 SQLite 与外部插件的计数先由各自的源完成，再交给 DataFusion 联邦连接。

普通 EXPLAIN 在插件文件尚未放置时也能展示 `ExternalQueryExec`。取消清单的 `count` 能力后，物理计划保留 `AggregateExec`，整数过滤继续下推。执行会拒绝摘要不匹配的文件、版本不兼容、列宽错误和违反空值约束的响应。[复现命令和清单](engine-plugin-sdk.md)

V0.5.0 桌面回归在另一份 8,192 行的 SQLite 合成表上验证清单保存、查询和点击 `ExternalQueryExec` 查看原生 SQL。执行带 `id >= 2` 的 `COUNT(points)` 时，两条路径均得到 6,553，边界行数从 8,192 降至 1，对应的 Arrow 批次内存统计从 139,264 字节降至 104 字节。此处统计的是宿主构造的 Arrow 批次。启动一个长查询后从桌面取消，确认其插件进程已退出。

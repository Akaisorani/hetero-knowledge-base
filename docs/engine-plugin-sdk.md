# 外部关系引擎插件 SDK v1

V0.4.1 可以加载独立进程形式的只读关系适配器。发布方提供适用于目标系统的可执行文件与引擎清单，用户在桌面「索引管理」中选择清单，或给 CLI 设置 `KB_ENGINE_MANIFEST`。插件无需链接应用或 DataFusion。可使用 [Rust SDK 源码](../crates/engine-sdk) 或以其他语言实现下述 JSON 协议。[SQLite 参考实现](../examples/sqlite-plugin)

## 注册 SQLite 参考插件

从项目根目录构建插件。`-p` 只构建插件及其依赖。

```powershell
. ./scripts/enter-dev.ps1
cargo build --locked -p kb-sqlite-plugin
Get-FileHash -Algorithm SHA256 -LiteralPath .\target\debug\kb-sqlite-plugin.exe
```

将该可执行文件和要查询的 SQLite 文件放到清单所在目录。下例假设 `data.db` 中有 `items(id, points)`，两列均为可空的 64 位有符号整数。把 `sha256` 替换为上一步的十六进制摘要，或对实际分发的可执行文件重新计算。

```json
{
  "version": 1,
  "connections": [
    {
      "name": "sample",
      "driver": "process",
      "plugin": {
        "protocol": 1,
        "executable": "kb-sqlite-plugin.exe",
        "sha256": "填入可执行文件的 SHA-256，使用 64 个十六进制字符",
        "dialect": "sqlite",
        "args": ["data.db"],
        "capabilities": ["projection", "integer_filter", "count", "integer_group_by", "same_connection_inner_equi_join"]
      },
      "tables": [
        { "name": "items", "schema": "main", "table": "items", "columns": ["id", "points"] }
      ]
    }
  ]
}
```

`name` 同时是统一 SQL 中的 schema 名。同一清单可注册多个连接，可以混合使用内置 PostgreSQL 和进程插件。`enabled: false` 停用相应连接。Windows 插件必须为 `.exe`。相对可执行文件路径以清单目录为准，插件的工作目录也是清单目录。`args` 按列表传递，SQLite 示例将其中唯一的参数解释为数据库文件路径。

```powershell
$env:KB_ENGINE_MANIFEST = (Resolve-Path './my-plugin/manifest.json').Path
.\target\debug\kb.exe catalog
.\target\debug\kb.exe sql --mode plan --query 'SELECT COUNT(points) AS n FROM sample.items WHERE id >= $1' --params '[2]'
.\target\debug\kb.exe sql --query 'SELECT COUNT(points) AS n FROM sample.items WHERE id >= $1' --params '[2]'
```

Catalog 显示登记表、字段与声明能力。普通 EXPLAIN 只读清单，查询执行时才校验摘要和启动插件。桌面的 `ExternalQueryExec` 节点可展开查看原生 SQL 模板与参数个数。

## 请求与响应

每个原生查询片段启动一次进程。应用向 stdin 写入一个 UTF-8 JSON 对象并关闭 stdin，插件执行一次只读查询并向 stdout 写入一个 UTF-8 JSON 对象，随后以状态码 0 退出。stdout 只承载协议数据。应用在收到完整并有效的响应后向 DataFusion 提供 Arrow 批次。

```json
{
  "version": 1,
  "sql": "SELECT COUNT(*) AS c0 FROM (SELECT id AS c0 FROM main.items) AS q WHERE q.c0 >= ?1",
  "parameters": [2],
  "columns": [{ "name": "n", "nullable": false }],
  "max_rows": 100000
}
```

```json
{ "version": 1, "rows": [[4]] }
```

- `dialect` 可以是 `sqlite` 或 `postgresql`，分别使用 `?1` 和 `$1` 形式的绑定参数。按位置绑定 `parameters`，保留 JSON `null` 和有符号整数的完整 64 位精度。
- `columns` 按响应值的排列顺序描述输出 Schema。其名称供插件参考，原生 SQL 中的别名可不同。零列扫描时原生 SQL 会读取一个占位值，每条输出行仍表示为 `[]`。零行结果表示为 `"rows": []`。
- 任何类型、列数、NULL 约束、协议版本或退出状态不符都会使查询失败。每个请求最多 256 KiB，单次响应最多 32 MiB 和 100,000 行。插件不得静默截断。SDK v1 在单次响应中缓冲结果，适合边界数据量有限的关系查询。
- 应用使用查询剩余时间限制子进程。Windows 使用 Job Object 将插件寿命绑定到查询进程，桌面取消查询时会结束插件。引擎错误以进程失败或协议错误返回，stderr 和无效响应正文不会加入查询结果。

## 下推能力

所有适配器需要处理对登记表的基础 `SELECT`，包括列裁剪、用于零列扫描的占位值和 `LIMIT`。`capabilities` 默认为空，用于在基础扫描之外声明可精确执行的操作。

| 声明 | 可以下推的操作 |
|---|---|
| `projection` | 直接列投影 |
| `integer_filter` | 支持的整型比较、布尔组合及 NULL 判断 |
| `count` | `COUNT(*)`、`COUNT(列)` |
| `integer_group_by` | 与 `count` 一同声明时可下推整数键分组和去重 |
| `count_distinct` | 单个整数列的非空去重计数 |
| `integer_extrema` | 忽略 NULL 的 MIN、MAX |
| `checked_integer_sum` | PostgreSQL 方言的 SUM，结果转 BIGINT，溢出报错 |
| `ordered_limit` | 指定升降序和 NULLS FIRST/LAST 的列排序与 LIMIT |
| `parameterized_keys` | 支持绑定 BIGINT 的 IN 列表，另需 integer_filter 及目标列允许接收键 |
| `same_connection_inner_equi_join` | 同一连接内的整数列等值内连接 |

只有表达式能被当前编译器精确翻译且源声明支持时才下推。其余运算由 DataFusion 完成。跨连接 JOIN 同样由 DataFusion 组合。`KB_SQL_PUSHDOWN=off` 可生成关闭关系优化的对照计划。插件运行失败会直接返回错误。

表的可选 optimizer 字段用于描述远端的估价和参数上限。声明能力不会自动开放跨库发键。[代价模型、授权与实测](federated-cost-optimizer.md)中有完整配置。若实现不支持某种 SQL 片段，不应声明该能力。

仅登记信任的插件、清单及其运行依赖。摘要用于校验可执行文件内容。插件使用应用所在用户的系统权限，进程边界不提供权限隔离。插件环境默认清空，Windows 保留 `SystemRoot`。参考插件以只读模式打开 SQLite 并校验语句的只读属性。其他实现也必须使用只读数据库权限。

## 运行宿主集成测试

```powershell
./scripts/build.ps1 -Offline
$env:KB_TEST_CLI = (Resolve-Path .\target\debug\kb.exe).Path
cargo test --workspace --offline --locked --test host -- --include-ignored
```

## PostgreSQL 增量汇总

桌面自动洞察可以通过表级字段 `insight_rollup: true` 使用预聚合的 PostgreSQL 整数表。列顺序固定为维度、期间、求和指标、kb_samples、kb_valid、kb_low、kb_high。见[完整清单、授权与增量维护边界](modal-public-validation.md)。此字段不授予建表权限。

# 表格查询与数字召回

[会话协作入口](workstreams.md) · 基线 f269e9f 加当前工作目录未提交差异。工作目录 D:\code\hetero-knowledge-base。其他模块也有未提交改动，新 worktree 仅检出基线会缺少这些实现。

## 接手分工

[02](tasks/ingestion.md) 负责解析、行定位和发布，[03](tasks/retrieval.md) 负责数字排序与回答引用，[04](tasks/query.md) 负责全表统计与筛选，[06](tasks/desktop.md) 负责统计界面，[07](tasks/qa.md) 独立维护数据和预期。下一步由 07 固定否定条件与重复业务行样本，04 对照 SQL 验证。

## 目标与使用

小表按工作表保留相关行，回答可逐行引用。数字不同的原文必须有机会出现在同一批检索结果中。对大表按已验证的源文件计算全量统计，杜绝从检索前几行推断总量。

桌面端添加本地 XLSX、CSV 或 TSV 数据源，完成正文扫描后在知识检索输入「春季流水.csv 按区域统计入账金额合计」或「秋季流水.xlsx 最高金额对应哪笔交易」。在原表统计中核对各组实际条件、计算依据和工作表索引。选择「查看检索结果」回到原有检索页。旧库应重新索引相关文件，只有位置或元数据的记录不能用于计算。旧分片如未发现文件变化，可把原目录在新库中做一次正文扫描验证，无需删除旧库。

命令行使用 `kb table DATA_DIR QUESTION [SOURCE_ID]`。未选中表时返回 JSON null。匹配歧义时返回 notice。核验失败返回错误。已匹配时返回 file、version 和 views，各视图含 name、lines、sql。单表视图有 rows、columns、params、scales、proof。SQL 的 c0 是第 1 列原文，n0 是同列按 scales 放大后的整数。带问号的语句按顺序绑定 params。核对索引内容展示该工作表的首个索引块或摘要，完整统计来自原表。

## 模块与边界

- `crates/core/src/office.rs`、`ingestion.rs`、`tables.rs` 按可见工作表取保存值。首个非空行作列名，隐藏工作表、隐藏行、空行不计。公式不执行，缓存结果作标记文本，混有非数值的列不作金额求和。日期由 Excel 日期格式和纪元解析。
- 小表每块最多 16 行，约 1550 UTF-8 字节，单独一行过长时保留整行。XLSX 每个值保留工作表、单元格和列名。超过 256 个数据行或原始值合计超过 128 KiB 时发布可检索的 SQL 汇总。此时没有逐行向量，任意备注全文检索和任意明细筛选仍有限制。
- `crates/core/src/store.rs` 随索引代际发布文件及各表的引用。`tables/route.rs` 检查来源、启用状态、发布分片和文件哈希。只在本地查询，文件有变化则提示重扫。文件名优先，其次是无歧义的大表列名。不猜测多文件合并口径。
- `tables/sql.rs` 重新读取原文件建立内存 SQLite 表。使用内部生成的 SQL 和绑定值，保留前导零。支持计数、去重计数、合计、均值、极值及对应行、分类等值筛选和分组，最多 8 位小数，求和使用定点整数。空值与零分别统计。两张表各有一个数值列、唯一同名键且金额完整时可按键核对，列出缺失、右值为零和右值较大的记录。差额按工作表顺序解释。
- 这是有边界的统计路由。只应用结果中列明的条件，不保证解析任意否定、范围、表达式或嵌套逻辑。分类组数、指标和明细有展示上限。文件默认上限 32 MiB，另有限制解压大小、单元格和列数。大型数据库或任意 SQL 需求仍走专用数据库连接。当前没有持久化原始行副本，每次统计都包含重读和建表开销。
- `crates/core/src/shard_rank.rs` 保留数字原样，按完整数字匹配加分，重复原文进入候补。保留源 ID 以供回读验证。`crates/cli/src/answer.rs` 和 `answer/composition.rs` 允许同一证据对象的多行引用。`crates/cli/src/desktop_read.rs` 把统计报告附在桌面查询结果中，`apps/desktop/ui/insights.js` 负责展示。

## 验收

先由独立验收者固定题目、数据和真值。生成脚本依赖 openpyxl。已生成样本时用 --check 校验即可，产品只索引 inputs 子目录。命令在仓库根目录执行。

```powershell
. ./scripts/enter-dev.ps1
cargo build --release --offline -p kb-cli -j 2
python apps/desktop/tests/table_oracle.py
python apps/desktop/tests/table_oracle.py --check
$model = (Resolve-Path .local/models/multilingual-e5-small).Path
python apps/desktop/tests/check_table_engine.py target/release/kb.exe $model
python apps/desktop/tests/check_table_engine.py target/release/kb.exe $model --shards
python apps/desktop/tests/table_recall.py target/release/kb.exe $model
python apps/desktop/tests/partition_answer.py target/release/kb.exe
python apps/desktop/tests/table_limits.py target/release/kb.exe
```

桌面验证使用已包含同版 CLI 和依赖的桌面目录。配置 KB_DESKTOP_EXE 指向可执行文件，确保 Node 可加载 Playwright，运行 `node apps/desktop/tests/first-library.cjs --format-only --table-trial`。此用例在临时库内导入独立样本，不调用外部模型。

默认用本地模拟回答验证漏项和错引，模型目录负责实际 E5 向量。可选设置环境变量 KB_TABLE_TEST_KEY_FILE 指向本地测试密钥文件后，再运行 check_table_engine.py 和 table_recall.py，使用已配置的 DeepSeek 端点验证合成数字快报及小表。只用合成样本，密钥和服务配置不要提交。

## 本轮交接

- 变更在当前工作目录，本地构建为 target/desktop-1.3.1/release/kb-desktop.exe，桌面显示版本取自仓库内的 1.3.0。用同目录的 runtime/kb.exe，不能只复制桌面程序。
- 验收集由独立子任务生成。18 题含跨工作表核对 1 题、数字记录 7 题、两份各 12,003 行的流水各 5 题。另有 30,001 行 CSV 和三行工作簿。小表的两行引用必须分别指向 A2/B2 和 A3/B3。
- 缺陷记录包括旧版工作表 XML 上限导致整表解析失败、数字变化记录被排序挤掉、回答开头的总数与后文不符。测试适配器按原始字节检查换行，区分状态去重计数和各状态明细。独立真值保持原样。
- `crates/cli/src/answer/records.rs` 针对 2 至 8 个同主题同格式的短数字记录，逐条核对原文数字、来源和覆盖。模型未遵守一条记录一个完整引用时，回到原文逐条展示。只用于明确的枚举请求，不能推断其他检索任务也召回了全部事实。
- 本地日志和截图位于 .local/table-oracle。后续优先扩充范围、否定条件和高基数明细检索的独立样本，验证未覆盖的筛选不会被当作已执行的条件。按需评估重复查询的只读缓存，并在文件版本和权限变化时失效。

### Windows 本地验收结果

最后一次构建的 CLI 和桌面 runtime/kb.exe 的 SHA-256 都以 99C6EA6AFFA0B0DB 开头。

| 验收 | 结果 | .local/table-oracle 下的证据 |
| --- | --- | --- |
| 独立真值，E5 普通索引 | 18/18，含注入错误回答 | final-flat.log |
| 同一套题，E5 四分片 | 18/18，真实 DeepSeek 数字枚举触发逐条原文回退，核验六组数字及其引用 | real5.log |
| 三行 XLSX，DeepSeek | dataset1 对应 199，dataset2 对应 658，同一块内逐行引用 | small5.log |
| 30,001 行 CSV | 合计 2799.99，禁用、恢复、缩为两行重扫通过 | limits.log |
| 跨分片综合回答 | 混合代际、范围隔离、错误引用、来源变更等通过 | partition.log |
| 桌面端临时库，用测试向量 | 统计界面、工作表分别回读、返回检索页通过 | gui.log、desktop.png |

最后一次两种索引中，12,003 行的 10 道统计题每种运行一次，CSV 用时 79–145 ms，XLSX 用时 132–210 ms。包含启动 CLI、核验、重读和 SQL，不含建索引、向量检索和模型时间。针对原表统计检查的是计算结果，18 题并非全部由模型作答。没有对任意业务工作簿、所有自然语言问法或全仓库回归作覆盖保证。

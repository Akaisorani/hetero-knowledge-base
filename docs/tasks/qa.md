# 07　独立验收与质量回归

[协作索引](../workstreams.md) · [企业流程验收](../enterprise-validation.md)固定了 30 份输入、12 道检索与 4 道统计。第二批 26 份退款与外勤输入另含 6 道检索和 2 道缺记录题。**下一步留出新流程，把检索、模型回答、缺证据时的拒答和动作审批分开计分**。验收会话维护输入和预期，产品缺陷回到对应实现会话修复。

## 当前实现与设计

- [数据库案例](../db-kernel-eval.md) 前两批已公开。[第三批](../kernel-impact.md)冻结 3 个 openGauss 原函数补丁与 3 个 PostgreSQL 整库补丁。原函数 39 项、实机 33 项，精度扩展另计，六题只供回归。另查授权与重扫、普通与分片回读。交接测试见[05](memory.md)。[全树复测](../kernel-full.md)两组均命中 19/24 处附近。[独立 Agent](../kernel-agent-trials.md)保留题中两组各修复 17/17，缺证据均弃答 2/2，计时为原批次。[社区故障](../kernel-community.md)另有 6 道开发题、20 道留出题。优化后 8 道新题两次合计主动查源码从 64 降至 53 次，完整诊断从 16 降至 15 次。下一批隔离公开答卷，用未见部署差异、变更历史和故障时间线，复核重试上限和验证语句的预期。
- [独立样本生成器](../../apps/desktop/tests/table_oracle.py) 生成双工作表、七份快报、两份各 12,003 行的流水。18 题由 1 道对账、7 道快报、10 道统计组成。`oracle.json` 与 `inputs` 分开。首次生成后以 `--check` 校验，不在对照中途重生成。
- [输出检查器](../../apps/desktop/tests/check_table_engine.py) 对比普通和分片索引、完整数字、统计、指定来源、文件变化及故意不完整的模型输出。[三行表](../../apps/desktop/tests/table_recall.py) 检查模型输入和行级引用。[边界表](../../apps/desktop/tests/table_limits.py) 检查 30,001 行、跨行字段、停用与改小重扫。
- [桌面用例](../../apps/desktop/tests/first-library.cjs) 检查用户可见行为。脚本通过只证明所断言的内容。网页模拟、宿主原生窗口、真实模型、模拟模型和线上网络分别标注。

## 依赖与分工

| 待测模块 | 关键断言 | 证据入口 |
| --- | --- | --- |
| [02 索引](ingestion.md) | 候选、成功、排除、失败能对账。正文和视觉片段可定位，秘密不入库 | 扫描策略、课件和长路径 |
| [03 检索](retrieval.md) | 真值对象是否进候选、入模、回答、正确引用。按阶段归因 | 分片问答与快报 |
| [04 SQL](query.md) | 独立重算，检查筛选口径和多重集。快慢计划语义一致 | 两季流水、跨表核对、事件回放 |
| [05 记忆](memory.md) | 替换、撤销、重启与多身份隔离。过期步骤不能复用 | 长任务、迁移与生命周期 |
| [06 桌面](desktop.md) 及子卡 | 数据与界面一致，授权失败可见，旧证据拒绝，宿主选择独立 | WebView、连接单测及单独的宿主矩阵 |

## 2026-12-28 开发版回归

- `v1.8.3..a965f66` 共 21 个提交，再加三个发布提交到 `02d1948`（v1.8.4）。Windows x64 复测含工作区改动，未打新包。按 [01](integration.md) 分组跑锁定依赖的 Rust 测试，默认 121 过、8 忽略。另跑本地 E5 与原生源码 4 项、SQLite 独立插件 1 项、临时 PostgreSQL 17.2 加载 federation 下 postgres.sql 与 campaign.sql 后 3 项，全部通过。CLI 单独 Clippy 通过。全工作区 `scripts/verify.ps1 -Locked` 在格式检查停止，未批量重排已有代码。
- [部署时间线](../kernel-agent-trials.md)全量、发布版、开发版分别答对 4、3、4 题。开发版每题前五条均齐证，尚无真实耗时优势证据。两种索引分别跑下方两个企业脚本加 `--strict`，首批 12/12 和 4/4，第二批 6/6，缺记录 2/2 提示未解析且没有混入近似单据。仅测证据和统计。表格日期和并列两种布局、搬家交接 8/8、长任务与迁移通过。
- 发布预检 `python -B scripts/release-candidate.py` 使用原 1.8.4 Release 引擎和当前集成代码。连接 72 过、1 Linux 跳过，S3 5 过，Android 更新 2 过，桌面模拟与本地联邦通过。另跑 Android 四组 Node 用例及 Java 断点续传、低盘测试。宿主与安装边界见 [06A](plugins.md) 和 [01](integration.md)。

## 已知问题与待办

1. 已用过的 18 题属于回归集。另行设计含小数正负、前导零、重复业务行、同文不同出处、新旧版本、筛选否定、同名表、空值、缺失行及无答案的问题。**业务表完全相同的两笔交易也要按两行计入总量**。检索正文去重不能改变统计口径。
2. 对答案同时检查记录集合、数量、每条实体与数值配对、单位、证据范围及引用支持度。曾出现六条都列出却写成五条。单纯字符串命中不能算答对。原文回退单列。
3. 分别留出未见过的文件和问法。测试适配器发生过换行转换和误读去重计数的问题。若判断脚本有错，保留旧输出和原因，修正后对新旧程序都重跑。不要根据产品输出重新定义真值。

## 验收标准与命令

- [企业检查器](../../scripts/enterprise_eval.py)在临时库运行 `python -B scripts/enterprise_eval.py $kb $model`，另加 `--shards` 复测分片。`--baseline` 与基线 JSON 逐题对照，`--strict` 要求全通过。混合检索只算前五条内必需证据齐备且版本回读一致。结算流水另查筛选参数、笔数和金额。增加来源后单独测同号隔离与旧引用失效。第二批运行 `python -B scripts/enterprise_holdout.py $kb $model --report .local/holdout.json`。候选三首批混合两种索引均为 12/12 和 4/4，第二批首次留出 3/6，两道缺记录题均混入近似单据。结果与局限见[实测记录](../enterprise-validation.md)。

先在仓库根设置[测试变量](../workstreams.md)。Python 需要 openpyxl，真实混合检索需要本地 E5。缺少样本时才运行第一条生成命令。默认不设置 `KB_TABLE_TEST_KEY_FILE`，以免触发在线请求。

```powershell
if (!(Test-Path .local/table-oracle/oracle.json)) { python -B apps/desktop/tests/table_oracle.py }
python -B apps/desktop/tests/table_oracle.py --check
python -B apps/desktop/tests/check_table_engine.py $kb $model
python -B apps/desktop/tests/check_table_engine.py $kb $model --shards
python -B apps/desktop/tests/table_recall.py $kb $model
python -B apps/desktop/tests/table_limits.py $kb
```

- 上述每条分别看进程退出码与断言。18/18 两种索引各自通过，三行表两条引用齐全，快报六组全对，万行表逐项与独立真值相同。敏感标记泄露、跨身份读取、授权绕过、错误金额或错引均记录为失败。
- 交给 [01](integration.md) 的最小记录包含基线与候选哈希、数据与模型、命令、通过数和分母、错误样例与最早失败阶段。性能另记重复次数、冷暖、时延分布和资源用量。
- `fb70c49` 记录的复测中，仅对这组命令中的独立真值执行 `--check`，18 题数据一致。两种索引及真实模型的前次结果见[表格专项](../table-query.md)。各模块新增复测见相应任务卡。

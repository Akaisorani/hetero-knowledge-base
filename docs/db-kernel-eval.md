# 数据库内核维护与云上运维检索验收

2026-12-26，Windows CPU，multilingual-e5-small@614241f6-fp32-mean-l2-window480-v1。目标是判断一次检索能否同时拿到定位问题所需的现场、代码、历史修复、回归或运维材料。代码和回归来自真实上游提交，按提交版本核对后写成短中文笔记，现场与实例为模拟记录。只运行了 Hetero KB，未启动 GaussDB 或 openGauss，未执行上游 SQL、备份及恢复脚本，未测试模型能否正确诊断和处置。

## 首批依据

以下链接固定到 openGauss 社区 GitHub 镜像中的具体修订。短编号用于定位提交，不能据此推断哪个发行包包括该修复。华为云商业 GaussDB 的行为另查相应部署形态及版本文档。

| 证据来源 | 需要跨材料还原的关系 |
| --- | --- |
| [!10430 · a1ad1263](https://github.com/opengauss-mirror/openGauss-server/commit/a1ad12630937bdd9c7df71068319704ce2f91cac) | 删列后 MERGE 连接输出列号与更新动作的属性编号可能不同。对照 `planner.cpp` 中检查分区键的时机和 `merge_into_partition_row_movement.sql`，区分禁迁时报错与允许迁移时写入新分区。 |
| [!10442 · 91e40237](https://github.com/opengauss-mirror/openGauss-server/commit/91e4023792a2434ea4501580b05279abaf96e7c4) | 并发更新跨分区移动时，BEFORE 触发器可能无声跳过目标行。查锁结果、更新与删除的冲突语义，以及 `trigger-row-movement.spec` 的双会话顺序。 |
| [!10487 · cd4a865c](https://github.com/opengauss-mirror/openGauss-server/commit/cd4a865cc907ab4164e85c84bb6c42b9acd9d048) | 同样涉及分区和并发更新，B 兼容库外连接目标未匹配时却要查 `ExecLockRows` 对重检槽位的处理，核对 `multi_update.sql`。 |
| [!10462 · 11a30175](https://github.com/opengauss-mirror/openGauss-server/commit/11a301757fd591a0f29e924d47fb21d6e336114c) 与 [!10070 · f0e7f24e](https://github.com/opengauss-mirror/openGauss-server/commit/f0e7f24ef70228bf0f12f22e2690d9de266b1f61) | 远程 PTRACK 的代理启动时机影响表空间目录检查，关联 `backup.cpp`、`file.cpp` 和本机 SSH 替身测试。另一项对显式父备份的限制属于不同问题。 |
| openGauss 6.0.0 [分区建表](https://docs.opengauss.org/zh/docs/6.0.0/docs/SQLReference/CREATE-TABLE-PARTITION.html)、[gs_probackup](https://docs.opengauss.org/zh/docs/6.0.0/docs/ToolandCommandReference/gs_probackup.html) 与华为云 [GaussDB 分布式 V2.0-3.x 行迁移](https://support.huaweicloud.com/fg-gaussdb-dist/gaussdb-18-0072.html) | 手册只用于定义语义和配置核查。旧版手册不能证明后续修复已进入某个部署。 |

## 运行与指标

从仓库根运行 [检查器](../scripts/db_kernel_eval.py)。仅将当组资料写进临时输入目录，问题、预期文件集合和结果保留在外部。所有运行均新建库。普通索引和每片十个文件的分片索引分别测试。

```powershell
$kb = (Resolve-Path target/release/kb.exe).Path
$model = (Resolve-Path .local/models/multilingual-e5-small).Path
python -B scripts/db_kernel_eval.py $kb $model --baseline docs/measurements/db-kernel-base.json --report .local/db-kernel.json
python -B scripts/db_kernel_eval.py $kb $model --shards --baseline docs/measurements/db-kernel-base-shards.json --report .local/db-kernel-shards.json
python -B scripts/db_kernel_eval.py $kb $model --holdout --baseline docs/measurements/db-kernel-base-holdout.json --report .local/db-kernel-holdout.json
python -B scripts/db_kernel_eval.py $kb $model --holdout --shards --baseline docs/measurements/db-kernel-base-holdout-shards.json --report .local/db-kernel-holdout-shards.json
```

- 每题仅提交原始问题，使用 `kb search --retrieval-mode hybrid --top-k 5 --limit 5 --hops 0`。无二次手工提示。前五条必须覆盖该题所有必需文件的完整短记录，并按对象及版本回读。另核对当前状态、来源和路径。重复命中只算一次。
- 报告逐题保存有序路径、缺口和失败阶段。总证据以「问题、必需文件」对计数。命令、索引或证据异常即中止。默认报告质量缺口，加 `--strict` 时任一未找齐即返回非零。`--baseline` 校验两次报告的输入、真值、模型和索引模式，逐题列出新增和丢失的证据。只要原先命中的一份必需材料不再出现，就返回非零。
- 这是小规模、短笔记、固定预算的检索回归。没有测大仓库长代码解析、分支适用性、跨库授权、实际回答或处置正确率。新旧证据可能同时进入前五。输出仅供追索，执行生产动作仍需核对现场版本、变更授权和回退条件。

## 首批基线

现有 Release 二进制 SHA-256 前 12 位 `bcb4e68df526`，工作树 HEAD `d4bd254`。20 份输入、8 道题共要求 26 份逐题证据。[普通索引](measurements/db-kernel-base.json)和[两片索引](measurements/db-kernel-base-shards.json)均找齐 3/8 题，命中 20/26 份必需证据。全部 20 个不同对象都曾回读成功，六处缺失发生在检索阶段。

自然问删列后漏行，找到了历史修复与脚本，却漏掉规划器原因。直接问合入编号能找齐。问并发等待后 UPDATE 0 时，触发器修复和实现均未进入前五，另一种外连接故障却排到第二。直接问函数名时找到全部材料。远程备份的两种问法分别漏掉预检代码和测试，外连接报错题漏掉重检实现。仅看首条命中不足以判断能否支撑完整诊断。

## 第二批独立场景

[第二批资料与检查项](../scripts/db_kernel_eval_holdout.py)用另一套临时库，20 份短记录、7 题，首次对比前仅向实现方提供领域和汇总数字。首次对比后转作回归。保留相同模块、不同版本或相似症状的干扰材料。

| 上游版本与文档 | 核对内容 |
| --- | --- |
| openGauss [883ec21e](https://github.com/opengauss-mirror/openGauss-server/commit/883ec21e1a54ed293a198cb2a5db6f1089aae9e4)、[727e2662](https://github.com/opengauss-mirror/openGauss-server/commit/727e2662649c7439d08878ff5cb92a9cda036df3) | 两次 BM25 维护分别涉及删除后的页内偏移保护、事务回滚后的可见性与统计。对照 `bm25_varblock_003.sql`、`bm25_varblock_002.sql` 与 `bm25_partition_local.sql`，区分清理前后和回滚后的不同时点。 |
| openGauss [3ea6b3d9](https://github.com/opengauss-mirror/openGauss-server/commit/3ea6b3d91d4974c2767012b2f104ec8a862dfc2f)、[f28b8dcb](https://github.com/opengauss-mirror/openGauss-server/commit/f28b8dcbb0b1018f438b4e25d6002c83c4c61ae2) 与 [6.0.0 VACUUM 手册](https://docs.opengauss.org/zh/docs/6.0.0/docs/SQLReference/VACUUM.html) | Ustore 聚簇限制的首次变更及依据测试反馈补充的另外两个入口。区分 `cluster.sql` 直接断言、旧库残留标志处理和 FULL 清理的锁需求。仅有直接拒绝用例不足以证明升级路径已测。 |
| 华为云 GaussDB [存储 FAQ，2026-01-23](https://support.huaweicloud.com/gaussdb_faq/gaussdb_01_394.html)、[指定分片扩容，2026-12-08](https://support.huaweicloud.com/usermanual-gaussdb/gaussdb_01_0195.html)、[实例扩容，2026-10-21](https://support.huaweicloud.com/intl/zh-cn/usermanual-gaussdb/gaussdb_01_165.html) | 模拟分布式独立部署的三分片盘满只读告警，核查实际阈值、主备条件、指定分片的扩容要求和维护限制。另设集中式 V2.0-9.0.0、32 vCPU 实例，要求对照两种扩容文档的单片上限。现场数值自编，文档来自不同站点，实际额度需另核对部署区域、版本及控制台。 |

[普通基线](measurements/db-kernel-base-holdout.json)找齐 4/7 题、命中 20/23 份必需证据。[两片基线](measurements/db-kernel-base-holdout-shards.json)同为 4/7 题、命中 19/23 份。两者都漏掉删除清理的块管理细节和集中式实例容量上限。普通索引还漏掉回滚可见性实现，分片索引则漏掉 FULL 维护手册及指定分片的容量对照。只比较总通过率会掩盖两种索引的差异。

## 首轮候选

Debug 程序 `e8d28220ea4a`。只比较结果正确性，未将 Debug 与 Release 的耗时作比较。下表每项均在新建库中运行一次，箭头左侧为基线。

| 题组与报告 | 全部必需材料齐备 | 命中必需材料 |
| --- | --- | --- |
| [首批普通](measurements/db-kernel-candidate1.json) | 3/8 → 7/8 | 20/26 → 24/26 |
| [首批分片](measurements/db-kernel-candidate1-shards.json) | 3/8 → 7/8 | 20/26 → 24/26 |
| [留出普通](measurements/db-kernel-candidate1-holdout.json) | 4/7 → 6/7 | 20/23 → 22/23 |
| [留出分片](measurements/db-kernel-candidate1-holdout-shards.json) | 4/7 → 5/7 | 19/23 → 20/23 |

四组均未丢失基线已命中的必需材料。两种索引都补齐了 MERGE 规划器、远程备份、外连接重检和 BM25 删除问题。仍有以下反例。

- 并发 UPDATE 0 的自然语言题优先返回外连接改动，未关联正确的触发器修复和代码。精确函数名问法能命中。
- 集中式 28 TB 的问题两种模式都漏了对应版本与规格上限，分片还缺分布式对照材料。首条命中的是实例描述，不能据此确定扩容可行。
- Ustore 旧库问题的两片检索依然找不到 FULL 清理的锁约束，不能直接据提交说明判断运维窗口。

## 第二轮回归

Release 程序 `faec65bdd940`，按相同基线逐题比较。两组问题均已公开，以下成绩只作回归。

| 题组与报告 | 全部必需材料齐备 | 命中必需材料 | 基线已有证据丢失 |
| --- | --- | --- | --- |
| [首批普通](measurements/db-kernel-candidate2.json) | 7/8 | 25/26 | 1 |
| [首批分片](measurements/db-kernel-candidate2-shards.json) | 7/8 | 25/26 | 1 |
| [第二批普通](measurements/db-kernel-candidate2-holdout.json) | 7/7 | 23/23 | 0 |
| [第二批分片](measurements/db-kernel-candidate2-holdout-shards.json) | 7/7 | 23/23 | 0 |

补齐触发器、FULL 手册和扩容上限证据，但发现新的回退。问华为云 GaussDB 分布式 V2.0-3.x 能否沿用 openGauss 修复结论，检索却把四份远程备份材料排在前面，第五条才是行迁移手册，缺失核查分支与实际构建的 `notes/scope.md`。这项此前两种布局均通过，故首批两个命令均按预期返回 1。总分上升不能抵消已命中证据的丢失。

## 第三轮回归

Release 程序 `4b7c3787af81`。当问题有版本限定且不含技术标识时，不再仅凭“修复”一词提升历史变更。只有与问题有一定关联的记录才参与历史组的优先选择。四组按同一基线加 `--strict` 运行，逐题未丢失基线已经命中的必需证据。

| 检查项 | 普通 | 每片十文件 |
| --- | --- | --- |
| 历史问题、代码、回归及产品边界 | [8/8，26/26 份](measurements/db-kernel-candidate3.json) | [8/8，26/26 份](measurements/db-kernel-candidate3-shards.json) |
| BM25、Ustore 与华为云 GaussDB 运维 | [7/7，23/23 份](measurements/db-kernel-candidate3-holdout.json) | [7/7，23/23 份](measurements/db-kernel-candidate3-holdout-shards.json) |

第三轮按已公开问题做回归，不能估计真实工单的诊断率。关键证据齐备时仍可能有无关记录。分支适用性、同名文件归属、故障因果和操作风险需要独立核对。原生源码复测、宿主回读和后续摘要修正见[内核变更与长任务](kernel-impact.md)。

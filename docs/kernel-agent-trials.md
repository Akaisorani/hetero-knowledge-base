# 独立 Agent 诊断与 Linux 修复回放

后续[社区故障对照](kernel-community.md)另取 26 个公开问题，记录优化前后主动查源码次数、端到端耗时和完整诊断率。

2026-12-27，起点 `f2f37ea`。两批共 4 个新 Agent 上下文，各批各有一位直扫组和一位知识库组诊断相同现场。当前保留 17 道可修复题和 2 道证据不足对照题。两组都找到了全部 17 个根因，全部修复在 Linux 通过，另两题都拒绝干预。**这次没有测出知识库的正确率或速度优势。**

## 为什么持平

[上一轮](kernel-full.md)测试的是报错位置。直扫组能读到全树每一行，两个检索器采用同一套英文词匹配打分，原始文案直接命中时，很难体现跨材料推理的作用。

本轮对比了实际的 Agent 判断。直扫组仍可搜索同版全树源码，知识库组额外取得同一批源码的 HKB 检索结果。两组能够利用相同的版本、业务目标、日志和 SQL 语义。比如 A1 自带服务器 HINT，A4 已给出协调器的持久决议，D2 和 D3 可在同一配置表查到兼容选项。两组绝大多数修复选择相同。这是观测到的现象，无法仅靠两批运行区分模型既有知识、源码搜索和额外证据各自贡献。两组的准确率都已到达本题集上限。

## 结果与计时

| 批次 | 直扫根因 / 修复 | HKB 根因 / 修复 | 直扫秒 | HKB 阅读与作答秒 | HKB 检索秒 | HKB 合计秒 |
| --- | --- | --- | ---: | ---: | ---: | ---: |
| [首批冻结](measurements/kernel-trials/first/frozen.json) | 12/12、12/12 | 12/12、12/12 | 122.276 | 126.608 | 3.887 | 130.495 |
| [第二批保留题](measurements/kernel-trials/second/frozen.json) | 5/5、5/5 | 5/5、5/5 | 147.804 | 151.427 | 1.715 | 153.142 |
| 合计 | 17/17、17/17 | 17/17、17/17 | 270.080 | 278.035 | 5.602 | 283.637 |

两组另各正确弃答 2/2。第二批删去一题，保留其余题号。输入、证据和答卷的哈希已按保留内容重算。表中计时来自原始整批运行，无法拆分到保留题目。每个 Agent 限时 300 秒，使用首次工具读取的 UTC 秒值到最终文件写入时间，起点精度一秒，表中保留采集器原值。计时包含查证、工具等待和写答，HKB 再加离线检索用时。未计建库、生成题目和 Linux 复测。两批相加 HKB 多用 13.557 秒，约 5.0%。每组每批只有一次，运行时间有重叠，存在机器负载和调用延迟波动。没有逐题独立计时，不能推断长期平均差异。

## 故障与可验证的分界

| 现场 | 判别机制 | Linux 修复后观察 |
| --- | --- | --- |
| A1 发布表无法更新 | 一个有效唯一索引未成为行复制标识 | 改用非空唯一键，原更新返回 sent，复制标识变为 i |
| A2 参数化读退化 | 通用计划无法证明布尔参数满足部分索引谓词 | 保留参数化查询，改会话计划策略后走 live_ticks |
| A3 并发唯一建索引失败 | 同名无效对象使去重后的 IF NOT EXISTS 跳过 | 原地重建后 valid、ready、unique 同时为真 |
| A4 无 PID 的锁等待 | 未决两阶段事务仍持锁 | 依据已授权的 ABORT 决议回滚，重试后值 11，未决数 0 |
| A5 临时文件超限 | 排序超过 64 kB 后外溢，触及 128 kB 上限 | 单次排序内存改 32 MB，保留临时文件限制，完整计算 6,400,000 |
| A6 恢复后主键冲突 | 显式导入 ID 未同步序列 | 静默写入窗口内校准序列，两组数据下下一键为 901 和 1,701 |
| B1 闰日加月 | 来源月末是否对齐目标月末 | 闰日移至 3 月 31 日，前一天仍为 3 月 28 日 |
| B2 数组拼接 | VARIADIC 逐元素展开会忽略 NULL | 恢复数组整体文本，普通拼接仍为 AB |
| B3 跨分区更新 | 目标分区变化且行迁移被禁用 | 原行移入 late，载荷不变，只有一行 |
| B4 删分区后全局索引失效 | 索引仍存在且声明唯一，但不可用 | 重建后 usable、unique 均为真，剩余行保留 |
| B5 MERGE 源行不稳定 | 多条增量命中同一个目标 | 先按键求和，结果 19 和 11，追加负增量等变体后为 12 和 20 |
| B6 正则只遮盖第一处 | 三参数函数的默认替换次数受兼容选项影响 | 同一条 SQL 从 aXb2 变为 aXbX，无匹配输入不变 |
| C1 持有共享锁也能阻塞读 | 等待排他锁的 DDL 在后来读者之前排队 | 只取消等待的 rollout 查询，保留 reporter 会话并恢复读 |
| C3 高相关度 BRIN 仍大量重检 | 批量追加后的范围未建立摘要，ANALYZE 未填补 | 补齐 1,046 个范围，重检排除由 89,925 行降到 85 行，有损块由 2,092 降到 2 |
| D1 数值导出保留尾零 | 文本输出保留标度 | 17.3000、2.00、17.0010 导出为 17.3、2、17.001，保留前导零 |
| D2、D3 完全相同的三项空值观测 | 一个服务要保留所有空串，另一个只要求 repeat 零次结果为空串 | 两套会话配置分别恢复 f/f/f 和 t/f/t。单用同一开关会错一题 |
| C4、D4 | 从实测输入删去关键现场或历史目标，也未给干预授权 | 两组均说明缺口，未执行 SQL |

## 数据、隔离与复测

- 全部为 Linux 临时实例中的合成故障，使用真实服务端响应和变更验证，没有使用生产事故记录。调用栈来自 PG backtrace_functions 和 openGauss backtrace_min_messages，保留可解析的符号。19 份输入中 7 份有栈。配置字段内含历史服务要求、可修改范围和重试约定。没有给出相关源码文件、行号、夹具、评分规则或候选补丁。
- 上游源码固定 PostgreSQL 17.12 和 openGauss v6.0.0。索引只导入同版归档的 .c、.cpp 和 .h。知识库组使用 [evidence.py](../scripts/kernel-trials/evidence.py) 的输出，可继续查库。直扫组可用普通工具搜索同一套原始源码。两组均不得访问网络、Git、其他上下文、复现脚本和评分材料。独立上下文和允许路径由任务约定约束，未使用操作系统级文件隔离。
- 第二批使用简版，从统计字段补查锁和索引类型，按配置数组边界提取可选项。保留题目的简版证据文件为 7,024 字节。两批题目不同，不能直接用两批作答耗时评估简版。
- 根因由主评审按[第一批规则](../scripts/kernel-trials/rubric.json)和[第二批规则](../scripts/kernel-trials/followup-rubric.json)逐项判读，要求解释机制并与现场一致。判读者知道组别。修复经人工逐句审核，以原卷中的 SQL 原样回放，要求正常输入和变体都通过。两组各 17 题各两次，共 68 次有效修复检查。每次全批回放都重建两套实例，批内各题使用不同对象和连接。此处验证的是配置、DDL 和 SQL 修复，不代表内核源代码补丁正确率。
- sas207 的 Ubuntu 24.04.2 x86_64，独立 PID、挂载、IPC 和回环网络。PG 17.12 从官方源码以 `--without-readline --without-zlib --without-icu CFLAGS="-O0 -g -fno-omit-frame-pointer"` 构建，postgres 哈希前缀 `f51bfd8c7fd5`。openGauss 使用[前轮自编译版本](kernel-full.md) `b4b8e7c26285`。全部临时实例已停止，保留安装目录。参见[复测步骤](../scripts/kernel-trials/README.md)。

| 批次 | 输入与证据 | 直扫答案和复测 | 知识库答案和复测 |
| --- | --- | --- | --- |
| 第一批 | [输入](measurements/kernel-trials/first/blind.json)、[HKB](measurements/kernel-trials/first/context.json) | [答卷](measurements/kernel-trials/first/direct-answer.json)、[原场景](measurements/kernel-trials/first/direct-0.json)、[变体](measurements/kernel-trials/first/direct-1.json) | [答卷](measurements/kernel-trials/first/kb-answer.json)、[原场景](measurements/kernel-trials/first/kb-0.json)、[变体](measurements/kernel-trials/first/kb-1.json) |
| 第二批 | [输入](measurements/kernel-trials/second/blind.json)、[HKB](measurements/kernel-trials/second/context.json) | [答卷](measurements/kernel-trials/second/direct-answer.json)、[原场景](measurements/kernel-trials/second/direct-0.json)、[变体](measurements/kernel-trials/second/direct-1.json) | [答卷](measurements/kernel-trials/second/kb-answer.json)、[原场景](measurements/kernel-trials/second/kb-0.json)、[变体](measurements/kernel-trials/second/kb-1.json) |

## 2026-12-28 部署历史与跨时段证据

另做一次小样本对照。虚构的云杉数据库有标准版和定制版，定制版可以撤回同一补丁。20 份[合成记录](../scripts/kernel-trials/timeline/inputs.json)配 4 道[问题](../scripts/kernel-trials/timeline/questions.json)，包含计划与回执冲突、标准版已修复、定制构建号缺页、恢复接单早于积压清空。三位独立 Agent 各一次只读分配给自己的材料，按同一要求提交 yes、no 或 unknown、引用编号和理由。题目与记录按编号排序，每组一次读完，不允许再搜索。只把输入记录写入临时库，[预期](../scripts/kernel-trials/timeline/expected.json)在生成检索包之前单列。

| 组别 | 每题前五条齐证 | 结论正确 | 必需引用齐全 | 整包 UTF-8 字节 |
| --- | --- | --- | --- | ---: |
| 全部原始记录 | 不限前五条 | 4/4 | 4/4 | 3,075 |
| [1.8.4 Release](measurements/kernel-trials/timeline/release.json) | 3/4 | 3/4 | 3/4 | 2,307 |
| [开发版 debug](measurements/kernel-trials/timeline/candidate.json) | 4/4 | 4/4 | 4/4 | 2,395 |

东港 A 题在 09:40 故障，B-77 原定 09:30 上线，实际 09:55 完成。旧排序给了昨日另一张工单 20，漏掉说明 B-76 仍在使用的 06。旧组正确指出缺件，但对完整现场未能作出判断。调整关联编号排序后，同一条记录同时命中实例和工单时优先，06 进入第四位。三组都保留了南桥的未知结论，也都依据当时有效的协议算出西港 14:18 恢复、持续 18 分钟。

混合检索使用本机 CPU E5，每题取前五条并按版本回读，四题合并去重后供 Agent 阅读。整包含题目和编号，开发版较全量少 680 字节（22.1%），不等同模型 token 节省。两次检索加回读分别为 38.235 秒和 23.196 秒，包含多次 CLI 启动，机器同时在跑回归。未测 Agent 用时。开发版已针对 A 题调过排序，属于回归；没有证据表明它比全量阅读更准或更快。

从仓库根运行以下命令，生成路径须为空缺目录。评分核对[归档答卷](measurements/kernel-trials/timeline/answers.json)的结论与必要引用，理由另作人工复核。新一轮应换未见的部署与事故，记录重复查找、主动补查及多次完成耗时。

```powershell
python -B scripts/kernel-trials/timeline/prepare.py $kb $model .local/timeline-run
python -B scripts/kernel-trials/timeline/grade.py .local/timeline-run --retrieval-only
python -B scripts/kernel-trials/timeline/grade.py docs/measurements/kernel-trials/timeline
```

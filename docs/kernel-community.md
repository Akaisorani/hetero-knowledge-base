# PostgreSQL 社区故障的 Agent 对照

2026-12-28，Windows x64，HKB 1.8.4 Release，工作树起点 `02d1948`。**优化后，两次对照都减少了 Agent 主动查源码的次数。速度优势只在首次出现，完整诊断率没有超过直读组。** 适配器在实验脚本中，未改变已发布产品的默认检索。

## 结果

26 道公开问题改写成 6 道开发题和 20 道留出题。首轮 12 题，次轮 8 道新题。另给全新 Agent 重复次轮，复跑不增加题数。每四题一组，七对独立上下文，共 14 份答卷。两组均可自行查同版源码，HKB 组多一份自动检索材料，计入预算。每一行的秒数是各批用时之和。

| 轮次 | 组别 | 完整诊断 | 主动查源码次数 | 追加读取轮数 | 读取字节 | 预检索秒 | 含预检索总秒 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 首轮 | 直读 | 12/12 | 61 | 13 | 130,005 | 0 | 192.936 |
| 首轮 | HKB | 11/12 | 55 | 12 | 115,363 | 35.939 | 225.048 |
| 次轮 | 直读 | 8/8 | 32 | 8 | 63,880 | 0 | 117.647 |
| 次轮 | HKB | 8/8 | 26 | 6 | 67,203 | 2.656 | 107.694 |
| 次轮复跑 | 直读 | 8/8 | 32 | 7 | 68,418 | 0 | 113.435 |
| 次轮复跑 | HKB | 7/8 | 27 | 7 | 67,793 | 2.534 | 113.672 |

次轮两次合计，HKB 将主动读源码请求从 64 次降到 53 次，少 17.2%。首次快 8.5%，复跑慢 0.2%，合计快 4.2%。读取字节合计多 2.0%。完全相同的主动请求在同批内两组都没有重复。主动请求按正则或行范围参数计数，不含 HKB 自动检索。不能据此声称后端总工作量减少。字节包含题干、预检索片段和追加读取正文，不等于模型 token。只有两次观测，机器负载及模型生成用时都有波动。

**两个未通过项**

1. 首轮 D4 的[并发取号](https://dba.stackexchange.com/questions/339364/how-to-have-postgres-return-id-when-on-conflict-do-nothing)。两组都解释了唯一性检查和语句快照的差异。HKB 组给出的重新查询能解决一次竞争，但并发删除时只说循环重试，遗漏预设的停止条件。直读组给了超时。初审忽略了这个缺口，按原标准修正了[处理方案分](measurements/kernel-trials/community/review.json)。
2. 次轮复跑 N7 的 [JSON 标量](https://stackoverflow.com/questions/75382194/postgres-jsonb-array-elements-returns-cannot-extract-elements-from-a-scalar)。HKB 组给出的历史记录兼容查询正确，却预测 JSON 字符串取 `->> 0` 会得到 SQL NULL。[17.2 实测](measurements/kernel-trials/community/next/replicate/n7-probe.json)得到字符串内容，扣[验证分](measurements/kernel-trials/community/next/replicate/review.json)。两轮及复跑的所有核心引用都命中事先列出的函数，准确引用仍不能保证每条推论成立。

## 如何比较

- 只用 Stack Overflow、DBA Stack Exchange 和 PostgreSQL 社区的普通使用问题。自行构造小表、输入与约束，统一按 PostgreSQL 17.2 解释。未使用安全类问题、生产故障原始数据或社区答复作检索语料。原帖版本和上下文可能不同。题目对本次作答上下文均未见，不能排除模型预训练见过公开帖子。D6 的外键截断限制曾在旧定位题 p13 出现，这次增加了保留子行和置空要求。D6 两组都通过，剔除后首轮为 11/11 与 10/11。
- 原始题号、版本文件和封存信息见[首轮](measurements/kernel-trials/community/frozen.json)和[次轮](measurements/kernel-trials/community/next/frozen.json)。[评分协议](../scripts/kernel-trials/community/protocol.md)预先规定四项都通过才计完整。检查根因、约束内方案、可区分的验证与预期、文件和函数内行号。评阅者知道组别。以独立上下文、分开的输入和预期及允许路径约束隔离，未做操作系统级隔离。
- 双方使用相同的 852 个后端 C 文件及函数、错误码目录。共同读源工具按每批 300 秒、8 轮追加查询、65,536 字节执行，超过时间按未完成计。计时从首次读题到首次交卷文件写入，用事件起点和文件时间计算，可与提交命令耗时相差数毫秒。计入 HKB 检索和回读，复用已有索引，不含一次性建库、评审或实机复测。所有题已公开，只供回归。

## 优化与反例

首轮从 SQL 词项、错误码、执行器节点和内置函数目录生成多条查询。用真实 HKB 词法索引，核对命中原件的哈希，按字段、附近词组、报错和函数名排序。[开发题前五条](measurements/kernel-trials/community/development.json)的核心函数覆盖从 2/6 提高至 6/6，首轮留出仅 5/12。Agent 仍需主动查源码。

次轮复用三个只读进程。按题中类型重排 pg_proc 重载，追查聚合过渡函数和同文件包装函数。首轮 [S4 跨夏令时](https://stackoverflow.com/questions/53270410/generate-series-over-daylight-savings-change-varied-results-depending-on-server-timezone)原先优先查到整数重载，S5 的聚合入口只给了占位名。优化后分别找到 `generate_series_timestamptz_internal` 和 `json_agg_transfn_worker`。同一批 12 题[重放](measurements/kernel-trials/community/replay.json)覆盖 7/12，预检索由 35.939 秒降至 4.537 和 4.399 秒，含进程启动。代码与运行条件同时变化，未单独归因。次轮新题覆盖 4/8，漏了 CSV 空值转换、JSON 数组重数、前缀索引和复制表默认值。不能用重放的速度替换原始 Agent 实验计时。

复跑后添加了[独立查证入口](../scripts/kernel-trials/community/lookup.py)，可按操作符左右类型查本地 pg_operator.dat 和 pg_proc.dat。实测 `jsonb ->> int4` 进入 jsonfuncs.c 的 `jsonb_array_element_text`，`jsonb ->> text` 进入 `jsonb_object_field_text`。该入口未参与已计分的盲测。下一轮重点验证重试退出条件和额外验证语句的预期，并给自动检索增加按置信度少返回候选的对照。

## 原始材料和复测

- 首轮 [SQL 题干](../scripts/kernel-trials/community/sql-input.json)与[出处及预期](../scripts/kernel-trials/community/sql-key.json)、[运维题干](../scripts/kernel-trials/community/ops-input.json)与[出处及预期](../scripts/kernel-trials/community/ops-key.json)、[建模与写入题干](../scripts/kernel-trials/community/ddl-input.json)与[出处及预期](../scripts/kernel-trials/community/ddl-key.json)。答卷、检索点位、查询日志和计时见 [A](measurements/kernel-trials/community/a.json)、[B](measurements/kernel-trials/community/b.json)、[C](measurements/kernel-trials/community/c.json)。
- 次轮[题干](../scripts/kernel-trials/community/next-input.json)与[冻结预期](../scripts/kernel-trials/community/next-key.json)。三个出处链接原先循环错位，正确对应为 [N4 数组重数](https://stackoverflow.com/questions/73680662/postgres-jsonb-contains-should-consider-duplicates)、[N6 前缀索引](https://dba.stackexchange.com/questions/53811/why-would-you-index-text-pattern-ops-on-a-text-column)、[N8 复制序列](https://stackoverflow.com/questions/12264719/how-to-copy-structure-and-contents-of-a-table-but-with-separate-sequence)。保留[链接勘误](measurements/kernel-trials/community/next/source-corrections.json)，题干、预期和计分未变。首次 [D](measurements/kernel-trials/community/next/d.json)、[E](measurements/kernel-trials/community/next/e.json)，复跑 [D](measurements/kernel-trials/community/next/replicate/d.json)、[E](measurements/kernel-trials/community/next/replicate/e.json)。
- [首轮实机](measurements/kernel-trials/community/controls.json)与[次轮实机](measurements/kernel-trials/community/next/controls.json)均已重复验证，最后一次复测输出与归档逐字节相同。手写等价场景验证机制和处理办法，未执行 Agent 提交的文本。O4 用手工分析叶表模拟叶子已有统计。N6 因 17.2 构建缺 ICU，先用 17.2 的 Windows libc 非 C 排序，再用 17.12 的 en-x-icu 补测，均得到前缀范围条件，未验证 17.2 与 ICU 的组合。缩小数据规模后的计划和耗时不外推生产。
- [构建、评分与新问题查询命令](../scripts/kernel-trials/community/README.md)。

# 内核改动、故障定位与长任务交接

本轮测试有三种输入。内核定位使用固定版本的完整 openGauss 源文件，历史与运维测试使用根据上游修复和华为云 GaussDB 文档撰写的笔记及模拟现场，个人任务使用临时资料和模拟日期。没有接入生产数据库、企业代码仓库或私人行程。

## 评审一个跨模块改动

以同步提交等待为例。把代码目录、Git 历史、测试和运维文档分别作为授权来源。用本轮程序重新扫描 C/C++，分批目录也执行刷新。仅更新程序不会重写已发布的索引。根据现场记录锁定产品、提交、部署方式和配置。用 `search_knowledge` 指定 `retrieval_mode`，或用 CLI 复核。

```powershell
$kb = (Resolve-Path target/release/kb.exe).Path
$model = (Resolve-Path .local/models/multilingual-e5-small).Path
& $kb search SyncRepWaitForLSN --data-dir $db --retrieval-mode lexical --hops 0 --top-k 5 --limit 5
& $kb search "RecordTransactionCommit 中 XLogWaitFlush 和 SyncRepWaitForLSN 的调用顺序及条件" --data-dir $db --retrieval-mode hybrid --hops 0 --top-k 5 --limit 5
& $kb search "ProcessStandbyReplyMessage 哪个分支调用 SyncRepReleaseWaiters？查实现与声明" --data-dir $db --retrieval-mode hybrid --hops 0 --top-k 5 --limit 5
& $kb evidence --data-dir $db --object-id $id --file-version $version
```

- **入口和不变量。** 在[事务提交](https://github.com/opengauss-mirror/openGauss-server/blob/b819313c570b401168e282a20b1b1e0a68d21a95/src/gausskernel/storage/access/transam/xact.cpp#L1819-L1844)核对 DCF 分支、普通路径的本地刷盘、远端等待条件与提交标记顺序。在[声明](https://github.com/opengauss-mirror/openGauss-server/blob/b819313c570b401168e282a20b1b1e0a68d21a95/src/include/replication/syncrep.h#L125)核对默认实参，再看提交路径传入的值。单看函数定义会漏掉这一差别。
- **谁推进状态。** 对照[发送端处理备机反馈](https://github.com/opengauss-mirror/openGauss-server/blob/b819313c570b401168e282a20b1b1e0a68d21a95/src/gausskernel/storage/replication/walsender.cpp#L3034-L3103)与[同步复制释放路径](https://github.com/opengauss-mirror/openGauss-server/blob/b819313c570b401168e282a20b1b1e0a68d21a95/src/gausskernel/storage/replication/syncrep.cpp#L692-L782)，检查发送端角色和接收、写入、刷盘、回放四种进度。用实际配置决定等待哪一种。不能从调用名推断当前分支已执行。
- **反例和验证。** 例如复现“本地已刷盘，远端写入推进，回放停滞”时，保存同一时间轴的日志、等待事件、事务和节点角色，比较不同同步级别及主备切换前后。再检查取消与唤醒交错时队列、状态与内存屏障是否一致。只有找到可重复触发的时序、对照组和修复后的复测，才确认根因。这里没有执行这一数据库实验。
- **历史陷阱。** 在历史库用合入号、实际提交号或函数名追加搜索，找到变更文件和回归路径后再回源核对。例如 [MERGE 分区更新](https://github.com/opengauss-mirror/openGauss-server/commit/a1ad12630937bdd9c7df71068319704ce2f91cac)须区分连接输出序号和属性编号，[并发触发器问题](https://github.com/opengauss-mirror/openGauss-server/commit/91e4023792a2434ea4501580b05279abaf96e7c4)还要核对行迁移及双会话先后。不同分支同名文件、同号工单或相似症状只能提供线索。见[数据库案例与各轮原始报告](db-kernel-eval.md)。

## 个人助理如何恢复中断的工作

通过支持任务记忆的 Agent 桥调用 `resume_task`，核对修订号、当前证据与顶层 `next`。需要审批的工作可用 `save_task_step` 标记为 `blocked`，仍能从 `list_active_tasks` 找到。计划改变时按 `resume_at` 重做失效步骤。即使材料未变，也可以用从 1 开始的 `replace_from` 纠正未完成任务的判断，并替换后续步骤。只在新流程与已完成路径一致时参考 `remaining_routes`。撤销用 `cancelled`，必须有当前证据和正确修订号。它停止任务接续，不会撤销真实订单。

[差旅与报销](../crates/agent-bridge/tests/daily_handoff.py)覆盖等待审批、改口、撤销、身份和旧修订号。[四周搬家](../crates/agent-bridge/tests/moving_handoff.py)检查改期后旧地点会不会再次作为下一步出现，已改道的流程会不会套用旧建议。用不同进程和合成日期模拟，未验证宿主是否能连续数周自行完成。任务状态有新取值，不宜混用旧版桥。复测命令见 [05](tasks/memory.md)。

## 源码测试复现

[15 份输入](../scripts/og_source_eval.py)共 2,938,012 字节。上游 [openGauss-server 快照](https://github.com/opengauss-mirror/openGauss-server/tree/b819313c570b401168e282a20b1b1e0a68d21a95/src)只下载源文件，不编译、不运行。输入目录不得混入预期或其他文件，按相对路径和 SHA-256 清单校验。第一次可用 `--download` 写入新目录，已有相同字节的源码时省略。

```powershell
$src = ".local/review-input/src"
$db = ".local/review-ordinary"
python -B scripts/og_source_eval.py $kb $model $src $db .local/review.json --download --index --strict
python -B scripts/og_source_eval.py $kb $model $src $db .local/review-extra.json --follow-up
python -B scripts/og_source_eval.py $kb $model $src .local/review-parts .local/review-parts.json --shards --index --strict
python -B scripts/og_source_eval.py $kb $model $src .local/review-parts .local/review-parts-extra.json --shards --follow-up
python -B scripts/verify-kernel-definitions.py --kb $kb --download
python -B scripts/verify-technical-scope.py $kb
```

评分限定前五条、零跳、本地 CPU E5 混合检索。每题全部关键行都位于对应文件的可回读原件才算“原件齐备”。“摘要齐备”还要求原行落在实际展示的字节范围内。相同字符串出现在另一个条件分支不能替代。每条记录检查对象、版本、路径、来源和原文。额外的定义题用测试向量和纯词法检索，来源隔离测试也用测试向量。两者均不计入 E5 成绩。

## 回归记录

第四轮 Release CLI `1d8141b89237` 复用了第三轮的两个索引，只改摘要选段。普通与分片均找到 10/10 题的全部原件，前五条摘要均包含全部 29/29 处关键行。对比基线，普通索引从 14/29 处原件、8/29 处摘要提升，分片从 17/29 处原件、7/29 处摘要提升。[逐题比对](measurements/og-source.json)保存了输入、题库和程序哈希，按文件和行号记录每题前五条。第四轮已见全部题目，这些数字衡量固定用例的回归表现。

最终程序另通过单标识符定位、同名来源、过期原件和 MCP 回读测试。短笔记的 15 题、企业结算及缺记录对照在第三轮完成，第四轮只调整代码块的摘录，没有重跑这些非代码场景。

本轮工作树起点 `d4bd254`。Windows x64，CPU，模型 `multilingual-e5-small@614241f6-fp32-mean-l2-window480-v1`。初始程序 `bcb4e68df526`。第三轮 Release CLI `4b7c3787af81` 重建普通和分片索引。所有题均限前五，未手动追加关键词。第二组是第一轮修复后按新函数另拟的问题，使用同一批文件，未做双盲评估。

| 题目 | 基线普通 / 分片 | 第三轮普通 / 分片 |
| --- | --- | --- |
| 第一组原件齐备 | 1/6、2/6 | 6/6、6/6 |
| 第一组摘要齐备 | 0/6、0/6 | 6/6、6/6 |
| 第一组摘要内的关键行 | 5/16、5/16 | 16/16、16/16 |
| 第二组原件齐备 | 0/4、0/4 | 4/4、4/4 |
| 第二组摘要齐备 | 0/4、0/4 | 3/4、3/4 |
| 第二组摘要内的关键行 | 3/13、2/13 | 12/13、12/13 |

第一组覆盖提交与唤醒、脏页落盘、跨页更新、内存屏障和本地与远端等待。第二组检查提示位、回滚日志、同步位置以及删除时的页锁重检。第三轮的漏点是 [heapam_visibility.cpp 第 201 行](https://github.com/opengauss-mirror/openGauss-server/blob/b819313c570b401168e282a20b1b1e0a68d21a95/src/gausskernel/storage/access/heap/heapam_visibility.cpp#L198-L204)。同一块开头就有 `SetHintBits`，用于决定是否跳过提示位写入的判断却在第 1200 字节之后。后续调整在定义名已知时优先显示远处的调用条件。

另用五个缓冲区管理源码文件验证定义定位。基线首位 3/10、前五 6/10。第三轮词法查询首位 10/10。头文件声明也能排在真正的实现之前，因此必须按具体定义行验证。语法错误节点中仅恢复类型、函数声明器和左花括号彼此相邻的签名，不猜测函数结束位置。词法查询只在候选预算内提升定义。

### 宿主验证

实际桥曾只回读原件开头，导致混合检索展示的事务提交代码无法用同一引用复核。桥 `e8abb56217e4` 对获准读取的代码块返回不超过 2000 字节的原文，搜索结果带块内偏移。用 [MCP 验证](../crates/agent-bridge/tests/kernel_evidence.py)在独立进程里读取两处提交调用，按对象与版本复核，再关闭原文权限。桥测试不连接真实用户的资料。

```powershell
$bridge = (Resolve-Path target/release/kb-agent-bridge.exe).Path
python -B crates/agent-bridge/tests/kernel_evidence.py $bridge $kb .local/review-ordinary
python -B crates/agent-bridge/tests/claim_grounding.py --bridge $bridge --kb $kb
```

差旅与报销从原版 1/5 提升到 5/5，搬家从第一轮 1/6 到 6/6。另复测了 18 步恢复、两次策略训练与两次迁移。测试中的“完成”是工具按预定顺序运行并返回符合预期的状态。真实付款、退订、派车与通知均未执行。

## 仍需验证

本轮没有解析完整编译配置、动态分派、宏展开或全部数据库源码。检索候选有限，可能有同名冲突、顺序错误、漏掉相关修复或返回无关证据。生产排障还需要多节点运行时采样、实际构建号及内核符号表。下一轮将两种根因相近的故障成对回放，分别验收能否给出可证伪假设、选出区分假设的观测、复现故障、确认修复、执行反向测试。对版本无证据、错误产品或缺日志的场景，单独记录过早下结论的次数。

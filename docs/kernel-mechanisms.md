# 从数据库现场追到运行条件

定位时先按产品、构建和配置选择路径，再按表内的状态与反例取证。源码锚点来自 PostgreSQL 17.12 的 `src/backend` 和 openGauss `b819313c` 的 `src/gausskernel`。下表按文件名和物理行号标记，省略目录。它们是可回查的源码假设，Linux 实测版本另见[全仓报告](kernel-full.md)。本页只适合单独导入历史知识库。

## 状态、边界与反例

| 机制 | 必须追踪的状态 | PostgreSQL | openGauss | 用什么区分 |
| --- | --- | --- | --- | --- |
| MVCC | 堆元组版本、创建和删除事务、快照可见范围、命令顺序 | HeapTupleSatisfiesMVCC `heapam_visibility.c:960` | HeapTupleSatisfiesMVCC `heapam_visibility.cpp:1040` | 同一事务重复读与新事务读作对照。可见性判断与并发更新是否允许继续分开检查。堆表证据不能外推到 Ustore。 |
| WAL | 记录插入返回的结束 LSN、本地写入及持久化位置、恢复重放位置 | XLogInsertRecord `xlog.c:748`，XLogFlush `xlog.c:2775`，StartupXLOG `xlog.c:5379` | XLogInsertRecord `xlog.cpp:1408`，XLogWaitFlush `xlog.cpp:3517`，StartupXLOG `xlog.cpp:9689` | 写入完成和刷盘完成分开采样。在检查点后写入，立即停机重启，核对 redo 起点、终点、已提交和未提交行。 |
| 检查点 | 请求、写脏页、同步、检查点记录与恢复起点 | RequestCheckpoint `checkpointer.c:947`，CreateCheckPoint `xlog.c:6856`，CheckPointBuffers `xlog.c:7524` | RequestCheckpoint `checkpointer.cpp:1046`，CreateCheckPoint `xlog.cpp:12970`，CheckPointBuffers `xlog.cpp:13651` | 区分请求发出和完成，额外核对 openGauss 的 doFullCheckpoint。单次 CHECKPOINT 成功无法证明后续每次提交都已落盘。 |
| 锁管理 | 请求的资源和模式、持有者、等待边、唤醒或中断原因 | LockAcquireExtended `lock.c:780`，ProcSleep `proc.c:1107` | LockAcquireExtended `lock.cpp:575`，ProcSleep `proc.cpp:2173` | 只保留单向等待，再构造环路。p01 锁超时和 p18 NOWAIT 都可报 55P03。p02 是语句预算耗尽，p09 才是实测死锁。 |
| 事务提交 | 是否产生 WAL、是否强制同步、本地与远端确认、事务状态和活动事务表 | RecordTransactionCommit `xact.c:1305`，ProcArrayEndTransaction `xact.c:2356` | RecordTransactionCommit `xact.cpp:1464`，ProcArrayEndTransaction `xact.cpp:3076` | 读只读事务、普通写入和强制同步分支。客户端超时后用业务唯一键和另一会话的快照验证结果，不能凭连接中断推断已回滚。 |
| 主备复制 | 等待目标、备端写入、刷盘、应用进度、主端回复处理和等待者释放 | SyncRepWaitForLSN `syncrep.c:148`，SyncRepReleaseWaiters `walsender.c:2550` | SyncRepWaitForLSN `syncrep.cpp:241`，SyncRepReleaseWaiters `walsender.cpp:3101` | 将发送、确认、可读和角色切换分开验证。切换后在新主写入，在原主读回。只有连接存在或延迟为零不足以证明能接管。 |

## 同名路径中的顺序差异

PostgreSQL 17.12 在 `xact.c` 的同步写分支中先调用 XLogFlush（1492），按条件更新事务树（1498），再进入可能的同步复制等待（1547）。另有异步位置登记（1513）。读者还要检查活动事务表和快照，单看提交标志不能判定所有读者已经可见。

openGauss 快照在 `xact.cpp` 的普通非 DCF 同步分支中，先调用 XLogWaitFlush（1823），写入 WAL 且高于本地刷盘级别时走 SyncRepWaitForLSN（1836），随后按 markXidCommitted 调用 TransactionIdCommitTree（1844）。另有 DCF 等待路径。比较提交延迟时需记下同步级别、复制模式和等待时持有的锁。

## 两个容易混淆的 40001

p03 在可重复读快照建立后让另一会话更新并提交，再更新同一行，报错点是 ExecUpdate。p04 让两个可串行化事务先读同一集合再分别写不同的行，报错点是 OnConflict_CheckForSerializationFailure。后者需要检查读写依赖和事务结束顺序。只凭 SQLSTATE 无法区分，两题都存在相同文案的多个抛错点。用服务端函数、行号和事务时序复核。

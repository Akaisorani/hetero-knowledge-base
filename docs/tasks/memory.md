# 05　记忆、主动维护与长期任务

[协作索引](../workstreams.md) · 已用模拟差旅、报销及家庭搬家验证跨进程交接、纠错、撤销和策略复用。**下一步用真实宿主和未见任务测长期效果**，对照误用旧事实、重复操作、完成率和耗时。

## 当前实现与设计

- [捕获](../../crates/agent-bridge/src/capture.rs) 和 [记忆存储](../../crates/agent-bridge/src/memory.rs) 管理个人偏好、事实、任务记录、版本和反馈。宿主事件自动记录与手动保存的授权不同。界面弱化项目概念，底层身份、来源与目录边界仍需保留。
- [主题与整理](../../crates/agent-bridge/src/memory/) 结合词项、证据关联和向量提出候选。可按设置用模型整理，接受前验证成员、出处与授权。配置模型后的默认行为及关闭方式见[记忆整理](../memory-organization.md)。派生主题需要能回到当前原文，不能覆盖私有原始记录。
- [任务接续](../../crates/agent-bridge/src/backend/tasks.rs) 提供 `save_task_step`、`list_active_tasks`、`resume_task` 和 `forget_task`。写入带修订号，恢复逐条核对证据，仅复用连续有效步骤。失败或证据变化需要重新检查。可迁移的是成功步骤的顺序，新任务需重新求证结论。
- `active` 和 `blocked` 共享 128 个未完成名额，均需写 next。列表只给元数据。恢复时清空已过时的步骤 next，以顶层 next 为准。阻塞时须先复核等待事项。原件未变但判断错误时，未完成任务可用 replace_from 从指定步骤开始重做，后续记录一并替换。证据失效时仍须从 resume_at 重做。策略忽略阻塞步骤，仅在已完成路径匹配且还有后续时给出 routes 和 remaining_routes。
- 仅在确认撤销时给未完成任务写 `cancelled`，仍需当前证据和匹配的修订号。此操作停止接续，不会代为退订、撤单或删历史。旧步骤不再返回，撤销证据失效也不恢复旧行动。最近的撤销和失败会阻止旧策略迁移。取消记录仍适用 200 条已结束记录的保留上限。旧版桥不识别新状态，避免混用。
- [关系记忆视图](../../crates/core/src/unified/memory.rs) 服务于结构化查询与反馈。[主动维护](../../crates/core/src/proactive.rs) 与桌面调度有独立的资源和授权约束。SQL 执行耗时反馈由 [04](query.md) 维护，不能作为个人事实。

## 依赖与交付

从 [02](ingestion.md) 获取可回读证据，从 [插件](plugins.md) 和 [连接](remote.md) 获取身份、来源与授权。向 [03](retrieval.md) 提供可见记忆及出处，向 [06](desktop.md) 提供主题成员、维护进度和失败状态。整理请求发出与返回时都要检查权限。新会话的代码交接以仓库任务卡为准，不依赖某个用户的个人记忆。

## 已知问题与待办

1. 脚本能证明恢复和复用流程运行，不能证明长期使用提升真实交付率。按时间留出对照关闭记忆、仅召回和完整整理，比较完成率、误用旧事实率、重做步骤、耗时及模型成本。
2. 成功由宿主报告，引用存在不保证结论正确。补测部分成功、错误成功信号、反向偏好、连续失败与改名。多人知识提炼检查私密内容、来源授权及撤销传播，公共候选与个人记录分开。
3. 任务摘要落在本地数据库，避免写入凭据与会话全文。检查删除、备份恢复及授权变化后的主题与向量失效。涉及跨设备清除要分别核对各副本。

### 2026-12-23　手机资料的当前事实由 08 和 05 分层处理

[08 手机 APP](mobile.md) 在 0.7.4 实现同一手机上已确认上传版本的关联、显式日程取消和问历史时回看旧版。05 与 [06B](remote.md) 仍负责跨设备的修订语义、迟到写入、历史和通用记忆整理。换设备、清除本机映射或旧记录缺失关联时，服务端仍可能召回旧事实。以下隔离复现对服务端仍有效。

#### 2026-12-22 原观察记录

08 的 Android 0.7.0 已冻结，本项留作实用验证，不改当前接口。已有[自动整理与去重](../memory-organization.md)、显式替代、历史和过期过滤。需核对的是同一手机来源多次上传后，[06B 个人库](../../integrations/link/cloud_host.py)能否区分当前状态与历史。[手机同步](../../apps/android/src/PhoneStore.java)按版本生成云端记录 ID，[写入](../../apps/android/src/Client.java)使用 `expected_revision=0`，没有传递前后版本关系。

- 隔离复现使用 [RemoteHost](../../integrations/link/test_cloud_host.py) 的临时个人库，以三个不同 ID 写入同名会议的周五安排、改到周一和取消。按会议名调用 `recall_memories`，三条均返回，未标记替代关系。只验证召回，未测试模型是否会答错。
- 实用验证时记录是否出现旧时间误用。若需要修复，由 05 与 [06B](remote.md)、[08](mobile.md) 核对稳定来源标识、修订和取消语义。问当前安排应明确已取消，问历史仍能核对原始变更。不同会议同名、离线旧版迟到、撤权时不能误合并或恢复失效事实。缺乏可靠关联时保留分歧，不凭相似度或上传顺序覆盖原文。

## 验收标准与证据

- [长任务与内核复测](../kernel-impact.md)使用 Release CLI `faec65bdd940` 和桥 `0b4a6e1126de`，差旅 5/5、搬家 6/6、18 步恢复、两次训练及两次迁移通过。模拟日期与人工指定的工具序列不能验证真实宿主的自主决策。

- 并发写入产生可处理的版本冲突。中间步骤证据变化后只复用此前有效步骤。不同身份、来源或库无交叉读取。停用记忆后不继续自动读写。
- 无效引文、恶意整理建议和模型返回前的撤权均不能产生有效写入。删除后索引、图谱与恢复路径均不可再取回该记录。
- [差旅交接专测](../../crates/agent-bridge/tests/daily_handoff.py) 每次工具调用都重开桥进程，模拟业务日期，只导入 inputs。1.8.3 桥 3e87821a7ced 为 1/5，候选 debug 为 5/5，覆盖越权和旧写入、审批阻塞与原件变化、同证据更正、报销撤销、策略迁移。旧记录读取及 128/200 容量边界单测 2/2。按宿主指定步骤验证，未测自主规划或真实时间跨度。
- [搬家专测](../../crates/agent-bridge/tests/moving_handoff.py) 模拟四周，0866a44 为 1/6，二轮 debug 为 6/6。搬家入口从 5 号门改到 7 号门后，旧步骤仍带旧的派车建议。另有水电线上办理路径被推荐给须先现场勘查的宽带申请。回归覆盖改期、已结束任务、策略分歧、剩余步骤和训练原件失效。
- 新增同前缀但后续流程改变的用例。1.8.4 发布桥为 7/8，新流程首次要求现场核查后，两个旧成功流程仍触发旧建议。现在在最近六个已结束任务中按时间检查，要求最近两个证据有效且匹配当前进度的成功流程一致且还有后续，否则暂不迁移。失败或撤销仍阻止复用。debug 桥配 1.8.4 发布 CLI 的跨进程搬家 8/8、差旅 5/5、18 步恢复通过。覆盖全流程切换后的第二次确认，未测自主规划。
- `fb70c49` 记录的复测中，已有 release 程序通过以下五项。包含 18 步恢复、两次训练后的两次迁移、替换及备份删除标记、撤权和跨批次语义候选。142 条记录的三组跨语言候选从 0/3 变为 3/3，使用本地 E5 和模拟模型，仅证明该样例。

```powershell
cargo test -p kb-agent-bridge --locked --offline --lib backend::tasks::tests
python -B crates/agent-bridge/tests/daily_handoff.py $bridge $kb
python -B crates/agent-bridge/tests/moving_handoff.py $bridge $kb
python -B crates/agent-bridge/tests/long_task.py $bridge $kb
python -B crates/agent-bridge/tests/task_transfer.py $bridge $kb
python -B crates/agent-bridge/tests/memory_lifecycle.py --kb $kb --bridge $bridge
python -B scripts/verify-memory-curation.py
python -B scripts/verify-semantic-batches.py
```

详见[长期任务验收](../long-task-validation.md)及[宿主自动沉淀](../automatic-agent-memory.md)。

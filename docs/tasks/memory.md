# 05　记忆、主动维护与长期任务

[协作索引](../workstreams.md) · **下一步用未见过的任务族测策略复用**。让同一任务先成功两次，再改变原文、身份或权限，检查旧结论能否被阻断。

## 当前实现与设计

- [捕获](../../crates/agent-bridge/src/capture.rs) 和 [记忆存储](../../crates/agent-bridge/src/memory.rs) 管理个人偏好、事实、任务记录、版本和反馈。宿主事件自动记录与手动保存的授权不同。界面弱化项目概念，底层身份、来源与目录边界仍需保留。
- [主题与整理](../../crates/agent-bridge/src/memory/) 结合词项、证据关联和向量提出候选。可按设置用模型整理，接受前验证成员、出处与授权。配置模型后的默认行为及关闭方式见[记忆整理](../memory-organization.md)。派生主题需要能回到当前原文，不能覆盖私有原始记录。
- [任务接续](../../crates/agent-bridge/src/backend/tasks.rs) 提供 `save_task_step`、`list_active_tasks`、`resume_task` 和 `forget_task`。写入带修订号，恢复逐条核对证据，仅复用连续有效步骤。失败或证据变化需要重新检查。可迁移的是成功步骤的顺序，新任务需重新求证结论。
- [关系记忆视图](../../crates/core/src/unified/memory.rs) 服务于结构化查询与反馈。[主动维护](../../crates/core/src/proactive.rs) 与桌面调度有独立的资源和授权约束。SQL 执行耗时反馈由 [04](query.md) 维护，不能作为个人事实。

## 依赖与交付

从 [02](ingestion.md) 获取可回读证据，从 [插件](plugins.md) 和 [连接](remote.md) 获取身份、来源与授权。向 [03](retrieval.md) 提供可见记忆及出处，向 [06](desktop.md) 提供主题成员、维护进度和失败状态。整理请求发出与返回时都要检查权限。新会话的代码交接以仓库任务卡为准，不依赖某个用户的个人记忆。

## 已知问题与待办

1. 脚本能证明恢复和复用流程运行，不能证明长期使用提升真实交付率。按时间留出对照关闭记忆、仅召回和完整整理，比较完成率、误用旧事实率、重做步骤、耗时及模型成本。
2. 成功由宿主报告，引用存在不保证结论正确。补测部分成功、错误成功信号、反向偏好、连续失败与改名。多人知识提炼检查私密内容、来源授权及撤销传播，公共候选与个人记录分开。
3. 任务摘要落在本地数据库，避免写入凭据与会话全文。检查删除、备份恢复及授权变化后的主题与向量失效。涉及跨设备清除要分别核对各副本。

## 验收标准与证据

- 并发写入产生可处理的版本冲突。中间步骤证据变化后只复用此前有效步骤。不同身份、来源或库无交叉读取。停用记忆后不继续自动读写。
- 无效引文、恶意整理建议和模型返回前的撤权均不能产生有效写入。删除后索引、图谱与恢复路径均不可再取回该记录。
- 本轮已有 release 程序通过以下五项。包含 18 步恢复、两次训练后的两次迁移、替换及备份删除标记、撤权和跨批次语义候选。142 条记录的三组跨语言候选从 0/3 变为 3/3，使用本地 E5 和模拟模型，仅证明该样例。

```powershell
python -B crates/agent-bridge/tests/long_task.py $bridge $kb
python -B crates/agent-bridge/tests/task_transfer.py $bridge $kb
python -B crates/agent-bridge/tests/memory_lifecycle.py --kb $kb --bridge $bridge
python -B scripts/verify-memory-curation.py
python -B scripts/verify-semantic-batches.py
```

详见[长期任务验收](../long-task-validation.md)及[宿主自动沉淀](../automatic-agent-memory.md)。
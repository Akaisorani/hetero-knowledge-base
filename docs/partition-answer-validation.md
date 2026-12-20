# 真实模型跨分片回答验收

测试使用本机优化构建，通过已配置的 DeepSeek 服务请求 `deepseek-flash`。请求只包含本脚本生成的合成资料及问题。先用 9 份文档的 11 个问题调试和复测，再以另一批 7 份新文档做 4 个留出问题。每份文档单独分片，更新一份后再检索。采用词法检索、关闭图扩展，使用测试向量建立索引。结果反映这一条链路，不评估真实大规模混合召回能力。

首轮扩展到 11 题时，第 8 题的两个目标都已进入模型输入，但只答出了其中一项。现在要求模型按问题拆分答案，核对指定版本原文。对于模型明确指出且能在用户问题中精确定位的缺项，在已有部分答案时至多再核对一次已有证据，保留已通过的部分。整个遗漏且模型未标记的子项仍可能漏答。

优化构建本次运行共得到 35 条有依据的结论，36 条引文可在正确版本原文中逐字定位。逐条对照合成事实，35 条结论均有原文支持，4 项未知信息未编造。3 题使用额外复核。单题耗时中位数 0.97 秒，包含检索、请求和原文回读，未计入建库。模型调用有随机性，第 8 题最终在第一轮已回答，不能将其改善单独归因于再次核对。

评判时允许同一条陈述包含多个事实，要求每个值和所属主体都能从引文或同一段原文核对。用例标题下列出的是具体运行的模型输出，逐字引文标明文档与版本。

## 回归

### 1. 星港网关生产环境和测试环境的重试上限各是多少，各由谁负责？

- 星港网关生产环境的重试上限是 3 次，负责人是沈星。
  - spec.md v2　星港网关的生产重试上限是 3 次，旧版的 6 次已废止。负责人是沈星。
- 星港网关测试环境允许重试 9 次，负责人是杜海。
  - stage.md v1　星港网关的测试环境允许重试 9 次，仅限测试。负责人是杜海。

### 2. 星港网关超时测试通过和失败各几项，失败原因和发布回退条件是什么？

- 超时测试通过 48 项、失败 2 项。
  - qa.md v1　星港网关的验收：超时测试通过 48 项、失败 2 项。
- 失败原因是代理断连。
  - qa.md v1　星港网关的验收：超时测试通过 48 项、失败 2 项。失败原因是代理断连。
- 若错误率超过 2%，立即回退到 R7。
  - release.md v1　星港网关发布窗口在周五 22:00。若错误率超过 2%，立即回退到 R7。

### 3. 星港网关什么时候发布、回退到哪个版本？故障演练启用了什么策略？

- 星港网关的发布窗口在周五 22:00。
  - release.md v1　星港网关发布窗口在周五 22:00。
- 若错误率超过 2%，立即回退到 R7。
  - release.md v1　星港网关发布窗口在周五 22:00。若错误率超过 2%，立即回退到 R7。
- 星港网关故障演练中，隔离策略已启用。
  - design.md v1　星港网关故障演练中，隔离策略已启用。

### 4. For the ORCHID audit give current active counts separately for East and West, excluding retired and pending units.

- East has 19 active gateways.
  - east.md v1　ORCHID audit: East has 19 active gateways. Five were retired and are not included.
- West has 14 active gateways.
  - west.md v1　ORCHID audit: West has 14 active gateways. Four additional units are pending.

### 5. 星港网关生产重试上限是多少？星港网关预算是多少？

- 星港网关的生产重试上限是 3 次（旧版的 6 次已废止）。
  - spec.md v2　星港网关的生产重试上限是 3 次，旧版的 6 次已废止。
- 缺少依据，保留未答项「星港网关预算是多少？」

### 6. 星港网关有几名财务审批人？

- 缺少依据，保留未答项「星港网关有几名财务审批人？」

### 7. 星港网关和海港网关各自的生产重试次数和负责人？星港网关失败原因是什么？

- 星港网关的生产重试上限是 3 次。
  - spec.md v2　星港网关的生产重试上限是 3 次，旧版的 6 次已废止。
- 星港网关的负责人是沈星。
  - spec.md v2　星港网关的生产重试上限是 3 次，旧版的 6 次已废止。负责人是沈星。
- 海港网关的生产重试上限为 12 次。
  - other.md v1　海港网关的生产重试上限为 12 次。
- 海港网关的负责人是顾川。
  - other.md v1　海港网关的生产重试上限为 12 次。负责人是顾川。
- 星港网关的失败原因是代理断连。
  - qa.md v1　星港网关的验收：超时测试通过 48 项、失败 2 项。失败原因是代理断连。

### 8. 海港网关的经费和星港网关的发布时间分别是什么？不要混淆项目。

- 海港网关预算为 80 万元。
  - other.md v1　海港网关预算为 80 万元。
- 星港网关发布窗口在周五 22:00。
  - release.md v1　星港网关发布窗口在周五 22:00。

### 9. 星港网关的生产配置中 6 次重试现在还有效吗？测试现场超时失败多少项？

- 无效，已废止。
  - spec.md v2　星港网关的生产重试上限是 3 次，旧版的 6 次已废止。
- 失败 2 项。
  - qa.md v1　星港网关的验收：超时测试通过 48 项、失败 2 项。

### 10. Which ORCHID location has four pending units and how many units were retired in East?

- West has four additional units pending.
  - west.md v1　ORCHID audit: West has 14 active gateways. Four additional units are pending.
- Five units were retired in East.
  - east.md v1　ORCHID audit: East has 19 active gateways. Five were retired and are not included.

### 11. 星港网关演练的隔离策略是否已启用？谁是星港网关的财务总监？

- 是，星港网关故障演练中隔离策略已启用。
  - design.md v1　星港网关故障演练中，隔离策略已启用。
- 缺少依据，保留未答项「谁是星港网关的财务总监？」

## 留出

### 1. 青岚车间的现行冷却阈值、备用泵编号和周三峰值温度各是什么？

- 青岚车间的现行冷却阈值为 38 摄氏度。
  - spec.md v2　青岚车间的现行冷却阈值为 38 摄氏度，早期草稿的 42 摄氏度已经取消。
- 青岚车间的备用泵编号为 B2。
  - manual.md v1　青岚车间若触发冷却报警，应切换至备用泵 B2。
- 青岚车间的周三峰值温度为 39 摄氏度。
  - record.md v1　青岚车间的周三记录显示峰值温度是 39 摄氏度，备用泵 B2 实际运行了 17 分钟。

### 2. 对比青蓝车间和青岚车间的冷却阈值，列出各自的备用泵编号。

- 青蓝车间的冷却阈值为 35 摄氏度。
  - nearby.md v1　青蓝车间的冷却阈值为 35 摄氏度，备用泵编号为 C9。
- 青岚车间的现行冷却阈值为 38 摄氏度。
  - spec.md v2　青岚车间的现行冷却阈值为 38 摄氏度，早期草稿的 42 摄氏度已经取消。
- 对比结果为：青蓝车间 35 摄氏度，低于青岚车间现行阈值 38 摄氏度。
  - nearby.md v1　青蓝车间的冷却阈值为 35 摄氏度，备用泵编号为 C9。
  - spec.md v2　青岚车间的现行冷却阈值为 38 摄氏度，早期草稿的 42 摄氏度已经取消。
- 青蓝车间的备用泵编号为 C9。
  - nearby.md v1　青蓝车间的冷却阈值为 35 摄氏度，备用泵编号为 C9。
- 青岚车间触发冷却报警时应切换至备用泵 B2。
  - manual.md v1　青岚车间若触发冷却报警，应切换至备用泵 B2。

### 3. 青岚车间的周三记录里，备用泵实际运行多久？青岚车间采购报价是多少？

- 备用泵 B2 实际运行了 17 分钟。
  - record.md v1　青岚车间的周三记录显示峰值温度是 39 摄氏度，备用泵 B2 实际运行了 17 分钟。
- 缺少依据，保留未答项「青岚车间采购报价是多少？」

### 4. For the Amber migration, list the UTC read-only window, rollback owner and approver.

- The Amber migration has a read-only window from 07:15 to 07:45 UTC.
  - one.md v1　The Amber migration has a read-only window from 07:15 to 07:45 UTC.
- The Amber migration rollback owner is Noor.
  - two.md v1　The Amber migration rollback owner is Noor.
- The rollback command must be approved by Lin.
  - two.md v1　The Amber migration rollback owner is Noor. The rollback command must be approved by Lin.

## 复现

需要可用的模型账号，运行以下两组会产生 API 费用。将环境变量指向用户自己的密钥文件。

```powershell
python apps/desktop/tests/live_partition_answer.py target/release/kb.exe --key $env:KB_TEST_KEY_FILE
python apps/desktop/tests/live_partition_answer.py target/release/kb.exe --key $env:KB_TEST_KEY_FILE --fresh
```

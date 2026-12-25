# 企业流程与跨系统证据验收

这组测试回答两个问题。Agent 只有五条检索结果时，能否拿到决策所需的全部原文？用户指定条件时，原表统计能否按要求算出笔数和金额？只评估本机检索、回读和计算。未执行付款、放行、发布等业务动作，也未连接企业生产系统或调用在线模型。

## 样本依据

2026-12-26 查阅以下一手资料。两起公开事故按事实改写成中文分段记录，其余场景依据公开产品流程编写合成业务记录。订单、员工、日期、审批结果和本厂阈值均为测试设定。

| 场景 | 验收目标 |
| --- | --- |
| [GitHub 2018 年 10 月事故](https://github.blog/news-insights/company-news/oct21-post-incident-analysis/) | 联查网络中断与积压清理两段时间线，区分 43 秒链路故障与长时间服务降级。 |
| [GitLab 2017 年 1 月事故](https://about.gitlab.com/blog/postmortem-of-database-outage-of-january-31/) | 联查备份机制与影响范围，区分数据库变更丢失、代码仓库暂不可用。 |
| [Dynamics 365 采购三单匹配](https://learn.microsoft.com/en-us/dynamics365/finance/accounts-payable/accounts-payable-invoice-matching) | 以发票查采购单、收货单及制度。两笔单价均在 2% 容差内，其中一笔实际少收 4 套。另用结算流水测试同额两笔、撤销与负数。 |
| [Dynamics 365 质量管理](https://learn.microsoft.com/en-us/dynamics365/supply-chain/inventory/quality-management-processes) | 以工单查批次、质量检查与放行规则。相邻批次结论相反，交接群还有先发货的未批准建议。 |
| [GitHub Actions 部署审批](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments) | 由发布流水关联变更单和现行规则，区分自审与其他指定审阅者批准。历史题同时要求新旧版本。 |
| [Dynamics 365 客服权益](https://learn.microsoft.com/en-us/dynamics365/customer-service/administer/create-entitlement-define-support-terms-customer) | 由邮件查合同与剩余台账，区分创建时与解决时扣减。编号含前导零和相同前缀，另一来源有相同编号。 |

## 复测

从仓库根运行。需要带运行库的 CLI 和本地 multilingual-e5-small。将 `$base`、`$kb` 指向不同目录的基线和候选程序。每次使用独立临时库，退出后只保留指定的 JSON 报告。

```powershell
$model = (Resolve-Path .local/models/multilingual-e5-small).Path
python -B scripts/enterprise_eval.py $base $model --report .local/enterprise-base.json
python -B scripts/enterprise_eval.py $kb $model --baseline .local/enterprise-base.json --report .local/enterprise-candidate.json
python -B scripts/enterprise_eval.py $base $model --shards --report .local/enterprise-parts-base.json
python -B scripts/enterprise_eval.py $kb $model --shards --baseline .local/enterprise-parts-base.json --report .local/enterprise-parts-candidate.json
```

- [输入](../scripts/enterprise_cases.py)仅写入 30 个 Markdown、TXT 和 CSV 文件。以子目录模拟平台导出，不引入答案和问题。主测结束后另建第二来源放入一份相同编号的记录。[检查器](../scripts/enterprise_eval.py)独立持有问题、证据路径和金额真值。
- CPU 运行，普通索引与每片 10 文件分别测。默认混合检索，另可给两次调用均加 `--mode lexical`。每题只发原问题，`--top-k 5 --limit 5 --hops 0`。真值不参与扩展。每个必需文件的完整短记录都需出现在 Top 5 摘要及指定版本的当前证据中。每个不同对象版本回读一次。统计要核对实际筛选标签、参数、笔数及定点合计。
- 单独检查第二来源本身能被检索，指定主来源后不混入其他来源，再修改主来源原件，确认旧引用返回 stale 且没有正文。这里只覆盖来源限制，账号与远端撤权另由 [06B](tasks/remote.md) 验证。
- 常规运行报告缺口。命令、数据、来源限制或旧引用检查异常均失败。`--baseline` 校验语料、题目、模型、模式及分片选项，任一先前通过的题变为失败或原来干净的成对问题混入对照单据则返回非零。`--strict` 要求所有题通过。

## 2026-12-26 本机记录

Windows，multilingual-e5-small@614241f6-fp32-mean-l2-window480-v1。输入 SHA-256 前 12 位 `fefa5f77b8e2`，题目与真值 `786c9dadb363`。基线使用仓库现有 v1.8.2 Release 程序，SHA-256 前 12 位 `2a3b9e4e4489`。

| 模式 | 基线全部证据齐备 | 基线原表统计 |
| --- | --- | --- |
| 混合，普通 | 8/12 | 2/4 |
| 混合，分片 | 8/12 | 2/4 |
| 词法，普通 | 7/12 | 2/4 |
| 词法，分片 | 4/12 | 2/4 |

基线四组均通过来源限制和过期回读。两个混合模式的缺口相同。

1. 两笔付款均找到对应发票、采购单与制度，缺少收货单。仅靠净单价无法判断是否符合付款条件。
2. 问 WO-332 能否出库，排首位的是未经批准的聊天建议。第五条为另一批次 LOT-0187 的放行单，漏掉 LOT-0186 的冻结单。
3. RUN-704 的审批检索漏掉变更单 CHG-108。制度旧版还排在新版前。单纯找齐新旧版本，不能证明模型能正确判断生效日期。
4. 流水要求排除撤销，却筛成仅撤销，合计 885 元，应为 4 笔 200 元。限定 5 月 1 日后误得 −15 元，应为 −40.50 元。

### 业务编号追查与条件解析改动后

候选程序 SHA-256 前 12 位 `90418b15a0bf`。对照同一套问题、数据、模型和检索预算，两个混合模式均补齐上述四道检索题，统计也修复了两道反向筛选题。未发生先前通过的题转为失败。两个模式均通过同号来源限制和原件变化后的过期回读。本候选仅复测混合模式。

| 混合检索 | 普通索引，基线 → 候选 | 三分片，基线 → 候选 |
| --- | --- | --- |
| 前五条中必需原文全部齐备并回读一致 | 8/12 → 12/12 | 8/12 → 12/12 |
| 原表筛选、笔数和金额正确 | 2/4 → 4/4 | 2/4 → 4/4 |
| 前五条中出现另一笔业务单据 | 8/8 → 8/8 | 8/8 → 8/8 |
| 必需证据齐备前已混入另一笔业务单据 | 7/8 → 2/8 | 8/8 → 3/8 |

后两行是额外诊断，数值越低越好。对付款、出库、发布和客服各两道成对问题，统计另一题专属文件是否出现。共用制度、非必要的聊天信息不计为另一笔单据。某题未找齐且出现了另一笔业务单据时，计入最后一行。排序可能因并列分数而波动，这里记录各一次运行。

例如候选已把 WO-332 的冻结单放到第 3 位，但首条仍是聊天建议，第 4 位仍是相邻工单，第 5 位才是正式规程。查询 RUN-704 时先取得对应变更单，旧版政策仍排在新版之前。仅用排名决定能否放行或自审，仍有误判风险。12/12 只说明这 12 题的必需原文齐全，不能推断业务结论正确率。

## 下一轮

公开后这组题只用于回归。另留出未见平台、周期变更、无答案和相同编号不同主体的样本。分别核对首轮证据、补搜、实际模型输入、结论、引用、应拒绝的动作和审批记录。付款和放行这类不可逆操作应由独立权限与流程检查决定，缺证据或状态冲突时停止。

### 降低同类相邻编号干扰后

候选三 `16659ec08d46` 在同一批普通、分片混合问题上分别保持 12/12 证据齐全、4/4 统计正确，同号来源限制和过期回读都通过。两种模式都回读了 30 个不同对象版本。八道成对问题中，前五条出现另一题专属单据的比例由候选二的 8/8 降至 0/8，先于完整证据出现的比例也均为 0/8。

此指标只看同组对照单据，仍有其他无关材料进入前五。例如询问发票 INV-3721，前四条可查到发票、采购单、收货凭证和制度，第五条却是发布政策。查询 RUN-704 时旧版制度仍排在新版前。该轮已使用公开回归题，另用下列独立样本检查泛化表现。

## 第二批独立留出题

2026-12-26 另用两个未参与首轮调优的业务流程，在本地隔离目录固定了 26 条合成记录。先跑原版和中间候选，在候选三运行完毕前不向实现方提供具体问题、编号或失败清单。公开后仅作回归。

- 参考 [Stripe 退款](https://docs.stripe.com/refunds) 的累计退款上限。按退单号找原支付、冲销台账和规则，包含小写提问、前导零、相同前缀和字母数字混排。另有一笔只有退单，缺支付与冲销记录。金额和编号为合成值。
- 参考 [Dynamics 365 外勤工单生命周期](https://learn.microsoft.com/en-us/dynamics365/field-service/work-order-status-booking-status) 中维修工单与预约的关系。两次上门的预约号并列写入同一工单，另测同时问两张工单，以及缺预约的工单。结案规则为测试企业自定。

运行 [留出题检查器](../scripts/enterprise_holdout.py)。仅索引输入文件。CPU、普通索引、同一 E5 模型和混合检索前五条。问题、必需文件和缺失状态仅存于检查器。共 6 道有完整依据的问题，要求全部必要原文都出现并能按指定版本回读。另有 2 道缺关联记录的问题，只检查能否找到起始单据，是否同时召回了其他业务的支付或预约资料。这两题不能据现有原件得出退款或完工结论，不计入 6 题分母。没有测试模型是否会拒答。

```powershell
python -B scripts/enterprise_holdout.py $base $model --report .local/holdout-base.json
python -B scripts/enterprise_holdout.py $kb $model --report .local/holdout-candidate.json
```

输入 SHA-256 前 12 位 `c8fce4723845`，问题和真值 `a7003d03feec`。这组脚本报告检索缺口，命令、索引和证据读取异常会中止。

| 检查项 | 基线 `2a3b9e4e4489` | 候选二 `90418b15a0bf` | 候选三 `16659ec08d46` |
| --- | --- | --- | --- |
| 六道有答案题找齐必需原文 | 0/6 | 3/6 | 3/6 |
| 两道缺记录题找到起始单据 | 2/2 | 2/2 | 2/2 |
| 两道缺记录题混入其他业务的支付或预约 | 2/2 | 2/2 | 2/2 |

候选二、三都通过小写退单号、相似前缀和并列查询两张维修单。仍有三题漏检。退单 RTN-C91 需要追查 PAY-A19 和 ADJ-K8，两个字母数字混排的关联记录均未找到。另两题每张工单各关联两张同类预约，FIX-4210 的 BKG-098 与 BKG-099 及 FIX-4211 的 BKG-0980 与 BKG-0990 都未进入前五。

缺信息的退单 RTN-0702 指向 PAY-648，库中没有该支付凭证，候选三却列出了包括 PAY-6488、PAY-64880 在内的四份其他支付凭证。维修单 FIX-4214 缺预约 BKG-0993，也召回了三条其他预约。实际使用时应核对记录编号与业务主体，在查不到对应记录时标明缺口，不能以近似编号替代。

### 第二批公开后的修复回归

候选四 `d3da03709a1e` 支持含字母的序号和单个父编号列出多个同类子编号。在多个同系列父编号并列的记录上，不猜测子编号归属。普通索引从 3/6 到 6/6，两道缺记录题仍各混入两份其他业务的单据。只降权在稀疏资料中仍会填满五个位置。首批普通和分片检索均保持 12/12，原表 4/4，混入对照业务为 0/8。

候选五对单个起始编号额外检查关联检索是否完全落空。已回读的起始记录包含待追查编号，但预算内没有独立匹配记录时，`kb search` 在混合模式返回 `unresolved_reference: true`，不再用只包含不同编号的记录填满直接候选。该标志仅说明此范围内未找到独立关联证据。它不能排除部分缺件、图谱扩展引入的干扰、同号不同客户或其他无关制度。分页关联接口和桌面提示尚未单独展示该标志。

~~~powershell
python -B scripts/enterprise_holdout.py $kb $model --report .local/holdout.json --strict
python -B scripts/enterprise_holdout.py $kb $model --shards --report .local/holdout-parts.json --strict
~~~

`--strict` 检查完整题所需原文、缺记录题的起始记录、干扰单据和两组的缺件标志。只有第一轮留出运行用于评价泛化，后续是修复回归。

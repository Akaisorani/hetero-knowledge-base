# Agent 逐条引用与过程记忆验收

## 逐条引用流程

支持 MCP Sampling 的宿主可用 `run_host_agent` 的 `answer` 任务。Agent 先拟定原子结论，也可传入 `draft_claims` 验证现有结论。宿主模型为每条结论选引句。知识库按对象、版本、权限和原文重读，恢复可唯一定位的换行并保留原始字节。另一次模型调用只看该结论及绑定的引句和有效时点，检查上下文、条件分支和时间是否真的对得上。

缺引用、只有全局引用、引句无效或语义复核未过的项才进入补搜。一次任务最多三条定向查询，结果仍需核对。仍不足的项以 `status: uncertain` 和 `unverified_statement` 返回。结果中的 `supported` 来自模型语义复核和原文核验，适用当前授权材料。

没有 Sampling 的宿主可调用 `check_claim_citations`，传入 `claims: [{id, statement, evidence: [{object_id, file_version, quote}], gap_query}]` 和可选的 `follow_up: true`。它返回可核对引句和补搜候选。宿主模型需自行判断整条结论是否由所引原文支持。`quotes_verified` 只表示出处和原文已核对。 [宿主接入说明](agent-integrations.md)

## 验收数据

复用上一轮 9 个值正确但未逐条绑定原文的结论，包括 RelaySync 的确认边界、去重键、测试名和门禁，BeaconCache 的时钟、测试名和备用路由，以及 openGauss 的 SQL 分支和 C++ 执行函数。另加入 openGauss 权限和 UPSERT 回归场景，以及有独立设计、代码、测试和群决议的 HarborRelay。后一个确认批次还覆盖了 shark 扩展、RETURNING 和缓存阈值。 [回放与留出题](../fixtures/claim-grounding-holdout) · [openGauss 固定提交](https://github.com/opengauss-mirror/openGauss-server/tree/3f383b4616bb91948a6d4859158087ad19bee833)

测试通过真实的 MCP Sampling 协议，用 DeepSeek Flash 做审阅与语义复核，本地使用固定版 E5。复测任务明确提供待核对的句子，指标衡量引文绑定与弃答行为。评分按原文预标注，要求所有必需证据都出现在结论自己的引用中。对反例，合格结果必须明确为不确定且没有支持引用。首次检索沿用 10 条证据上限，Agent 额外复核和补搜的消耗单独统计。

## 实测结果

| 测试 | 通过条件 | 最终复测 |
| --- | --- | ---: |
| 上轮遗漏回放 | 9 条已知正确的结论逐条绑定原文 | 9/9 |
| openGauss 与 HarborRelay 新题 | 为资料支持的陈述逐条绑定完整引句 | 7/7 |
| openGauss 与 HarborRelay 反例 | 保持不确定并省略支持引用 | 4/4 |
| 额外确认题 | 绑定正确结论，并拒绝不受支持的结论 | 4/4 正例，3/3 反例 |

首轮有一个关键错引。模型拿到真实的 HarborRelay 函数，却把正常分支的 `accept` 当成过期分支的结果。加入第二次语义检查后，该反例退出支持结果。后续查明 openGauss 有三处失败源于只读了对象开头 600 字的预览。改用完整授权对象核验后，成功绑定了 MERGE 权限、UPSERT 的 `WHERE false` 和 shark 扩展兼容性的引句。决议类补上生效日的投影信息后，模型能区分截至日与原文生效日。

最终两批共 38,021 tokens，做了 9 次定向补搜。模型只收到公开和合成语料。这组结果衡量给定结论的引用核对，样本覆盖特定软件项目和反例。实际任务从头生成的结论也需要遵循同一核验流程。

## 过程记忆

可从这次成功任务和原文凭据提出过程记忆草稿，由用户决定是否保存。过程包含触发情境、操作步骤和验收条件。召回时按当前项目及证据权限过滤，证据过期后自动退出结果，修订和替代使用现有版本回执。过程只指导下一次搜索及核对，实际结论仍使用当前原文。 [过程记忆字段和流程](agent-memory.md#工作步骤记忆)

受控宿主测试保存后换一个会话和主体，验证了流程召回、原文过期后停用和跨项目隔离。已配对的只读远程客户端也成功找回共享流程和原文引用。用固定宿主响应重放同一校验任务，召回流程后定向补搜从 2 次降到 1 次，错误结论仍判为不确定。这个结果验证了复用链路，真实模型上的长期节省需要更多任务测量。

## 复跑

```powershell
python -B scripts/evaluate-claim-grounding.py --kb target/debug/kb.exe --corpus .local/evaluations/cross-session-corpus-20261206 --model-dir .local/models/multilingual-e5-small --key-file <配置的密钥文件> --work .local/evaluations/claim-grounding-replay
```

语料由 [固定快照准备脚本](../scripts/prepare-cross-session-holdout.py) 构建。添加 `--holdout fixtures/claim-grounding-holdout/confirmation.json --no-replay` 可独立跑确认题。 [评估脚本](../scripts/evaluate-claim-grounding.py) · [协议与记忆验收](../crates/agent-bridge/tests/claim_grounding.py)

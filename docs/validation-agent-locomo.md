# V0.9.9 长期对话回忆评测

2026-12-03 在 Windows 上使用 V0.9.9 的开发构建、真实本地 multilingual-e5-small 及 DeepSeek API 的 `deepseek-flash`。知识库默认 MCP 路径在 12 道有答案的问题中答对 2 道，最近消息基线答对 0 道，简易 BM25 答对 5 道。4 道无答案题中，知识库正确拒答 4 道，BM25 正确拒答 3 道。[逐题与用量](measurements/agent-locomo-v099.json)

## 公开基准的选择

| 基准 | 可测能力与本轮取舍 |
|---|---|
| LoCoMo（ACL 2024） | 10 组长对话与 1,986 道问答，提供消息级证据标注。可以直接转为 Hetero KB 的 IM 来源，低成本比较 Agent 找到旧消息后答题的质量，并验证引用回读。本轮选用。[论文](https://aclanthology.org/2024.acl-long.747/) · [数据与代码](https://github.com/snap-research/LoCoMo) |
| LongMemEval（ICLR 2025） | 可补个人偏好、事实更新、跨会话推理和拒答，适合后续检验记忆替代和新旧事实。短版仍配有大量干扰会话。[论文](https://arxiv.org/abs/2410.10813) · [数据与代码](https://github.com/xiaowu0162/LongMemEval) |
| MemoryAgentBench | 在逐步输入的长数据流中考察准确召回、测试时学习、长程理解和选择性遗忘。适合在记忆候选、替代和撤回逻辑扩展后验证。[论文](https://arxiv.org/abs/2507.05257) |
| Microsoft STATE-Bench | 衡量 Agent 从先前案例积累经验后，是否更容易完成多步业务任务。它检查实际工具动作和最终状态，适合下一轮测程序性记忆。官方评估要求指定的评估模型。[学习轨道](https://github.com/microsoft/STATE-Bench/blob/main/docs/AGENT_LEARNING_TRACK.md) · [官方运行协议](https://github.com/microsoft/STATE-Bench/blob/main/docs/RUN_BENCHMARK.md) |

## 对照设置

- 用固定种子从具备全部目标题型的对话中抽四组，每组抽取多跳、时间推理、单跳、无答案各一题，共 16 题。选题先于模型调用。题号、数据提交和 SHA‑256 入档。四组对话共 2,331 条消息，分别导入新的本地工作区。图片仅使用数据集自带的文字描述。问答、摘要、正确答案和证据标签没有写入工作区。
- 每题独立运行四组。同一模型、同一答题提示词，关闭思考，温度 0，每次最多生成 120 tokens。四组依次轮换请求顺序。分别提供空历史、最近消息、独立简易 BM25 的前 10 条，或 V0.9.9 实际 MCP `search_knowledge` 返回的前 10 条。凡使用历史的组都按时间展示入选消息，历史上限为 3,200 个 UTF‑8 字节。BM25 对整个对应对话排名。知识库组由测试宿主固定执行一次检索，模型只负责答题和引用，不参与改写查询。
- 在隐藏组名的情况下逐题核对答案语义。要求关键事实齐全，允许日期格式变化及同义表达。无答案题要求明确拒答。另记录本地 token F1、数据集标注消息的覆盖和真实 MCP 引用回读。此评分是单人复核和小样本对照，未使用官方排行榜的评分设置。

## 结果

| 历史供给 | 有答案答对 | 无答案正确拒答 | 至少给到一条标注证据（有答案题） | API 总 tokens |
|---|---:|---:|---:|---:|
| 无历史 | 0/12 | 4/4 | 0/12 | 2,596 |
| 只给最近消息 | 0/12 | 4/4 | 0/12 | 16,436 |
| 独立简易 BM25 | 5/12 | 3/4 | 8/12 | 10,294 |
| **Hetero KB 默认 MCP** | **2/12** | **4/4** | **2/12** | **9,482** |

知识库比最近消息少用 42.3% tokens，同时答出了两条旧事实。两条正确答案均引用了数据集标注消息。模型共引用 3 个对象，3 个都通过 `get_evidence` 按对象 ID 和版本回读，其中 1 个只支持背景，无法回答题目。MCP 检索中位约 2.37 秒，含每次启动本地查询进程。BM25 的 8 道证据命中也只得到 5 道完整答案，失败包括漏掉另一条事实、缺少具体城市和把不同人物的活动混为一谈。一个标注为东京的题目，标注消息正文只写到日本住所，按参考答案计为不完整。

另用同一组题和同样的上下文预算做离线定位。只看 12 道有答案题时，无图扩展的纯向量、SQLite 词法和混合模式分别让模型可见至少一条标注证据的题数为 **2、8、7**，涵盖全部标注证据的题数为 **1、6、6**。纯向量前 10 的消息排序与默认 MCP 在这 12 题上一致。此次差距首先出现在召回，关闭图扩展没有改善。词法和混合模式的离线结果只说明证据覆盖，没有再调用模型打分。

本轮支持在 IM 查询中评估词法或混合作为候选策略，并测试命中后能否补齐同会话的前后消息。冻结另一批对话后比较这些策略，再决定默认路由。结论只覆盖英文历史事实问答，不估计代码修复、工作流完成率、Agent Memory 写入与更新策略的收益，也没有和完整历史上下文作对照。

## 用量和复验

64 次 API 调用共 **38,808 tokens**，其中 37,588 输入，1,220 输出。预算为 65,000 tokens，每题四组请求开始前保守检查剩余预算。达到上限会在题和题之间停下。按运行时公开的高峰费率估算约 **0.012 美元**。导入、E5、BM25 和第二轮召回诊断均在本地执行，只向模型发送公开评测中的问题和限定长度的聊天内容。[DeepSeek 费率](https://api-docs.deepseek.com/quick_start/pricing/)

```powershell
python -X utf8 scripts/evaluate-agent-memory.py --report .local/evaluations/locomo/paired-replay.json
python -X utf8 scripts/evaluate-agent-memory.py --retrieval-only --report .local/evaluations/locomo/retrieval-replay.json
```

端到端复验从已配置的 `DEEPSEEK_API_KEY` 读取凭据，也可传 `--key-file`。离线诊断不需要凭据。脚本首次下载并核验固定版本的公开数据，保留每题答案、证据定位和 API 返回的 token 用量。语义核对结果独立记录在版本化报告中。[复验脚本](../scripts/evaluate-agent-memory.py) · [固定数据文件](https://raw.githubusercontent.com/snap-research/locomo/cbfbc1dba6bc53d00625212a0f22d55ffee7c1fc/data/locomo10.json)

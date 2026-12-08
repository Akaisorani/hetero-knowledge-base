# 当前开发版四基准复测（2026-12-05）

## 结果

复跑了上一轮的同一批 50 道问答和 6 项购物任务，另对两道已知漏召题重新抽取时效事实并答题。四个主对照使用同一个 Hetero KB 构建和 DeepSeek Flash。LoCoMo、LongMemEval-S、MemoryAgentBench 的数值是归一化 token F1。STATE-Bench 走官方确定性状态评分组件。 [LoCoMo 论文](https://aclanthology.org/2024.acl-long.747/) · [LongMemEval](https://github.com/xiaowu0162/LongMemEval) · [MemoryAgentBench](https://huggingface.co/datasets/ai-hyz/MemoryAgentBench) · [STATE-Bench 学习轨道](https://github.com/microsoft/STATE-Bench/blob/main/docs/AGENT_LEARNING_TRACK.md)

| 基准 | 样本 | 无历史 | 上下文融合 | Prepared | Prepared 加图 |
| --- | ---: | ---: | ---: | ---: | ---: |
| LoCoMo | 24 题 | 0.2500 | 0.4105 | 0.3926 | **0.4163** |
| LongMemEval-S | 10 题 | 0.2000 | **0.4058** | 0.3558 | 0.3558 |
| MemoryAgentBench FactConsolidation | 16 题 | 0.0000 | 0.1676 | 0.2197 | **0.2335** |
| STATE-Bench 购物 | 6 项 | 3/6 | 3/6 | **4/6** | **4/6** |

- **LoCoMo。** 加图相对 Prepared 有 4 题 F1 上升、3 题下降、17 题不变。18 道有标注的可答题中，Prepared 找到至少一条标注证据的题数为 10/18，加图后为 9/18，两组覆盖全部标注的题数均为 7/18。第一部剧本题加图后丢了关键引文，模型从给出正确题材变成拒答。另一题因人物名字相近，Prepared 将别人的宠物经历当作答案，加图组正确拒答。
- **LongMemEval-S。** 纯上下文融合找到至少一条标注证据的题数是 8/8，Prepared 和加图版都是 7/8。图把其中一道偏好题补到全部标注覆盖，使全部证据覆盖从 3/8 变为 4/8，十道题的 F1 均未改变。两道多会话计数题中，三个通用检索组每题只给出一条标注证据。
- **MemoryAgentBench。** 加图相对 Prepared 有 2 题 F1 上升、1 题下降。完全匹配仍为 3/16。该子集未提供本次运行可用的行级金标，因此只报告答题结果。上一轮同题的旧上下文融合为 0.2480。本轮同名策略是 0.1676，历史单轮分数受模型输出波动影响。
- **STATE-Bench。** Prepared 增加的任务是积分抵扣上限校验。加图组有三项任务实际供给了图证据，六项状态判分与 Prepared 一致。优惠码重新应用和重新计算免运费两项任务在四组均未达成预期状态。

## 主动知识的定向复测

对 LongMemEval-S 的两道原始漏召题重新抽取并发布派生事实。筛选仅使用公开会话中的主题词和自述角色，答案及标注证据不参与抽取。所有组最多带 10 条证据和 4,800 个 UTF-8 字节。

| 样例 | Prepared | 加派生记忆 | 加派生记忆和图 |
| --- | ---: | ---: | ---: |
| 通勤播客偏好 1c0ddc50 | 0/2 条标注 | 2/2 | 2/2 |
| 烘焙次数 88432d0a | 1/4 条标注 | 1/4 | 4/4 |

播客的加记忆组都援引了用户原话，并给出符合偏好的播客建议。烘焙题在图补证后正确数出四次，四项分别可追溯至原文。图中另保留三条可能复述的关系。这个结果验证了已实现类型的补证，样本规模只能支持逐例解释。

## 口径与复验

问答各组每题最多供给 10 条证据和 4,800 个 UTF-8 字节，答题上限为 120 tokens。图组允许 Prepared 做两跳定向扩展。日期推理组沿用上一轮的显式问题日期。主问答组使用现有检索和预处理，生成式事实抽取只用在两道定向复测。STATE-Bench 每项最多 8 个检索片段和 3,600 个 UTF-8 字节，使用与训练案例分离的测试任务、固定首轮用户输入和真实的模拟工具状态。评分覆盖状态维度。问答分数和 STATE-Bench 分数均为这些样本的对照结果。

API 共 **527,834 tokens**。主问答使用 110,127，STATE-Bench 使用 405,490，定向复测使用 12,217，其中事实抽取为 5,292。所有分组均跑完。

[逐项指标、题号及制品摘要](measurements/four-bench-20261205.json) · [上一轮](validation-recall-suite.md) · [问答脚本](../scripts/evaluate-recall-suite.py) · [购物任务脚本](../scripts/evaluate-state-memory.py) · [定向复测脚本](../scripts/evaluate-proactive.py)

问答脚本使用 `--current --bounded-only`。LongMemEval-S 按指标文件中的题号选择三个冻结分组，只在时间分组开启 `--include-question-date`。购物任务脚本使用 `--current`。逐题原始结果保存在本次运行目录 `.local/evaluations/four-bench-20261205-223845`。

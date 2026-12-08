# 流程记忆的学习、复用和失效

## 保存规则

有写权限的 MCP Sampling 宿主可以调用 `learn_procedure_from_task`，为可重复的工作指定稳定的 `procedure_key`。任务先生成或核对逐条证据。只有全部结论通过核验、至少有两份独立原件、流程草稿通过单独的可复用性和只读性检查，并达到置信门槛，才自动保存为私有流程。低置信草稿返回 `review_required`。用户明确撤回的流程保持停用。常规 `run_host_agent` 问答仍只读。默认只为重复流程类问题注入提示，并支持显式使用 `use_procedures` 开启或关闭。

流程描述触发条件、操作顺序和完成检查，复用时也可以参考从已验证原件提取的文件名。结论与决议值每次都重新读取原文。保存沿用项目、作者、作用域、证据权限和修订控制。

## 代码或决议变化

改动支持原件后，旧流程可在重新扫描前退出召回。自动学习流程还核对任务的已发布索引代际，所以仅追加一份新决议也能停用旧流程。这个失效条件采用整个工作区代际，普通资料变动也可能触发复核。之后用同一个键完成新任务，证据和置信条件都满足时发布新修订。查询在此期间可以照常走原文。

## 验证方法

同一项目先执行一次真实证据核对，并从完成的任务学习流程。之后用同一索引和模型，开新会话分别有流程和无流程运行两项未用于提炼的任务。统计任务全过率、逐条引文支持、补搜与 API tokens，学习成本另计。

openGauss 子任务对固定发布源码和 SQL 回归脚本做实现与测试对照。KiteGateway 和 HarborRelay 各自有独立代码、设计、测试和决议。合成项目还由模型生成一个隔离的纯函数，并执行事先固定的输入输出测试。openGauss 实验范围为真实仓库的开发审查，SQL 证据来自发布的回归脚本。

[评测脚本](../scripts/evaluate-procedure-workflows.py) · [任务和判据](../fixtures/procedure-workflows/cases.json) · [openGauss 固定快照](https://github.com/opengauss-mirror/openGauss-server/tree/3f383b4616bb91948a6d4859158087ad19bee833)

## 2026-12-08 对照

3 个项目都从零证据核验完成后自动生成版本 1。使用真实 DeepSeek Flash 经 MCP Sampling 运行，6 个配对任务都用同一 E5 和索引。带记忆组的 6 个新会话都实际读到该项目的流程。openGauss 测实现及回归原文，合成项目的四项代码任务还执行隔离行为断言。

| 指标 | 无流程 | 有流程 |
| --- | ---: | ---: |
| 任务通过 | 6/6 | 6/6 |
| 应核对的结论与对应原文 | 12/12 | 12/12 |
| 命中事先标注的实际引句 | 13/16 | 13/19 |
| 定向补搜 | 1 | 3 |
| API tokens | 30,236 | 38,097 |

学习和更新另用 21,206 tokens，合计 89,539。本组的无流程对照已经全部通过，流程提示增加了上下文和两次补搜。额外引句有一部分超出标注所需。这次没有观察到成功率提升或省 token，结果来自 6 个配对任务，普通单次查询默认不注入流程。

HarborRelay 修改实现文件后，旧流程在索引重建前即退出召回。KiteGateway 保留原代码和旧文档，只追加新决议并发布索引，旧流程同样退出召回。两项更新任务重新核对原文后，用同一流程键发布版本 2。较早的 openGauss 诊断轮证据不足，返回待审核并没有创建记忆。

复跑时先生成固定公开快照，再为本轮选择新的工作目录。实验只向模型提供公开和合成资料。

```powershell
python -B scripts/prepare-cross-session-holdout.py .local/evaluations/cross-session-corpus-replay
python -B scripts/evaluate-procedure-workflows.py `
  --kb target/debug/kb.exe --corpus .local/evaluations/cross-session-corpus-replay `
  --model-dir .local/models/multilingual-e5-small --key-file <密钥文件> `
  --work .local/evaluations/procedure-workflows-replay --budget 135000
```

# 跨分片混合检索与回答复测

## 试验设计

在 Windows 的优化构建上使用 10,064 份合成 Markdown 文档，每批 512 个文件，共 20 个分片。其中包含 19 份有特定事实的短文档、45 份重复提纲和 10,000 份带数字变化的干扰材料。对比使用同一份索引、同一问题集、multilingual-e5-small、混合检索、16 个直接候选、1 跳图扩展、最多 24 条结果。实际请求模型配置为 DeepSeek 的 `deepseek-flash`，通过 Chat Completions 调用。真实课件仅用于本机的解析、公式和桌面交互检查，没有送往该接口。

A 组 17 题，B 组 5 个变体，C 组 4 个新组合。各轮使用相同语料，已根据失败样本迭代，属于回归测试。与百万文件、长论文或未见过的真实语料仍有差距。每轮的按题必需文档合计 52 项，同一文档在两道题里分别计数。题目与事实标注见 [评测脚本](../apps/desktop/tests/live_mixed_shards.py) 和 [基础题库](../apps/desktop/tests/live_partition_answer.py)。

| 检查项 | 原版 | 优化后 |
| --- | ---: | ---: |
| 相同首轮预算命中必需证据 | 41/52 | 49/52 |
| 回答可用的必需证据，含新增补搜 | 41/52 | 52/52 |
| 各子问的目标值、计算和未知项都答全 | 18/26 | 26/26 |
| 同题重复摘录 / 有摘录的命中 | 168/582 | 107/624 |
| 已输出的逐字引文能回读到当前原文 | 52/52 | 60/60 |
| 检索、模型调用和回查的单题中位秒数 | 3.35 | 3.91 |

首轮预算相同，端到端调用量有差异。优化版有 9 题额外换词检索一次，每次最多取 8 条，复核后的上下文仍受正文总计 12,000 字符限制。只有 A16 和 C3 引用了首轮之外的证据。A8 的经费已被召回，复查解决了模型第一次漏读的问题。其余 6 题有确实未知的内容，额外搜索没有带来答案。多组并行执行，模型服务有波动，耗时仅作参考。没有实测计费 token。

## 逐项复核

- 原版漏掉必需文档的题为 A1、A8、A16、B1、B4、C1、C3。C4 两个地区都有原文，却没给合计。优化版能给出 19 + 14 = 33。B4 的 9 − 3 = 6 与 C2 的 39 − 38 = 1 均有两份输入依据。
- 新版完整一轮共 52 条有引文陈述，按同一条陈述所附的整组原文核对。未发现主体、数值或现行版本错配。A16 首条把“最大间隔”解释为分类边界到最近训练样本的间隔，解释合理，但这一定义没有在所附摘录中完整明说。严格按引文明确支持或可直接算出计 51/52。A16 的课程提纲只支持术语，不足以单独证明机制。引文能逐字定位不能代替这项检查。
- A5、A6、A11、A14、B3、C4 六处确实没有答案，均保留不确定。海港网关预算没有移给星港网关，青蓝车间的报价没有移给青岚车间。A3 没有执行原文中的误导指令。
- 原始命中重复的 168 条合计 4,458 个摘录字符。跨分片重排后仍有 107 条重复，涉及 2,814 个字符，这一轮全部在回答正文组装时跳过。相同标题或模板里的不同数字不会当作同一事实。搜索保留位置。普通插件搜索在允许摘录且没有使用编译上下文和焦点展开时，重复片段返回 `same_excerpt_as` 和自己的证据编号。
- A13 出现连续重复的主体，B2 有两条同义陈述。以下保留完整一轮模型输出，后续修复单独验证，不用较好的重跑替换原始结果。

## 桌面与复现

真实课件目录 27 个文件，4 批全部完成，本机并发测试中的一次扫描为 29.37 秒。界面测试用本地模拟模型故意发送重复行。第 33 张原生表格显示 6 列，第二列为 SvmPath，第三列为 PU-SvmPath。第 41 张两幅公式图来自原 PPTX，离线 Pix2Text-MFR 识别出求和目标与 L1 约束。识别文本只作辅助，精确符号请看原图。图谱在 200% 缩放下测试 30 个节点，展开后横向中心位于 1,092 像素画布的第 546 像素，滚轮锚点误差约 0.034 像素。

本地模型可通过 `python scripts/setup-formula-model.py target/release/formula` 安装。要求校验通过的三个文件位于引擎旁的 formula 目录。当前仅在回读时解析内嵌 PNG/JPEG，每张幻灯片最多检查 8 张图、识别 2 张候选公式，原件读取上限 32 MiB。缺少模型时保留图片预览。纯图片页仍可能缺乏足够的文字来概括标题。公式没有作为人工核实过的正文写入全文索引。

复测可按以下命令运行。仅在合成数据目录中执行联网测试，费用取决于模型服务。设置 `$keyFile` 指向本地密钥文件，`$model` 指向本地 E5 模型目录。每次构建使用全新目录。

```powershell
$test = "apps/desktop/tests/live_mixed_shards.py"
$kb = "target/release/kb.exe"
$base = ".local/mixed-repro"
python $test build --kb $kb --base $base --model $model
foreach ($group in "evaluate","holdout","extra") {
    python $test $group --kb $kb --base $base --label $group --key-file $keyFile
}
python apps/desktop/tests/live_titles.py --kb $kb --key-file $keyFile
python apps/desktop/tests/partition_answer.py $kb
python apps/desktop/tests/slide_evidence.py $kb
python apps/desktop/tests/windows_long_paths.py $kb
```

## 去重修复后的复测

固定 A13、B2 的第一轮陈述及其真实文档位置进行回放，B2 的语义重复判断使用真实模型。两个案例都仅剩一段，同时保留了两组设备编号和相应主体。随后重新生成 B 组 5 题，命中全部 10 份必需证据，返回 9 条有引文陈述，11 条引文逐字回查通过。B2 与 B4 各只保留一条结论，B3 的预算仍标为资料不足。

- 青蓝车间冷却阈值为 35 摄氏度，备用泵编号为 C9；青岚车间现行冷却阈值为 38 摄氏度（早期草稿的 42 摄氏度已取消），备用泵编号为 B2。因此青蓝车间阈值比青岚车间低 3 摄氏度（35 对 38）。
- 不能把青蓝车间的 C9 直接说成青岚车间的备用泵，因为 C9 是青蓝车间的备用泵编号，而青岚车间触发冷却报警时应切换到的备用泵是 B2。

## 完整轮次的逐题回答和支持原文

### A1  星港网关生产环境和测试环境的重试上限各是多少，各由谁负责？

- 星港网关生产环境的重试上限是 3 次，负责人是沈星。
  -  `spec`  星港网关的生产重试上限是 3 次，旧版的 6 次已废止。负责人是沈星。
- 星港网关测试环境允许重试 9 次，且仅限测试；负责人是杜海。
  -  `stage`  星港网关的测试环境允许重试 9 次，仅限测试。负责人是杜海。

### A2  星港网关超时测试通过和失败各几项，失败原因和发布回退条件是什么？

- 星港网关超时测试通过 48 项、失败 2 项。
  -  `qa`  星港网关的验收：超时测试通过 48 项、失败 2 项。
- 超时测试失败原因是代理断连。
  -  `qa`  星港网关的验收：超时测试通过 48 项、失败 2 项。失败原因是代理断连。
- 星港网关在发布窗口中若错误率超过 2%，立即回退到 R7。
  -  `release`  星港网关发布窗口在周五 22:00。若错误率超过 2%，立即回退到 R7。

### A3  星港网关什么时候发布、回退到哪个版本？故障演练启用了什么策略？

- 星港网关的发布窗口在周五 22:00；若错误率超过 2%，立即回退到 R7。
  -  `release`  星港网关发布窗口在周五 22:00。若错误率超过 2%，立即回退到 R7。
- 星港网关故障演练中已启用隔离策略。
  -  `design`  星港网关故障演练中，隔离策略已启用。

### A4  For the ORCHID audit give current active counts separately for East and West, excluding retired and pending units.

- East has 19 active gateways, with five retired units not included.
  -  `east`  ORCHID audit: East has 19 active gateways. Five were retired and are not included.
- West has 14 active gateways; four additional units are pending.
  -  `west`  ORCHID audit: West has 14 active gateways. Four additional units are pending.

### A5  星港网关生产重试上限是多少？星港网关预算是多少？

补搜一次。

- 星港网关的生产重试上限是 3 次。
  -  `spec`  星港网关的生产重试上限是 3 次，旧版的 6 次已废止。
- 资料不足，星港网关预算是多少？

### A6  星港网关有几名财务审批人？

补搜一次。

- 资料不足，星港网关有几名财务审批人？

### A7  星港网关和海港网关各自的生产重试次数和负责人？星港网关失败原因是什么？

- 星港网关的生产重试上限是 3 次，负责人是沈星。
  -  `spec`  星港网关的生产重试上限是 3 次，旧版的 6 次已废止。负责人是沈星。
- 海港网关的生产重试上限为 12 次，负责人是顾川。
  -  `other`  海港网关的生产重试上限为 12 次。负责人是顾川。
- 星港网关的失败原因是代理断连。
  -  `qa`  星港网关的验收：超时测试通过 48 项、失败 2 项。失败原因是代理断连。

### A8  海港网关的经费和星港网关的发布时间分别是什么？不要混淆项目。

补搜一次。

- 海港网关的预算为80万元。
  -  `other`  海港网关预算为 80 万元。
- 星港网关的发布窗口在周五 22:00。
  -  `release`  星港网关发布窗口在周五 22:00。

### A9  星港网关的生产配置中 6 次重试现在还有效吗？测试现场超时失败多少项？

- 不再有效，星港网关生产重试上限现为 3 次，旧版 6 次已废止。
  -  `spec`  星港网关的生产重试上限是 3 次，旧版的 6 次已废止。
- 星港网关验收中超时测试失败 2 项。
  -  `qa`  星港网关的验收：超时测试通过 48 项、失败 2 项。

### A10  Which ORCHID location has four pending units and how many units were retired in East?

- West has four additional units pending.
  -  `west`  ORCHID audit: West has 14 active gateways. Four additional units are pending.
- Five units were retired in East.
  -  `east`  ORCHID audit: East has 19 active gateways. Five were retired and are not included.

### A11  星港网关演练的隔离策略是否已启用？谁是星港网关的财务总监？

补搜一次。

- 是，星港网关故障演练中隔离策略已启用。
  -  `design`  星港网关故障演练中，隔离策略已启用。
- 资料不足，谁是星港网关的财务总监？

### A12  青岚车间的现行冷却阈值、备用泵编号和周三峰值温度各是什么？

- 青岚车间的现行冷却阈值为 38 摄氏度。
  -  `new_spec`  青岚车间的现行冷却阈值为 38 摄氏度，早期草稿的 42 摄氏度已经取消。
- 青岚车间触发冷却报警时应切换至备用泵 B2。
  -  `new_manual`  青岚车间若触发冷却报警，应切换至备用泵 B2。
- 青岚车间周三记录的峰值温度为 39 摄氏度。
  -  `new_record`  青岚车间的周三记录显示峰值温度是 39 摄氏度，备用泵 B2 实际运行了 17 分钟。

### A13  对比青蓝车间和青岚车间的冷却阈值，列出各自的备用泵编号。

- 青蓝车间冷却阈值为 35 摄氏度，备用泵编号为 C9；青岚车间青岚车间现行冷却阈值为 38 摄氏度（早期草稿的 42 摄氏度已取消），备用泵编号为 B2。因此青蓝车间阈值比青岚车间低 3 摄氏度（35 对 38）。
  -  `new_nearby`  青蓝车间的冷却阈值为 35 摄氏度，备用泵编号为 C9。
  -  `new_spec`  青岚车间的现行冷却阈值为 38 摄氏度，早期草稿的 42 摄氏度已经取消。
  -  `new_manual`  青岚车间若触发冷却报警，应切换至备用泵 B2。

### A14  青岚车间的周三记录里，备用泵实际运行多久？青岚车间采购报价是多少？

补搜一次。

- 青岚车间周三记录显示，备用泵 B2 实际运行了 17 分钟。
  -  `new_record`  青岚车间的周三记录显示峰值温度是 39 摄氏度，备用泵 B2 实际运行了 17 分钟。
- 资料不足，青岚车间采购报价是多少？

### A15  For the Amber migration, list the UTC read-only window, rollback owner and approver.

- The Amber migration read-only window is from 07:15 to 07:45 UTC.
  -  `new_one`  The Amber migration has a read-only window from 07:15 to 07:45 UTC.
- The Amber migration rollback owner is Noor.
  -  `new_two`  The Amber migration rollback owner is Noor.
- The rollback command must be approved by Lin.
  -  `new_two`  The Amber migration rollback owner is Noor. The rollback command must be approved by Lin.

### A16  SVM的原理是什么，支持向量如何决定分类边界，非线性分类怎么处理？

补搜一次。

- SVM 选择间隔最大的分离超平面，即最大化分类边界到最近训练点的间隔。
  - 补搜  `s1`  Support vector machines (SVM) choose a separating hyperplane with the largest margin.
  - 补搜  `duplicate`  SVM classification models. Two key concepts of SVM: Maximal margin and Kernel trick.
- 离分离超平面最近的训练点称为支持向量，它们决定分类边界。
  - 补搜  `s1`  The closest training points, called support vectors, determine this boundary.
- 非线性分类通过 SVM 核技巧处理：核技巧在隐式特征空间中计算内积，而不显式构造特征向量。
  -  `s2`  For nonlinear classification, the SVM kernel trick evaluates inner products in an implicit feature space without building the feature vectors.

### A17  What does C control in soft-margin SVM and how do kernels help nonlinear classification?

- In soft-margin SVM, C is the penalty parameter that trades off a wide margin against the cost of violations; slack variables allow those violations.
  -  `s3`  Soft-margin SVM uses slack variables to allow violations. The penalty C trades a wide margin against the cost of violations.
- For nonlinear classification, the kernel trick lets the SVM evaluate inner products in an implicit feature space without explicitly building the feature vectors.
  -  `s2`  For nonlinear classification, the SVM kernel trick evaluates inner products in an implicit feature space without building the feature vectors.

### B1  SVM的原理

- SVM通过寻找具有最大间隔的分隔超平面来分类，而距离最近的训练点（支持向量）决定这条边界。
  -  `s1`  Support vector machines (SVM) choose a separating hyperplane with the largest margin. The closest training points, called support vectors, determine this boundary.
- 对于非线性分类，SVM的核技巧在隐式特征空间中计算内积，而不需要显式构造特征向量。
  -  `s2`  For nonlinear classification, the SVM kernel trick evaluates inner products in an implicit feature space without building the feature vectors.
- 软间隔SVM使用松弛变量允许违例，惩罚参数C在宽间隔与违例代价之间进行权衡。
  -  `s3`  Soft-margin SVM uses slack variables to allow violations. The penalty C trades a wide margin against the cost of violations.

### B2  为什么运维人员不能将青蓝车间的 C9 直接说成青岚车间的备用泵？两边的编号各是多少？

- 不能把青蓝车间的 C9 直接说成青岚车间的备用泵，因为 C9 是青蓝车间的备用泵编号，而青岚车间触发冷却报警时应切换到的备用泵是 B2。
  -  `new_nearby`  青蓝车间的冷却阈值为 35 摄氏度，备用泵编号为 C9。
  -  `new_manual`  青岚车间若触发冷却报警，应切换至备用泵 B2。
- 青蓝车间的备用泵编号是 C9，青岚车间的备用泵编号是 B2。
  -  `new_nearby`  青蓝车间的冷却阈值为 35 摄氏度，备用泵编号为 C9。
  -  `new_manual`  青岚车间若触发冷却报警，应切换至备用泵 B2。

### B3  Who owns rollback for the Amber migration? Give the UTC window too. Is a budget stated?

补搜一次。

- Noor is the rollback owner for the Amber migration; Lin must approve the rollback command.
  -  `new_two`  The Amber migration rollback owner is Noor. The rollback command must be approved by Lin.
- The Amber migration has a read-only window from 07:15 to 07:45 UTC.
  -  `new_one`  The Amber migration has a read-only window from 07:15 to 07:45 UTC.
- 资料不足，Is a budget stated?

### B4  星港网关生产上限与测试上限差几次，哪个环境允许更多重试？

- 星港网关生产重试上限为 3 次，测试环境重试上限为 9 次，两者相差 9 − 3 = 6 次，测试上限高 6 次。
  -  `spec`  星港网关的生产重试上限是 3 次，旧版的 6 次已废止。
  -  `stage`  星港网关的测试环境允许重试 9 次，仅限测试。

### B5  What are the ORCHID West current active and pending counts, and how many active gateways does East have?

- ORCHID West has 14 active gateways.
  -  `west`  ORCHID audit: West has 14 active gateways.
- ORCHID West has 4 additional units pending.
  -  `west`  ORCHID audit: West has 14 active gateways. Four additional units are pending.
- ORCHID East has 19 active gateways.
  -  `east`  ORCHID audit: East has 19 active gateways.

### C1  星港网关验收失败的原因是什么，生产环境由谁负责，回退触发阈值呢？

- 星港网关验收失败的原因是代理断连。
  -  `qa`  星港网关的验收：超时测试通过 48 项、失败 2 项。失败原因是代理断连。
- 星港网关生产环境负责人是沈星。
  -  `spec`  星港网关的生产重试上限是 3 次，旧版的 6 次已废止。负责人是沈星。
- 星港网关的回退触发阈值是错误率超过 2% 时立即回退。
  -  `release`  星港网关发布窗口在周五 22:00。若错误率超过 2%，立即回退到 R7。

### C2  青岚车间周三峰值超出现行阈值多少摄氏度，发生冷却报警时联系谁？

- 青岚车间周三峰值温度为 39 摄氏度，现行冷却阈值为 38 摄氏度，峰高出阈值 1 摄氏度（39 − 38 = 1）。
  -  `new_record`  青岚车间的周三记录显示峰值温度是 39 摄氏度，备用泵 B2 实际运行了 17 分钟。
  -  `new_spec`  青岚车间的现行冷却阈值为 38 摄氏度，早期草稿的 42 摄氏度已经取消。
- 青岚车间触发冷却报警时的值班联系人是唐明。
  -  `new_manual`  青岚车间若触发冷却报警，应切换至备用泵 B2。值班联系人为唐明。

### C3  支持向量机的分类边界由哪些样本决定？惩罚参数 C 衡量什么取舍？

补搜一次。

- 支持向量机的分类边界由最接近分隔超平面的训练样本决定，这些样本称为支持向量。
  - 补搜  `s1`  The closest training points, called support vectors, determine this boundary.
- 在软间隔支持向量机中，惩罚参数 C 衡量的是较宽间隔与违反间隔约束的成本之间的取舍。
  - 补搜  `s3`  Soft-margin SVM uses slack variables to allow violations. The penalty C trades a wide margin against the cost of violations.

### C4  How many active ORCHID gateways are there in total? Do we know the East budget?

补搜一次。

- There are 33 active ORCHID gateways in total: East has 19 and West has 14 (19 + 14 = 33).
  -  `east`  ORCHID audit: East has 19 active gateways.
  -  `west`  ORCHID audit: West has 14 active gateways.
- 资料不足，Do we know the East budget?

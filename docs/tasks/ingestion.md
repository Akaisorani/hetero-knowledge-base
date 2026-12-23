# 02　索引与多模态解析

[协作索引](../workstreams.md) · 从资料发现到发布代际。**下一步用固定混合目录分开测扫描、解析、向量计算、写入和后台补全耗时**，同时检查正文和图片是否真的能检索。

## 当前实现与设计

- [扫描](../../crates/core/src/ingestion.rs) 与 [排除规则](../../crates/core/src/scan_policy.rs) 逐文件决策。隐藏目录不一律跳过，保护规则优先于用户过滤。敏感配置仅允许安全投影。Git 历史、[元数据目录](../../integrations/s3/metadata_catalog.py)、IM 与对象存储各有独立入口。元数据卡不能充当正文。
- [分片](../../crates/core/src/large_source.rs) 与 [存储发布](../../crates/core/src/store.rs) 负责增量与版本。[向量](../../crates/core/src/embedding.rs) 和 [设备](../../crates/core/src/compute.rs) 负责批处理与设备选择。[桌面调度](../../apps/desktop/src/scheduler.rs) 由 06 维护。参考 [E5 评测](../e5-batch-indexing.md)。
- [Office](../../crates/core/src/office.rs)、[课件](../../crates/core/src/office_slide.rs) 和 [图像补充索引](../../crates/core/src/slide/index.rs) 分开处理原生正文、表格、图表、公式和机器转写。保留片段与原位置，派生信息异步补充。课件的混合检索使用补充证据，不能据此声称任意图文都经同一模型联合编码。
- [表格切片](../../crates/core/src/tables.rs) 由本卡维护，视图与计算由 [04](query.md) 维护。小表同块保留行级信息，大表发布摘要。详见[表格专项](../table-query.md)。[标题](../../crates/core/src/headings.rs) 缺失时，检索与图谱要能用原文定位。

## 依赖与交付

向 [03](retrieval.md)、[04](query.md)、[05](memory.md) 交付 [对象及来源结构](../../crates/core/src/model.rs)。保留来源、对象 ID、文件版本、页或幻灯片、行号与偏移基准。解析规则变化要检查旧普通索引和旧分片是否重建。[06](desktop.md) 展示进度、失败路径及预览。[07](qa.md) 提供未知格式、秘密标记、混合目录和替换原件样例。

## 已知问题与待办

1. 旧课件扫描约四分钟来自用户现场。还没有同一批原件、同一设备、相同 OCR 与向量设置下的一分钟达标记录。用独立合成负载作回归，再注明与真实课程的差异。分开报告首次可检索和全部视觉补全，记录设备是否真的参与推理。
2. [课件边界](../slide-multimodal-index.md) 包括受限的 WMF 支持、单页检查图片数量和解码预算。补测混合公式、超过限额、图片表格、无标题及跨页续表，确保受限内容有说明。验证中断后恢复，旧代际转写不能污染新原件。
3. 普通扫描、分片扫描、监控刷新、Git 及云端目录的忽略规则需对照。用合成凭据验证隐藏目录可用资料与私钥隔离。补做旧分片解析升级、重命名与停用后重启测试。

## 验收标准与证据

- 同一混合目录内，普通文档能搜正文，大文件按策略生成元数据。敏感标记在索引、引用和转写中均为零命中。计数可与候选清单逐项核对。
- 新增、修改、删除、暂停重启后与干净重建的可见结果一致。课件原生表格保留空格位与列顺序，纯图片信息可在补全后召回。替换原件后旧引用失效。
- 对性能改动固定模型、设备、输入和批次，报告分阶段耗时、峰值内存和失败数，质量回归与速度一起评估。

```powershell
python -B scripts/verify-scan-policy.py
python -B integrations/s3/test_file_policy.py
python -B apps/desktop/tests/slide_evidence.py $kb
python -B apps/desktop/tests/windows_long_paths.py $kb
```

`fb70c49` 记录的复测中，以上命令通过。最长索引路径 449 字符，覆盖刷新、重启、标题、回读。课件用例覆盖空单元格、外链隔离和过期图片。未重测真实课程、GPU 或公网对象存储。

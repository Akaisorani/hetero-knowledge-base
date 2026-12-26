# 02　索引与多模态解析

[协作索引](../workstreams.md) · 从资料发现到发布代际。文件读取和解析支持受限并行。**下一步在 96/128 核 Linux ARM64 上按线程数做阶梯复测**，另用同一批课件测首次可检索和全部视觉补全耗时。

## 当前实现与设计

- [扫描](../../crates/core/src/ingestion.rs) 与 [排除规则](../../crates/core/src/scan_policy.rs) 逐文件决策。隐藏目录不一律跳过，保护规则优先于用户过滤。敏感配置仅允许安全投影。Git 历史、[元数据目录](../../integrations/s3/metadata_catalog.py)、IM 与对象存储各有独立入口。元数据卡不能充当正文。
- [文件并行](../../crates/core/src/ingestion/parallel.rs) 在目录筛选后流式计算哈希，按清单顺序确定改名、错误、诊断和总量预算。重新解析时复查路径与哈希。设置 `KB_SCAN_THREADS=1` 可串行对照，默认受可用 CPU、桌面档位和 128 线程上限约束。队列最多为工作线程数两倍，并行解析中的输入最多 16 MiB，不含解析器自身内存。压缩 Office 同时最多两份，CSV、JSON 等最多八份，单文件超过 2 MiB、PDF、媒体及语音检查点仍由主线程依次解析。另见 [CPU 上的 E5 与 SSH 远端计算](../cpu-indexing.md)。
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
cargo test -p kb-core --lib --locked --offline ingestion::parallel
python -B scripts/benchmark-cpu-scan.py --exe $kb --threads 1 4 8 0
python -B scripts/verify-scan-policy.py
python -B integrations/s3/test_file_policy.py
python -B apps/desktop/tests/slide_evidence.py $kb
python -B apps/desktop/tests/windows_long_paths.py $kb
```

本轮 `ingestion::parallel` 两项通过，覆盖并行屏障、按清单报首错、改名和增删改后串行与并行结果一致、警告截断及两类预算。首轮 Release 通过 `verify-knowledge-collection.py --kb $kb`、扫描策略、课件证据和 Windows 长路径，覆盖分片恢复、45 MiB 课件、3.1 MiB 代码尾部、449 字符索引路径、隐藏配置投影和过期图片。另通过 `test_file_policy.py` 两项元数据回归。未重测真实课程、GPU 或公网对象存储。


[CPU 扫描对照](../measurements/cpu-scan.json) 使用 Windows x64、16 个逻辑处理器、测试向量，`--before $old --exe $kb --size 512 --lines 192 --threads 1 0 --repeats 3`，预读输入后交替建空库。512 份合成 Python、Markdown、CSV 和 Word 共 4999 个对象，九次均无失败，正文命中且禁用文件标记未命中。三轮中位数，原版、候选串行和自动并行的发现到发布前分别为 1296、1290、217 ms。原版到自动并行，发现至发布完成从 3188 降至 2183 ms，进程峰值工作集从 155 升至 165 MiB。CLI 总耗时 4138 和 2483 ms 含启动波动。自动并行后发布阶段约 1934 ms，需要单独分析，不能由合成扫描推断 E5、OCR 或 ARM 机器速度。


## C/C++ 数据库内核代码

- [原生代码分块](../../crates/core/src/chunking/native.rs) 识别宏、类型、原型、定义，穿过头文件保护、命名空间和可恢复的语法错误，保留原始字节与行号。定义所在正文块提供符号，长函数的后续块保留函数名。跨文件 `MENTIONS` 仅在同一来源内指向唯一原生定义，重名保守跳过。这是标识符关联，不能证明运行时调用。普通扫描与分片刷新通过 `c-family-ast-v2` 重解析，旧引用需按实际对象版本复核。超过 1 MiB 或结构块超过 1800 时退回字节分块。
- [openGauss 固定版本](https://github.com/opengauss-mirror/openGauss-server/tree/b819313c570b401168e282a20b1b1e0a68d21a95/src/gausskernel/storage/buffer) 的 bufmgr.cpp、buf_table.cpp、freelist.cpp、bufmgr.h、buf_internals.h 仅作为输入。[验证脚本](../../scripts/verify-kernel-definitions.py) 校验 SHA256，十题按文件、定义行和原文范围核对。运行 `python -B scripts/verify-kernel-definitions.py --kb $kb --download`，本地副本用 `--inputs <含 src 的目录>` 替换下载。纯词法、零跳、测试向量，旧版首位 3/10、前五 6/10。首轮开发版首位 6/10、前五 9/10，仍漏 BufferDesc，随后拆出大型类型定义的起始声明。已见样例仅作回归。
- `BufferDesc` 修好后 `BufferAlloc` 又退到第八。恢复语法错误节点下分离的函数签名，词法入口优先展示精确匹配的定义，Release `4b7c3787af81` 首位 10/10。
- 设 `KB_NATIVE_FIXTURES` 为[15 份输入](../kernel-impact.md)的 src 目录，`KB_BUFFER_FIXTURES` 为五文件输入的上层目录（含 src）。运行 `cargo test -p kb-core --lib --locked --offline chunking:: -- --include-ignored`，七项通过。walsender.cpp 522 块、xlog.cpp 1213 块、bufmgr.cpp 461 块。后续补测重载、跨分片定义和超长文件。

# V0.1.1 本地验证记录

日期：2026-10-28。此次历史验收覆盖 PDF 和本地 Embedding。

## 实现范围

- PDF 文本层解析：pdfium-render 0.9.4 / PDFium chromium/7881，内存只读输入；逐页提取，保留文件 SHA-256、版本、物理页码和页内提取文本偏移。对每个声明页面检查加载/文本接口错误。固定 PDFium 构建禁用 V8/JavaScript 和 XFA，整段文档处理串行化。lopdf 0.38.0 仅用于生成自动测试中的临时 PDF。
- 32 MiB/PDF、500 页/PDF、256 KiB 提取文本/页、8 MiB/PDF、2,000 对象/PDF。全扫描 256 MiB，工作空间 25,000 对象。损坏、加密、超限文件明确计数并给出最多 20 条诊断；空白/无文本页报告，不承诺 OCR。
- 真实 CPU Embedding：作者官方 `intfloat/multilingual-e5-small`，提交 `614241f622f53c4eeff9890bdc4f31cfecc418b3`，FP32、384 维。模型 470,268,510 字节、分词器 17,082,730 字节；逐次打开核对固定 SHA-256。
- Rust `ort=2.0.0-rc.10` 调用微软 ONNX Runtime 1.22.0 DLL，CPU 4 个内部线程、1 个跨操作线程，关闭遥测；不使用 Python 推理、模型服务或云端 API。
- 查询/段落使用 E5 对应前缀，注意力均值池化、L2 归一化；超长对象采用 480 Token 窗口、64 Token 重叠，窗口聚合后再次归一化。此长文本策略由本项目定义，随模型身份版本固定。
- 模型配置随不可变索引快照存储；`reembed` 校验来源后构建全新代际，两个派生引擎都成功才切换指针。旧 `test-hash-v1` 工作空间兼容读取，不混用 64/384 维向量。
- 新 CLI 工作空间默认真实模型；旧工作空间保留已发布配置。`--model-dir` 显式选择本地模型，`--embedding test` 显式测试，`status` / 查询报告实际模型与维度。

模型来源与配置见 [固定模型清单](../resources/models/multilingual-e5-small.json)。上游依据：[作者模型卡](https://huggingface.co/intfloat/multilingual-e5-small)、[微软 E5 项目](https://github.com/microsoft/unilm/tree/master/e5)、[ONNX Runtime 1.22.0](https://github.com/microsoft/onnxruntime/releases/tag/v1.22.0)、[pdfium-render](https://docs.rs/pdfium-render/0.9.4/pdfium_render/)。ONNX 运行库档案已核对 SHA-256，并检查 DLL 的 Microsoft Corporation 有效签名。PDFium 使用绑定项目推荐的 [bblanchon 预编译发行 chromium/7881](https://github.com/bblanchon/pdfium-binaries/releases/tag/chromium%2F7881)，非 Google 官方签名包；档案 SHA-256 为 `73cc0de638ac2095e7445bf56a38200a5b7c7ca0e9f4ba144598f2457377ac08`，完整发行许可证位于 `.tools/pdfium/licenses`。

## 复验命令

```powershell
./scripts/setup-local-model.ps1
./scripts/setup-pdfium.ps1
./scripts/build.ps1 -Offline
. ./scripts/enter-dev.ps1
cargo test --workspace --offline --locked
cargo test --workspace --offline --locked real_local_embeddings_rebuild_and_cross_language_retrieval -- --ignored
./scripts/evaluate-retrieval.ps1
cargo clippy --workspace --all-targets --offline --locked -- -D warnings
```

模型准备脚本仅负责开发阶段下载，使用 Python 3.11+ 标准库与系统 curl；模型和运行库下载完成后，CLI 导入/查询不依赖 Python。模型目录绝对路径记录在索引中，移动模型缓存需用 `reembed --model-dir NEW_PATH` 更新配置。

## 使用合成样例复验

```powershell
./scripts/evaluate-retrieval.ps1
```

上述脚本复验真实模型的合成文本检索。PDF 的物理页引用由自动化 PDF 测试覆盖。直接向量命中的 PDF Chunk 应有具体页码，文件和文档容器为 `page=null`。

V0.1.1 人工功能验收通过，专业语料中文召回仍存在偏差。

## 本机实测结果

- Rust 默认测试：17 项通过；真实模型测试默认忽略以便无权重的开发环境也能复验。另已显式运行真实模型测试并通过，覆盖测试→真实模型重建、中文查询召回英文文本、长文本归一化和实际模型状态报告，共 18 项。
- 格式检查和 `clippy --workspace --all-targets -- -D warnings` 通过；Windows Cargo 依赖声明清单已更新，包含构建/开发依赖共 544 个包。
- 固定的 6 篇合成文档、12 道中英文查询：真实模型 Top-1/Top-3 均为 12/12，测试特征散列均为 10/12。结果记录在 `.local/reports/retrieval-quality.json`，不构成领域检索质量基准。
- 经授权的本地样本包含 23 份 PDF，22 份成功导入，合计 248 页、915 个对象。一份超过 500 页限制的 PDF 已跳过并报告。解析和测试索引约 2.79 秒，真实模型重建约 83.38 秒。时间只作当时开发机的观测。
- 真实 E5 工作区采用 384 维向量。重复扫描 22 份文件时复用第 2 代索引。本次没有重新解析 PDF，因此 `pdf_pages` 报告 0 页。
- 英文连接顺序查询的第一条结果为相关论文第 1 页；真实 PDF 图扩展查询使用 2 次批处理，未发现失效或缺失引用。中文专业语料查询仍存在召回偏差：泛化的中文“深度强化学习如何用于查询优化”会优先命中 SQL Server 介绍页；不能把已接入真实模型视为中文领域质量已达标。
- 独立 pypdf 阅读和 Poppler 页面渲染已核对一个返回的物理页，确认引用页与文本主题一致。BestConfig 兼容样本也成功提取 13 页、48 个对象。
- 验收期间读取的 24 份 PDF 在测试前后 SHA-256、长度、修改时间完全一致。旧工作区仍可使用其原测试模型读取。
- 同机独立目录包在 PATH 仅含 Windows 系统目录时，完成 13 页实际 PDF 导入；在无 Python 路径且 HTTPS 代理不可用时，完成真实 PDF 本地模型查询，返回 384 维模型身份与页码。它仍不替代干净 Windows 机器的安装验收。

主要报告：`pdf-ingest.json`、`pdf-reembed.json`、`pdf-reingest.json`、`pdf-search-joinorder-en.json`、`pdf-source-preservation.json`、`v011-pdfium-tests.log`、`v011-real-model-test-final.log`、`v011-package-pdf-ingest.json`，均位于 `.local/reports`。

实测中首版纯 Rust PDF 解析在真实字体/内容流上出现兼容与耗时问题，因此最终采用 PDFium；没有把失败样本改写或修复后再导入。另修复了开发环境重复加载导致 LIB/INCLUDE 重复、原生依赖反复重编译的问题；重复加载后的 PATH/LIB/INCLUDE/LIBPATH 均已核对保持一致。

环境修复后，连续两次缓存构建的 Cargo 编译阶段分别约 0.50 秒、0.47 秒；随后主测试集再次通过。完整原生依赖首次编译仍需更长时间。

## 当前限制

尚未加入扫描件 OCR、Office、版面结构还原、PDF 解析进程隔离或硬执行时间限制。部分字体、双栏、图表、数学公式可能丢失或改变顺序。无文本页面只能报告“无提取文本”，不能证明是扫描件。小规模合成查询与单个真实子目录仅验证本机闭环，不构成大型检索基准或全目录质量结论。GUI、模型缓存管理界面、统一 SQL、正式安装包及干净 Windows 机器验证仍在后续阶段。

# V0.1 目录导入与跨引擎检索验证

日期：2026-10-27。版本：0.1.0。Windows x64，沿用 V0.0 已锁定的引擎组合。

## 自动化结果

`cargo test --workspace --locked --offline`：15 项通过。`cargo clippy --workspace --all-targets --locked --offline -- -D warnings`：通过，零警告。

覆盖范围：

- v1 Catalog 升级 v2 保留原数据；较新版本拒绝打开，失败迁移回滚。
- CLI 导入后，独立进程重新查询、查看状态、重复导入、运行 Baseline。
- 中文/空格目录；原文保持不变；凭据排除；工作空间不得嵌套在源目录中。
- Hash 未变复用；唯一同 Hash 的移动保留 ID；更新增加版本；删除后索引和旧代际回收。
- 源文件在索引后发生变化时，查询不返回失效证据，并报告 `stale_sources`。
- 真实 Ladybug 多对多、共享邻居、重复边去重；缺失 Catalog 元数据过滤/报告及修复。
- 向量写入后中断，旧代际仍可查询；重新打开工作空间后修复并发布。
- 聊天消息落库；全部文件删除后的空代际可查询。
- GB18030、中文超长行分块与偏移；伪装成 Markdown 的二进制；显式文件类型策略。

完整日志位于 `.local/reports/v01-tests-verified.log` 和 `v01-clippy-verified.log`。

独立目录验收包 `.local/packages/smoke-6c24a309949e4ab790b33c57b1682d0f` 在移除开发工具 PATH 后，通过旧版三库冒烟及新版知识查询（18 条证据、两批图扩展）；日志为 `v01-package.log` 与 `v01-package-search.json`。此结果不替代全新 Windows 主机安装验证。

## 合成样例

`fixtures/feature-trace` 导入 `.local/feature-trace`：7 个文件、29 个知识对象。查询 `group_by_root` 经过两批图扩展，结果包含 chunk、document、file、message、symbol，以及路径、行号、Hash、版本、关系方法/置信度。

## 真实目录只读验证

这轮历史验收使用了经授权的本地资料，源文件以只读方式打开。公开版保留汇总指标，复跑请使用合成样例。

本轮使用 `--extensions md,txt` 验证 89 份 Markdown/TXT 文件。

| 项目 | 实测结果 |
|---|---|
| 导入文件 | 89 |
| 知识对象 | 2,494 |
| 超过 2 MiB 的所选类型文件 | 5，跳过 |
| 扩展名/内容不符 | 1 个 .md 实为 ZIP，跳过并报告 |
| 查询“数据库” | 5 个向量候选，两批图扩展，返回 30 条可追溯证据 |
| 失效来源 / 缺失对象 | 0 / 0 |
| 重复导入 | 89 个文件未变，复用 generation 1 |

首次尝试所有支持的文本类型时达到 25,000 对象的保护上限，未发布不完整代际；因此本轮改用明确的 Markdown/TXT 文件类型策略。实际文本查询使用测试向量，不表示论文语义检索质量已验收。

导入前后完整源文件清单各 14,308 个；无新增/删除，所有文件大小与修改时间一致。源文件通过只读句柄打开，未执行其中的代码或 SQL；所有数据库、日志、测试产物均在项目工作区。

最终版本复验时，89 个文件仍全部未变，继续复用 generation 1。

## 人工验收

```powershell
.\target\debug\kb.exe --version
.\target\debug\kb.exe ingest --root fixtures/feature-trace --data-dir .local/feature-trace --embedding test
.\target\debug\kb.exe status --data-dir .local/feature-trace
.\target\debug\kb.exe search "group_by_root" --top-k 5 --limit 20 --data-dir .local/feature-trace
```

结果应包含合成资料路径、行号及文件 Hash/版本，标记 `test_embedding: true`。

V0.2 专用算子/统一 SQL、真实本地 Embedding、PDF/Office 解析和 GUI 尚未实现。用户已选择下一阶段优先 PDF 与真实本地 Embedding，再做统一 SQL。真正的语义质量、性能基准、安装包与全新主机发行仍需后续验收。

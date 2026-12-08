# Feature Trace 合成语料

这组数据完全虚构，不含个人文件或真实聊天。V0.1 已支持通过 `kb ingest --root fixtures/feature-trace --data-dir .local/feature-trace` 导入。

- 两份设计文档、两份代码文件、六条聊天消息，共十个内容条目。
- 两个特性：参数传递（parameter-flow）、批量图扩展（batch-expand）。
- 共享邻居：两个设计都引用 `group_by_root`，不得在不同 root 之间错误去重。
- `ground-truth.json` 是人工关联真值，含一条重复边和一个故意缺失的对象，用于验证去重与悬空对象处理。
- 代码仅作为被索引语料，不纳入 Workspace 或当作生产实现。

后续基准分别运行纯向量路径和相同初始召回的图增强路径；测试向量只能验证执行语义，不能证明语义召回质量。

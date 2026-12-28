# V0.3.2 多模 SQL 与内置 Agent 验证

本阶段使用合成银行数据、现有本地 E5 模型与真实 `deepseek-flash` 接口。方言使用 [当前语法指南](multimodal-sql-agent.md)。

## 三条查询入口

在项目根目录运行以下命令。`fraud-v02` 和 `fraud-hybrid-knowledge` 是 V0.2 合成工作区，可用 [原验证脚本](../scripts/verify-fraud-hybrid.ps1) 准备。查询 Agent 例子只使用这些合成资料。

```powershell
# 手写多模 SQL
.\target\debug\kb.exe sql --data-dir .local/fraud-hybrid-knowledge --fraud-dir .local/fraud-v02 --file fixtures/fraud/fraud-multimodal.sql
.\target\debug\kb.exe sql --fraud-dir .local/fraud-v02 --file fixtures/fraud/shortest-path.sql

# 主 Agent 先取得本体摘要，再把自行生成的 SQL 和参数交给 kb sql
.\target\debug\kb.exe catalog --data-dir .local/fraud-hybrid-knowledge --fraud-dir .local/fraud-v02

# 内置 Agent 生成、校验并本地运行 SQL，结果含 SQL、计划、行与引用
.\target\debug\kb.exe ask --data-dir .local/fraud-hybrid-knowledge --key-file '.local/llm-key.txt' --question '搜索两个酒店退房后押金重复入账的合成案例，返回路径、行号和文件版本'
```

在第一条命令增加 `--mode plan`，能看到 `VectorApplyExec` 的 `s.query_text`、`GraphApplyExec` 的 `h.root_id` 和 `SqliteApplyExec` 的 `g.neighbor_id`。规划可在数据目录尚未创建时执行。图命中来自向量召回的工单映射，样例中的工单映射由合成文件名和 SQLite 对象元数据建立。

## 原版样本的本机结果

- 银行链路返回 165 行。3 条输入预警去重为 2 条文本，一次 LanceDB 请求完成检索。9 条向量命中对应 5 个不同根，在一次 LadybugDB 请求中查图。SQLite 在 5 次回查中共收到 63 个原生键，包含前置行为筛选、工单元数据和邻居特征。图算子的最大输出批为 165 行，SQLite 的最大输出批为 32 行。样例的一次本机耗时约 11.6 秒，含本地 E5 推理，尚缺同语义逐参数和完整物化基线。
- 最短路用例返回 `2, 2, NULL, NULL`。两条相同端点对复用了结果，空参数保留左行；两个不同的非空参数对共一次图查询。另用知识库 `Object` 图查关联 Chunk，将 SQLite 摘要列传给 LanceDB，验证图结果能驱动向量查询。
- 使用真实 DeepSeek API 得到一条含 `$1` 的 SQL，首次校验成功，返回两条合成客服证据，含文件路径、起止行和版本。用三个索引角色验证了摄取、重建修复、状态查询和增量重扫，合成源文件保持完整，重扫从代际 2 发布到代际 3。LLM 只接收指令、语法及结构摘要，源数据行由本机返回。
- 在实际 Tauri 开发版本验证了三引擎计划树、点击算子查看 `h.root_id`、银行示例结果、Catalog 复制和 DeepSeek 自然语言查询。示例索引写入独立测试目录，个人工作区保持原样。
- 默认工作区测试 22 项通过，含参数绑定、重复输入、空匹配、`LEFT JOIN` 语义和只规划验证。真实 E5 在合成银行链路上单独验证。工作区 Clippy 通过。

当前实现支持登记的内置表、索引和图，提供向量文本/数值检索、单边匹配、无权有界最短路和普通主键等值连接的批量回查。更复杂的图模式与关联子查询优化留待进一步扩展。索引 Agent 首版通过 CLI 调用既有任务，模型辅助的实体和关系提取及定时 Agent 任务留在后续阶段。

---
description: 检索 HeteroKB 知识库并引用核对过的原文
---

用 heterokb-query 技能处理本次问题。未给出问题时，请用户补充检索内容并停止，不刷新工具。若 MCP 未连接，引导用户在插件目录运行 `node server.cjs --check` 检查启动程序和工具发现。
先用 heterokb 的 list_libraries 确认范围，用 search_knowledge 检索，再用 get_evidence 回读关键原文。
给出结论、原文摘录和简洁出处，列出库名、文档名和可用的页码或行号。默认省略完整或缩写的 chunk ID。没有可用库时提示使用 /heterokb:hkb-settings。不要改设置或写入记忆。

用户问题

$ARGUMENTS

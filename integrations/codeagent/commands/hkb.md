---
description: 检索 HeteroKB 知识库并引用核对过的原文
---

用 heterokb-query 技能处理本次问题。未给出问题时，请用户补充检索内容。
先用 heterokb 的 list_libraries 确认范围，用 search_knowledge 检索，再用 get_evidence 回读关键原文。
给出结论、原文摘录和版本化出处。没有可用库时提示使用 /hkb-settings。不要改设置或写入记忆。

用户问题

$ARGUMENTS

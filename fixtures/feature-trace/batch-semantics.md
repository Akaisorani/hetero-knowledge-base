# 批量图扩展语义

特性标识：batch-expand。

批量扩展接收多个起点，图结果为 `(root_id, related_id, relation)`。相同 root 下重复返回的边可以去重，不同 root 下的共享邻居必须保留。

第一版只验证一跳有向扩展。增加多跳时，应显式指定方向、最大深度、节点预算和超时，避免无限扇出。

`planner.rs` 的 `group_by_root` 同时服务于本特性与参数传递特性。`retrieval.py` 的 `assemble_evidence` 用于说明如何过滤失效来源；它不是完整的检索实现。

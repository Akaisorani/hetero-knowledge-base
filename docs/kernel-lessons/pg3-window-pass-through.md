# PostgreSQL 分区窗口提前停止后仍投影过期的 lead 结果

**版本**　[17.2 ExecWindowAgg](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/executor/nodeWindowAgg.c#L2221-L2332) → [17 分支修复 9d5ce4f](https://github.com/postgres/postgres/commit/9d5ce4f1a00aae95193b9737c4e8ced7f0aa4aaa)，收录于 [17.3](https://www.postgresql.org/docs/release/17.3/)。

**症状**　按部门分区排序，同时计算 `row_number()` 和 `lead(memo)` 的文本拼接。外层要求行号小于 1。最终零行也可能掩盖投影用到了上一行结果。

**定位**　`lead` 前看使下一行进入缓冲。运行条件首次不成立时，顶层分区窗口切入 `WINDOWAGG_PASSTHROUGH_STRICT` 后直接继续循环，绕过下层窗口已有的槽位清理。严格透传停止保存新行，缓存行仍可在 `ResetExprContext` 后跳过窗口重算却进入 `ExecProject`。此时旧引用型值已不可靠。

**判别与评审**　确认执行计划保留 `Run Condition` 和文本投影。进入任一透传状态时，按 `numfuncs` 清空 `ecxt_aggvalues` 并将 `ecxt_aggnulls` 全置真。保留提前停止及换组恢复逻辑。只套 `count(*)` 可能裁掉目标表达式。对照无分区、单行组及每组保留第一行的结果。

**证据范围**　[投影前探针记录](../measurements/pg-blind.json)中 `pg3/zero` 修前有两个槽未清空，候选和上游文件对照均命中两次干净投影。探针主动报错只证实中间状态错误，无法推断无探针时必然崩溃。未覆盖全部窗口组合。

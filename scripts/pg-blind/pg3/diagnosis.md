# pg3　分区窗口提前停止后的投影仍可见旧结果

## 最早错误与路径

src/backend/executor/nodeWindowAgg.c 的 ExecWindowAgg 在 2297–2331 行处理运行条件首次不成立的状态转换。下层窗口转为 WINDOWAGG_PASSTHROUGH 时清空全部结果和空值标志。顶层分区窗口设为 WINDOWAGG_PASSTHROUGH_STRICT 后立即 continue，跳过清理。两个状态都会停止更新结果，顶层并不保证再无投影。

- utils/adt/windowfuncs.c 98 行后的支持函数声明 row_number 单调递增。optimizer/path/allpaths.c 2422 行附近要求可用的比较操作严格，可把条件作为窗口运行条件。nodeWindowAgg.c 2440–2457 行表明顶层有分区时必须能继续找下一组。每组首行 n 为 1，n < 1 为假。
- lead 默认前看一行。windowfuncs.c 530–570 与 nodeWindowAgg.c 3311 行后的相对定位说明，求首行窗口值时可能已经缓存第二行。1254–1265、1316–1324 行的严格透传只阻止继续存入新行，未清空已缓存的行。
- nodeWindowAgg.c 1032–1074 行在每行上下文中执行窗口函数，多函数场景按需复制引用型结果。下一行 ResetExprContext 后，2221 行的运行状态判断跳过窗口重算，但 2275 行 ExecProject 仍在状态判断外执行。executor/execExprInterp.c 1614–1617 通过 wfuncno 读取 ecxt_aggvalues 和 ecxt_aggnulls。旧标志若仍为非空，文本运算会误用已经失效的旧结果。最后即使没有一行通过，投影也已发生。

这排除了把零行结果当作充分验证的做法。单调性剪枝成立，lead 的前看也是合法行为，无需禁用优化、重置整组缓冲或特判文本拼接。没有 PARTITION BY 且位于顶层时直接 DONE，无需这一转换。

## 候选和影响

把下层已有的全部函数槽清空循环移至两种透传分支共用处，在进入透传时执行一次。用 numfuncs 而非 numaggs，所有槽统一置为 Datum 0 和空标志 true。非顶层仍保留行供更高窗口使用。顶层仍跳到下次迭代。换分区时 2163 行后恢复 RUN 并重算。新增成本仅为顶层每次转入严格透传时按窗口函数数目清空槽。

## 可观测验证

1. 先用 EXPLAIN (VERBOSE, COSTS OFF) 确认窗口具有 Run Condition，输出仍有 lead 和拼接。保留题目原投影，勿只套 count 使其被裁剪。部门中放多行且 id 唯一，备注有非空值。
2. 在隔离调试构建用临时断言，不随候选发布。在状态切为 STRICT 后、continue 前，或下一次 ExecProject 前处于任一透传状态时，对所有 i < winstate->numfuncs 检查 ecxt_aggnulls[i] 为真且 ecxt_aggvalues[i] 为 Datum 0。分别记录状态转换次数和透传投影次数，防止从未命中而误判通过。修前缺失严格透传重置，修后断言应通过。若观测到换组恢复 RUN，则下一组首行必须重新计算。
3. 原题仍应零行。将上界改成 n <= 1，应每组输出一条，标签对应本组第二行，单行组或第二条备注为空时标签为空。补测无分区顶层直接完成、有上层窗口需下层透传、空输入以及不提前结束的全量查询。与先物化完整窗口再外层筛选核对有序结果。以上是源码分析和验证设计，运行由独立环境记录。

## HKB 实测

仅将修前 nodeWindowAgg.c、execExprInterp.c、windowfuncs.c、execnodes.h、allpaths.c 输入独立库，E5 small，top-k 和 limit 为 8，hops 为 0。row_number lead PARTITION BY window condition 在 lexical 首条定位单调性支持函数，hybrid 第二条到达优化器。WindowAgg pass-through stale window function values 在 lexical 第 1、hybrid 第 3 命中 nodeWindowAgg.c 2284–2342 的完整转换。WINDOWAGG_PASSTHROUGH_STRICT ecxt_aggnulls 在 hybrid 第 1、lexical 第 2 命中。词法和混合排序各有优势，明确符号后定位更直接。前看缓存与投影为什么仍执行，需要串读多个函数才能确认。
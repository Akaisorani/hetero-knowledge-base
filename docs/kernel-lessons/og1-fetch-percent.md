# openGauss 百分比取样少一行，小批次甚至返回空集

**版本**　以源码提交为界。[修前 1537dbf 的 nodeLimit.cpp](https://github.com/opengauss-mirror/openGauss-server/blob/1537dbf0c0666172c0fe03fc15a798574ffae717/src/gausskernel/runtime/executor/nodeLimit.cpp#L120-L160) → [上游修复 0531ade](https://github.com/opengauss-mirror/openGauss-server/commit/0531ade8c5ddc991fa16bf602f02ed67bdb4eb26)。

**症状**　`FETCH FIRST ... PERCENT` 在 3 行取 10% 时返回 0 行，5 行取 50% 时返回 2 行。固定取 2 行正常。

**定位**　`recompute_limits` 将百分数转换为 `node->fraction`。`ExecLimit` 统计 `tuple_num` 后把两者乘积直接强转为 `int64`。正小数 0.3 被截为 0，随后进入 `LIMIT_EMPTY`。2.5 被截为 2，导致提前结束。

**判别与评审**　记录乘积及赋给 `node->count` 的整数值。无 OFFSET 也能复现，可先排除跳行影响。上游用 `std::ceil` 对乘积向上取整，两个例子分别应得 1 和 3 行。避免一律加一，4 行取 50% 仍应为 2 行，空输入和 0% 仍为空。核对 100%、定长、OFFSET 和 WITH TIES 的内容及边界。

**反例**　按十进制契约，1000 行取 0.9% 应有 9 行，冻结候选与上游均得到 10 行。原始百分值除以 100 后，相邻的 float8 值可能合并。单改最终取整不能恢复丢失的精度。保留除法前的值、按最短往返十进制算整数商余的实验及其适用范围见[边界复测](../og-blind-evaluation.md)。避免用固定容差压低真正超过边界的请求。

**证据范围**　本地提取执行器函数，以替身提供元组、存储及表达式接口。修前 13 组中 6 组失败，候选 13 组通过。未编译完整服务端，未验证 SQL 解析、磁盘溢写或反向游标。不能据提交号推断所有发行版受影响。

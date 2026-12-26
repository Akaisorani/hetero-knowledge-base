# PostgreSQL 连续时间戳中 SS 吞掉 FF3 的毫秒数字

**版本**　[17.2 格式表](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/formatting.c#L785-L854) → [17 分支修复 765f76d](https://github.com/postgres/postgres/commit/765f76d8cd9911eaae12aa958811e28fe2040dd9)，收录于 [17.3](https://www.postgresql.org/docs/release/17.3/)。

**症状**　`to_timestamp('20241023071549123','YYYYMMDDHH24MISSFF3')` 报时间字段越界，SQLSTATE 为 `22008`。在秒和毫秒之间加小数点并相应调整模板后可解析。

**定位**　`formatting.c` 把 `FF1` 至 `FF6` 及小写形式的 `is_digit` 标为假。第 793 行的 `DCH_FF3` 对应 FF3。`is_next_separator` 判断下一项为分隔，于是 [from_char_parse_int_len](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/formatting.c#L2479-L2522) 让 `strtol` 从 SS 一直读到数字串末尾。秒值在小数秒换算之前就变成了 49123。

**判别与评审**　观察 SS 读取后指针是否停在 123 前。修复十二项数字标记，保留原有字段宽度和精度换算。分别检查大小写、1 至 6 位精度、`SS.FF3`、`SSMS` 和 `SSUS`。非法 65 秒仍应拒绝。还要防止不足位数时两个字段被悄悄合并。

**证据范围**　[差分实测](../measurements/pg-blind.json) 中 `pg1/FF3` 的候选和上游文件对照均输出 `2024-10-23 07:15:49.123000`。另查 `pg1/silent`，输入末尾的 012 在修前被读为 12 秒，修复后得到 1.2 秒。只检查报错会漏掉这类错误。测试基于 17.2 构建，未覆盖任意格式修饰符或时区组合。

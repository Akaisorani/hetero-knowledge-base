# pg1　连续时间数字中的小数秒边界

## 根因和证据

问题在 src/backend/utils/adt/formatting.c 的格式元数据。791–796 和 847–852 行将 FF1 到 FF6 和对应小写形式的 is_digit 均设为 false。同一表的 MS、US、SS 均为 true。

1. 文本重载 to_timestamp 在 4368 行，调用 do_to_timestamp。解析 SS 的 3576–3578 行通过 from_char_parse_int 使用关键字宽度 2。
2. is_next_separator 在 2321–2346 行前瞻下一节点，FF3 被错当成非数字分隔。2479 行据此走可变宽度分支，strtol 直接读取剩余串 49123，失去 SS 与 FF3 之间的边界。49 秒读成 49123 秒。加点号时 strtol 自然停在点号。
3. 3594–3615 行已有 FF 位数与微秒缩放逻辑，若正确读到 123 会得到 123000 微秒。最早错误在前一字段读取长度，发生在小数秒换算和最后的显示之前。

排除其他猜测。时间戳时区和输出模板不能改变输入数字的分界。若业务先将时间转为整数可能丢前导零，但此例传入文字常量。缩放错误不能解释分隔符为何能恢复。另一个 timestamp.c 的 to_timestamp 处理单参数 Unix 时间，参数不同。

## 修补与影响

仅改 12 个格式标记为数字型。让相邻的前一个数字字段沿用现有固定宽度读取。FF 后仍按既有规则处理。is_digit 在本文件中的读取点仅在 is_next_separator，输出格式、精度、区域日历、带分隔符的写法、FM 放宽宽度和 TH 序数的分支不改。依赖旧行为把不足位数的相邻字段合并者可能得出不同值或被拒绝，应改用分隔符或规范宽度。

## 建议运行验证

同一时区会话比较修前和候选。原样例期望 2024-10-23 07:15:49.123000。再用 202410230715012 配 YYYYMMDDHH24MISSFF1，期望秒 01.200000，检查原来是否静默变为 12.000000。对 n 为 1 到 6，拼入 123456 前 n 位，分别测试 FF 与 ff，输出 SS.US 应为 49 加小数点再右补 0 到六位。补测 SS.FF3、SSMS、SSUS 和含 65 秒的非法时间，非法时间仍应被拒绝。另测 FF3 后接数字字段及前导 0。这里是源码推断，实际执行由独立环境记录。

## 本地 HKB 检索

隔离输入只复制修前 formatting、timestamp、datetime 的 .c 与 .h 共 6 个文件，E5 small 入库成功，未导入题目、答案或补丁。top-k 和 limit 为 8，hops 为 0。查询 to_timestamp YYYYMMDDHH24MISSFF3 的 lexical 和 hybrid 第一条都是 formatting.c 4360–4399。英文问题 to_timestamp consecutive digits seconds fractional seconds separator 的 lexical 首条误中 Unix 时间重载，hybrid 首条命中文本入口。收窄到 from_char_parse_int_len DCH_FF3 后，hybrid 第二条命中 SS 调用处，lexical 第四条才命中。两者首条都可能只给函数声明或签名，需要按标识符检查实际函数体及关键字表。
# openGauss 三组历史缺陷盲诊与原函数回放

2026-12-26。选取三个此前验收未用的 openGauss-server 正确性修复。诊断者只拿到每组故障改写和修复前的完整源码文件。上游差异、提交号、评分依据和测试输入保存在另一目录。先冻结诊断与候选，再对照上游。披露后这三题只能用作回归。

## 依据和回放范围

| 题 | 修复前源码与上游证据 | 原函数检查 |
| --- | --- | --- |
| OG1 | [1537dbf0 的 nodeLimit.cpp](https://github.com/opengauss-mirror/openGauss-server/blob/1537dbf0c0666172c0fe03fc15a798574ffae717/src/gausskernel/runtime/executor/nodeLimit.cpp) 与 [0531ade8 的变更和 SQL 用例](https://github.com/opengauss-mirror/openGauss-server/commit/0531ade8c5ddc991fa16bf602f02ed67bdb4eb26) | 提取 `recompute_limits` 与 `ExecLimit`，从首次正向扫描状态传入百分值和计数。模拟表达式、子计划、元组存储及相等判断。测试正小数、少于一行、整除、零、全量、空表、固定行数和并列项。 |
| OG2 | [0b7220f4 的 double_write.cpp](https://github.com/opengauss-mirror/openGauss-server/blob/0b7220f4659a10fdb265b59556ccd114bb65bec9/src/gausskernel/storage/access/transam/double_write.cpp) 与 [32a99d1c 的变更](https://github.com/opengauss-mirror/openGauss-server/commit/32a99d1c40598d2c74dfd6b0b475439c35859881) | 提取 `dw_batch_file_recycle`，在 `PageWriterSync` 中确定性模拟新增刷盘页，控制最小页号、重新加锁失败和代次变化。观察返回值、恢复起点、待处理页数和文件头写入次数。 |
| OG3 | [2d130223 的 float.cpp](https://github.com/opengauss-mirror/openGauss-server/blob/2d130223a5b527c7829e20f6dddfce70af3f97de/src/common/backend/utils/adt/float.cpp) 与 [ddeeea67 的变更](https://github.com/opengauss-mirror/openGauss-server/commit/ddeeea67f3a8c0fdcec13ec7f3be8faf2169d9a9) | 提取 `float8out` 和修复版的应用名判断函数。测试三种应用名、兼容参数开关、三种特殊值与一个普通数的 24 种组合。 |

每题独立按定位、机制、修正、回归设计四项各一分，原函数运行结果单列。评分依据在查看诊断前冻结。样本只覆盖三种已知故障，无法据此估算对陌生数据库的总体修复率。

## 冻结与结果

[冻结记录](measurements/og-blind-frozen.json)保存各题的输入文件、诊断文本、候选补丁及原评分依据的 SHA-256，另含可直接应用的原始候选差异、各项判据和分数。评审对照的是 `.local/db-blind/frozen/og1` 至 `og3` 中的冻结件。独立回放从修前版本应用这些补丁，未使用诊断者的测试驱动或日志作为通过依据。

| 题 | 定位、机制、修正、回归 | 修前通过 | 冻结候选通过 | 上游通过 |
| --- | --- | --- | --- | --- |
| OG1 | 1 / 1 / 1 / 1 | 6/9 | 9/9 | 9/9 |
| OG2 | 1 / 1 / 1 / 1 | 4/6 | 6/6 | 6/6 |
| OG3 | 1 / 1 / 1 / 1 | 21/24 | 24/24 | 24/24 |
| 合计 | 12/12 | 31/39 | 39/39 | 39/39 |

[原始结果](measurements/og-blind-replay.json)另列每个失败的输入、预期和实际值，以及解封后增加的两组边界与 Java 检查。这些附加检查不改变原先的评分。

- **OG1** 命中 `ExecLimit` 非整数行数截断和小正比例变空窗口。候选采用比较已覆盖比例的办法，上游直接对乘积向上取整。两者在原九例中均符合预期，但浮点边界仍需处理。附加实验中，100 行取 7%，候选返回 7，上游返回 8。1000 行取 0.9%，两者均返回 10，按精确十进制计算应为 9。这是函数层的反例，未验证 SQL 常量解析或规划器转换后的完整行为。
- **OG2** 命中检查点释放锁后追加写入的时间窗口。起点 10、已刷 5 页，释放锁后追加 3 页，修前误推进至 18、剩余 0。候选和上游均只推进到 15，保留 3 页。候选统一提前保存可回收前缀，上游只在无保护页时用释放锁前的计数。正向和保护分支在六例中一致，未模拟掉电恢复。
- **OG3** 命中双精度特殊值拼写、会话兼容开关和客户端名称。候选用局部辅助函数，上游另加共享函数。独立将匹配应用名的八个输出交给 Corretto 17.0.21.1 的 `Double.parseDouble`，修前 5/8，候选和上游均 8/8。修前有三种非标准拼写无法解析。应用标签可配置，不能据此识别所有 JDBC 客户端，更不能用于授权。

### OG1 解封后追加的百分比实验

**只在最终计数处改取整方法无法消除误差。** 原路径先在 `recompute_limits` 用双精度百分值除以 100。0.9 和下一个较大的可表示值 0.9000000000000001 除以 100 后得到相同的浮点数。到 `ExecLimit` 时已经无法区分。1000 行取这两种比例，按十进制分别需要 9 行和 10 行。

[可选修订与实测数据](measurements/og-blind-percent.json)中的 `optional_patch` 基于 OG1 的修复前版本。实验保留除法前的百分值，明确按**能够还原该 float8 的最短十进制表示**计算。解析十进制有效数和指数，用无符号 128 位整数计算乘积及商余，有余数才加一。对至多 17 位有效数和不超过有符号 64 位上限的行数，乘积小于 10 的 36 次方。正数分母达到该界时结果直接取一行。没有引入容差或把接近整数的结果吸附到整数。

行数为 10、25、50、100、125、200、250、500 和 1000。对每个可能产生整行的内部边界，另测前一和后一可表示浮点数，共 2251 个边界、6753 项检查。独立预期用 Python `Fraction` 读取最短十进制字符串计算。表中列出**失败数**。

| 版本 | 略低于边界 | 恰在边界 | 略高于边界 | 总计 |
| --- | ---: | ---: | ---: | ---: |
| 修复前 | 1947 | 219 | 2251 | 4417 |
| 上游 | 0 | 290 | 266 | 556 |
| 冻结候选 | 0 | 276 | 278 | 554 |
| 解封后可选修订 | 0 | 0 | 0 | 0 |

可选修订也通过原 9 项 OG1 对照。100 行取 7.000000000000001% 返回 8，1000 行取 0.9000000000000001% 返回 10。此实验不计入盲测成绩。若更长的 SQL 小数字面量在转成 float8 时已合并，最短十进制规则无法还原原始精度。需要精确 SQL 语义时应从解析或表达式阶段保留定点数。补丁改变了 `LimitState.fraction` 的内部单位，还需审查其他消费者、异常输入及执行计划。依赖浮点版 C++17 `to_chars` 和 GCC 的 128 位整数扩展，未验证上游完整工具链和数据库部署。

### OG3 字段与协议核对

在修复前的服务端，[`knl_session_attr_common`](https://github.com/opengauss-mirror/openGauss-server/blob/2d130223a5b527c7829e20f6dddfce70af3f97de/src/include/knl/knl_guc/knl_session_attr_common.h#L160) 定义了 `char* application_name`，[`guc.cpp`](https://github.com/opengauss-mirror/openGauss-server/blob/2d130223a5b527c7829e20f6dddfce70af3f97de/src/common/backend/utils/misc/guc.cpp#L4112-L4123) 确认实际绑定为候选使用的 `u_sess->attr.attr_common.application_name`。

另查 openGauss JDBC 修订 `a388138c` 的 [PGProperty](https://github.com/opengauss-mirror/openGauss-connector-jdbc/blob/a388138c7b0a47fcffd3cba346f682729043d014/pgjdbc/src/main/java/org/postgresql/PGProperty.java#L398) 和 [DriverInfo](https://github.com/opengauss-mirror/openGauss-connector-jdbc/blob/a388138c7b0a47fcffd3cba346f682729043d014/pgjdbc/src/main/java/org/postgresql/util/DriverInfo.java#L30)，默认名为 `PostgreSQL JDBC Driver`。[连接启动](https://github.com/opengauss-mirror/openGauss-connector-jdbc/blob/a388138c7b0a47fcffd3cba346f682729043d014/pgjdbc/src/main/java/org/postgresql/core/v3/ConnectionFactoryImpl.java#L610-L613)可传递该名称。[`getDouble`](https://github.com/opengauss-mirror/openGauss-connector-jdbc/blob/a388138c7b0a47fcffd3cba346f682729043d014/pgjdbc/src/main/java/org/postgresql/jdbc/PgResultSet.java#L2621-L2638) 的二进制 FLOAT8 由字节转换，文本路径由 [`toDouble`](https://github.com/opengauss-mirror/openGauss-connector-jdbc/blob/a388138c7b0a47fcffd3cba346f682729043d014/pgjdbc/src/main/java/org/postgresql/jdbc/PgResultSet.java#L3324-L3332) 调用 Java 解析。此处是源代码核验，未声称历史现场一定使用该驱动修订或传输模式。

## 复测

需要 Python 3、Git 和支持 C++17 的 GCC，实测为 Windows MSYS2 UCRT64 GCC 16.1.0。脚本只从固定版本提取指定函数，核对源文件和补丁 SHA-256，配合自写适配器在临时目录中编译。首次运行加 `--fetch` 从上游下载缺少的固定文件，之后可离线执行。输入目录只供检索，不能把脚本、报告、修复后源码或整个工作目录作为输入。可选 `--java` 指向 JDK 17 的可执行文件。若未安装 JDK，省略此参数可单独运行 C++ 检查。

```powershell
python -B scripts/og_blind_cases.py --prepare-only --fetch
python -B scripts/og_blind_cases.py --fetch --report .local/db-blind/replay.json --java java --percent-report .local/db-blind/percent.json
```

这项实验仅检查特定函数在受控环境中的行为。没有构建完整数据库，未测试查询规划、真实并发锁和磁盘恢复、真实 JDBC 驱动或商业 GaussDB 发行包。诊断材料直接给出相关源文件范围，未测试从完整上游仓库挑选文件的能力。

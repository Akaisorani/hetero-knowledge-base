# PostgreSQL 17.2 历史缺陷盲测

三份独立候选都改到了上游修复的同一处逻辑。最有区分度的是第三题。查询正确地返回零行时，窗口执行器仍可能把过期结果交给投影表达式。只比行数无法检出这个问题。

[PostgreSQL 17.3 发布说明](https://www.postgresql.org/docs/release/17.3/)于 2025 年 2 月 13 日列出了这三项修复。下文的上游链接均在候选冻结后核对。文中的 SQL 输出是验收判据，实际运行以差分复测记录为准。

## 隔离和对照

- 出题方按真实历史问题改写业务场景，提供最小 SQL 与症状。诊断 Agent 只查阅题目以及 [REL_17_2 源码](https://github.com/postgres/postgres/tree/REL_17_2/src)中的 `backend`、`include`。盲诊期间禁止联网、读取 Git 历史、其他版本、发布说明、上游测试和答案。逐题写出诊断与补丁并冻结，三题均冻结后才解除隔离。
- 每题单独建 HKB 库。候选文件先由诊断 Agent 结合 SQL 入口、源码文件名和符号搜索选出，只复制修前 C 源码及头文件到检索输入。题目、预期、补丁、诊断和修后文件都在库外。盲测限制了本轮可读材料，无法证明模型训练时没见过公开缺陷。
- [差分脚本](../scripts/pg_blind_replay.py)以 17.2 源树为共同基础，比较修前、应用独立补丁、替换三个同名 17.3 文件三种构建。第三种只能说明这三个上游文件在此环境中的表现。脚本会暂时改写源文件并重编，须使用独立的构建树。

| 题号 | 独立补丁 SHA-256 前 12 位 | 修前文件 | 候选文件 | 17.3 文件 | 差异核对 |
| --- | --- | --- | --- | --- | --- |
| pg1 | `ddd98c439d53` | `c58006beb2b1` | `9645216c6ea5` | `9a689d565b61` | 数字标记全部一致，上游另加枚举顺序注释并调整空白 |
| pg2 | `aa39f6855634` | `370743b20537` | `8890167fbfb6` | `612fbe993fa1` | 目标分支仅空行不同。上游文件另含集合操作、JSON 和 XML 的反向生成改动 |
| pg3 | `4325717f7ca2` | `7ae768dce1a0` | `c5b47b1da70f` | `ce9c05cf89d8` | 清空时机和循环一致，注释及单语句分支大括号不同 |

文件列同样给出 SHA-256 前 12 位，基于 LF 原始字节，未计入运行时观测代码。三份独立补丁均在对应修前副本通过 `git apply --check`。逐段核对的对象是本题涉及的分支，三个完整文件的字节均与 17.3 有差异。

## 实机结果与复现

在 Windows x64 本机用 MSVC 编译 PostgreSQL 17.2。三种构建分别用新的本地临时集群，仅监听环回地址，随机端口与随机密码。每项独立连接并回滚。原始输出、诊断与补丁哈希、三个源文件及探针和用例矩阵摘要见[实测记录](measurements/pg-blind.json)。同一位诊断 Agent 完成三题，隔离通过任务分工与目录约定执行，没有操作系统级盲测沙箱。

| 检查 | 修前通过 | 冻结候选通过 | 17.3 文件对照通过 | 可区分的故障 |
| --- | ---: | ---: | ---: | --- |
| 格式化 | 4/17 | 17/17 | 17/17 | 12 个连续数字格式报 22008。另有一次静默误读，预期 01.200000 却返回 12.000000 |
| 域约束 | 5/8 | 8/8 | 8/8 | 目录已写入，3 条建域或加约束路径在反解析时报 XX000，类型为 n |
| 分区窗口 | 5/8 | 8/8 | 8/8 | 3 条查询投影前仍有旧槽，探针主动报错。单行组、非分组及多层窗口等对照通过 |
| 合计 | 14/33 | 33/33 | 33/33 | 同一回归矩阵共 99 次执行 |

最初预期将 lead 换成 lag 会避开后续投影，三种构建都否定了这个假设。修前仍有一个槽未清空，两个修复构建各命中两次干净投影。因此将它作为**解封后追加**的触发项，并保留无分区和单行组作负对照。窗口探针在严格透传模式下、投影前同时检查 Datum 为零与 NULL 标志，记录命中次数。未复现无探针崩溃。33 项含解封后扩展与修订，不能称为预注册的 33 道盲题。

复跑使用独立工作目录，准备[官方 17.2 源码包](https://ftp.postgresql.org/pub/source/v17.2/postgresql-17.2.tar.bz2)并校验[官方 SHA-256](https://ftp.postgresql.org/pub/source/v17.2/postgresql-17.2.tar.bz2.sha256)。本机用 VS 开发环境、Python、Meson、Ninja、Git、Perl、Flex 和 Bison。令 `$repo` 为知识库仓库绝对路径。在一次性目录中解开源码包后运行下列命令。脚本验证 6 个源码文件的 LF 原始字节，临时改写 3 个提取目录内的文件，最后恢复并重编。请勿指向开发中的源码树。Windows 下 Git 的 MSYS 版 Perl 可能改写 dumpbin 参数，构建时关闭自动路径转换。

```powershell
$env:CC = 'cl'
$env:MSYS2_ARG_CONV_EXCL = '*'
$env:MSYS_NO_PATHCONV = '1'
meson setup b postgresql-17.2 --prefix="$pwd\install" -Dauto_features=disabled -Dssl=none -Dbuildtype=debug -Doptimization=0 -Ddebug=false
ninja -C b -j 8 install
New-Item -ItemType Directory upstream
foreach ($file in 'utils/adt/formatting.c','utils/adt/ruleutils.c','executor/nodeWindowAgg.c') {
    Invoke-WebRequest "https://raw.githubusercontent.com/postgres/postgres/REL_17_3/src/backend/$file" -OutFile (Join-Path upstream (Split-Path $file -Leaf))
}
python "$repo/scripts/pg_blind_replay.py" --source postgresql-17.2 --build b --install install --upstream upstream --cases "$repo/scripts/pg-blind" --report replay.json
```

## pg1　连续时间数字被前一个字段读走

```sql
SELECT to_char(
    to_timestamp('20241023071549123', 'YYYYMMDDHH24MISSFF3'),
    'YYYY-MM-DD HH24:MI:SS.US'
);
```

应输出 `2024-10-23 07:15:49.123000`。修前 `SS` 读到 `49123` 秒，触发时间范围错误。改为 `49.123` 配 `SS.FF3` 时，小数点恰好让整数转换停在正确位置。

[格式关键字表](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/formatting.c#L785-L854)将 `FF1` 到 `FF6` 及小写形式都标成非数字。[分隔判断](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/formatting.c#L2321-L2346)因此让[整数读取](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/formatting.c#L2479-L2522)走了可变宽度分支。错误发生在处理小数秒之前。候选只将十二个标记改为数字，保留已有的位数和微秒换算逻辑，与 [Tom Lane 的 17 分支提交 765f76d](https://github.com/postgres/postgres/commit/765f76d8cd9911eaae12aa958811e28fe2040dd9)一致。

回归需覆盖大小写和六种精度。分隔符、`SSMS`、`SSUS` 仍应得到正确结果，非法的 65 秒仍应拒绝。还可用 `012` 配 `SSFF1` 区分应得的 `01.200000` 与误读为 12 秒的静默错误。

## pg2　域约束能写入，却无法还原 SQL

```sql
CREATE DOMAIN ticket_id AS integer;
ALTER DOMAIN ticket_id ADD CONSTRAINT ticket_required NOT NULL;
SELECT conname, pg_get_constraintdef(oid)
FROM pg_constraint WHERE contypid = 'ticket_id'::regtype;
```

预期一行 `ticket_required | NOT NULL`。可先单独查询 `conname, contype, conrelid = 0`，应为 `ticket_required | n | t`。这一步区分了建域失败和读取定义失败。

[域命令处理](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/commands/typecmds.c#L3004-L3021)调用[约束写入函数](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/commands/typecmds.c#L3665-L3734)，用域 OID 和 [CONSTRAINT_NOTNULL](https://github.com/postgres/postgres/blob/REL_17_2/src/include/catalog/pg_constraint.h#L186) 存储记录。[反向生成函数](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/ruleutils.c#L2173-L2563)缺少该类型，落入 `invalid constraint type "n"`。将它解释为 CHECK 会错误地要求表达式。候选只补一条输出 `NOT NULL` 的分支，与 [Álvaro Herrera 的 17 分支提交 6e79358](https://github.com/postgres/postgres/commit/6e793582bc663fb7652834170be8902b982b7bcb)一致。

应同时检查建域时直接声明、`SET NOT NULL`、命名约束，以及单参数和美化输出两种入口。负例要求原有 CHECK 可读，非空域仍拒绝 NULL，删除非空限制后记录消失。

## pg3　窗口提前停止后，缓存行仍可能被投影

```sql
CREATE TEMP TABLE payroll AS
SELECT dept, id, dept::text || id::text AS memo
FROM generate_series(1, 2) dept, generate_series(1, 4) id;

SELECT * FROM (
    SELECT row_number() OVER w AS n,
           lead(memo) OVER w || ' / next' AS label
    FROM payroll WINDOW w AS (PARTITION BY dept ORDER BY id)
) s WHERE n < 1;
```

结果应为空。把外层条件换成 `n <= 1 ORDER BY label`，应依次得到 `1 | 12 / next` 和 `1 | 22 / next`。保留原始投影并确认计划中存在 `WindowAgg` 与 `Run Condition`。仅对外层计数可能让优化器移除关键表达式。

1. [row_number 的单调性](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/windowfuncs.c#L94-L110)允许执行器在本组不再可能满足条件时停止计算窗口值。[lead 前看一行](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/utils/adt/windowfuncs.c#L528-L571)会让下一行提前进入缓冲区。
2. [严格透传](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/executor/nodeWindowAgg.c#L1253-L1324)停止保存后续新行，已有缓存行仍可进入下一轮。执行器重置每行上下文，跳过窗口重算，随后仍会[调用 ExecProject](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/executor/nodeWindowAgg.c#L2174-L2285)。[表达式解释器](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/executor/execExprInterp.c#L1609-L1619)按槽位读取结果与空值标志。
3. [修前状态切换](https://github.com/postgres/postgres/blob/REL_17_2/src/backend/executor/nodeWindowAgg.c#L2297-L2332)只在下层窗口进入普通透传时清空结果。顶层分区窗口转入严格透传后直接继续循环，旧引用型结果仍可能被当作有效值。候选把原有清空循环提到两条分支共有的入口，与 [David Rowley 的 17 分支提交 9d5ce4f](https://github.com/postgres/postgres/commit/9d5ce4f1a00aae95193b9737c4e8ced7f0aa4aaa)一致。

验证要观察投影前的窗口槽位。进入透传后，应将每个槽的值置零并标成 NULL。需记录探针实际命中，区分「检查到槽位满足条件」和「查询根本没走到该状态」。探针主动报错只表明中间状态不满足约束，不能据此声称原始程序必然崩溃或一定输出了错误行。

## HKB 实际帮助和局限

使用本地 `kb.exe`、`multilingual-e5-small`，每题以 3 个检索表达式分别运行 `lexical` 与 `hybrid`，`top-k=8`、`limit=8`、`hops=0`。以下是对相同问题的排名观察，名次从 1 开始。

| 输入范围 | 检索表达式 | 词法与混合检索观察 |
| --- | --- | --- |
| pg1，formatting、timestamp、datetime 三对源码和头文件 | `to_timestamp consecutive digits seconds fractional seconds separator` | 词法首条为单参数 Unix 时间重载，混合首条为正确的文本入口 |
| 同上 | `from_char_parse_int_len DCH_FF3` | 秒字段调用处在词法第 4、混合第 2，首条都只有函数声明或签名 |
| pg2，typecmds.c、pg_constraint.c/.h、ruleutils.c、utility.c | `ALTER DOMAIN ADD CONSTRAINT NOT NULL pg_get_constraintdef` | 两者首条均到读取入口，混合第 3 直接给出写入函数 |
| 同上 | `pg_get_constraintdef_worker CONSTRAINT_NOTNULL` | 两者首条都是类型宏。核实分支缺失必须检查完整 switch |
| pg3，nodeWindowAgg.c、execExprInterp.c、windowfuncs.c、execnodes.h、allpaths.c | `WindowAgg pass-through stale window function values` | 状态转换代码在词法第 1、混合第 3 |
| 同上 | `WINDOWAGG_PASSTHROUGH_STRICT ecxt_aggnulls` | 同一代码在词法第 2、混合第 1 |

这些查询包含诊断过程中已经发现的符号。小范围库里命中执行分支，不能推断全仓首次检索也能命中。Agent 同时使用了目录内符号搜索、完整源码阅读和静态推理，缺少不使用 HKB 的对照组。不能把三题修复归因于检索器，也不能据此估算企业线上修复率。

下一轮可在完整修前仓库中只给业务症状，分别记录定位正确重载、到达函数体、找齐写入和读取两端、提出可判错断言、补丁独立运行通过五个阶段。优先验证同名重载区分、签名跳转函数体、跨文件读写关联，以及能否返回完整分支来核对缺失的枚举项。

尚未覆盖所有格式修饰符、完整迁移工具导出导入、上下层多个窗口的所有组合、JIT 开关、磁盘溢写、全部 PostgreSQL 上游回归和多平台兼容性。

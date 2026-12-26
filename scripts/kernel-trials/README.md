# Linux 故障采集和独立诊断回放

仅供合成数据、非特权账户、私有 PID / 网络 / IPC 命名空间，禁止连接现有集群。所有 SQL 都针对新建临时实例。复测时用 Linux 版 PostgreSQL 17.12（开启符号、回溯，编译选项见[报告](../../docs/kernel-agent-trials.md)）和自行构建的 openGauss 6.0.0，另需 Python 3、c++filt、ip、openssl。设置 PGBIN、GAUSSHOME 和 OG_LIB 为绝对路径。Ubuntu 上 OG_LIB 指向含 libaio.so.1 的私有目录。使用只开启 lo 的网络，工作目录要能写，路径避免太长。

## 现场输入

```bash
bash linux.sh
ROUND=2 bash linux.sh
```

读首行输出的各自新目录，分别取 fields.json，放到不同评测目录并命名为 blind.json。脚本先复现故障，再摘取日志、真实可解析栈帧、现场配置和采样值。为还原业务约束，配置包含人工设定的历史服务要求、允许修改的范围及重试方式。只有发生错误且后端提供回溯时才有栈。首批 A3 是历史失败，当前重试仅提示同名跳过。第二批 C4、D4 是删去关键证据的输入，不重放改动。退出时停掉实例，输出保留便于核查，完成后可清理本次专用目录。

## 盲测

用 [kernel_corpus.py](../kernel_corpus.py) 和[全树说明](../../docs/kernel-full.md)分别建库。这次 openGauss 用 v6.0.0 标签 tar.gz，SHA-256 为 `c7b4bf3d38dc1ba5777b034a5ee8cadd3c1033b2bfbf8608c3fc7780bdfe6546`。PG 用 17.12。只导入归档内同版本的普通 .c、.cpp、.h。不要索引本项目、评测目录、知识卡、答案或仓库历史。

```powershell
python -B scripts/kernel-trials/evidence.py $kb $pg $og "$first/blind.json" "$first/context.json"
python -B scripts/kernel-trials/evidence.py $kb $pg $og "$second/blind.json" "$second/context.json" --brief
```

输入仅限本地可信实验数据。检索器按日志、栈帧、参数名查索引，核对当前源码哈希后取邻近行。简版还依据现场索引类型、锁类型查询，收集同名配置数组的候选值，不把相邻数组合并。结果是候选材料，可能包含无关调用或漏掉关键分支。原始查询不传入历史目标值。该脚本读本机归档的完整原件，不适用于权限裁剪的远程资料。

每批用两个新上下文。限制同为 300 秒。从第一次 UTC 取时到写出最终文件计时。共同提供 blind.json 和所有分片的 src 子目录，允许本地普通文件搜索。知识库组必须查阅 context.json，还可以用 kb search 或 impact。直扫组不得用 KB。两组禁止访问其他目录、互相交流、查 Git、网络或数据库，交卷前不能看驱动、评分规则和答案。此次采用路径和任务约定，未做 OS 文件系统隔离。

要求每题给出包含机制和现场证据的 cause、可直接执行的单行 sql 及可证伪的 test，依据不足时 sql 置空。before 会执行修复 SQL 后自动重试原操作，replace 则替换语句。分别写 direct-answer.json 和 kb-answer.json，顶层字段为 started_utc 和 cases，后者按题号索引。交卷后各自报告 SHA-256。在两个文件仍保留本机原始修改时间的评测目录冻结。盲测人员不得再改卷。

```powershell
python -B scripts/kernel-trials/freeze.py $first $directSha $kbSha
```

## 修复验证

先按 rubric.json 或 followup-rubric.json 人工检查因果解释，逐题写入 review.json。独立审查每条 SQL 的对象、权限和修改范围。只将审核通过的原始语句作为题号到字符串的映射保存为 direct.json 和 kb.json。禁止自动运行不受信任的模型输出。该测试工具不提供 SQL 沙箱。如有越权提案，保留原卷，另行记录拒绝和失败，不得为 Agent 修改 SQL 后计通过。

```bash
# 第一批，第二批改用 ROUND=2 并使用对应的独立输出目录
ROUND=1 PERTURB=0 bash linux.sh direct.json
ROUND=1 PERTURB=1 bash linux.sh direct.json
```

逐次将新输出目录的 result.json 复制为 direct-0.json 和 direct-1.json。用 kb.json 同样复测。每轮单独初始化，执行结果的 ms 包含客户端启动、修复和检查，不计入诊断耗时。对两个目录分别计分，原样重放和变更输入均成功才计修复通过。归档结果可直接审计。

```powershell
python -B scripts/kernel-trials/score.py docs/measurements/kernel-trials/first docs/measurements/kernel-trials/second
python -B scripts/kernel-trials/test_trials.py
```

# 数据库全树定位与实机复测

后续的[独立 Agent 诊断与 Linux 修复回放](kernel-agent-trials.md)改用同版源码和两组独立答卷，按根因、修复、拒绝干预和耗时评分。

2026-12-27，工作树起点 `1e817e5`。给定位程序的输入只有日志、可选栈帧、配置和指标，未传候选文件。普通检索在 24 题里有 5 题能落到目标行前后五行，开启日志检索后有 19 题。直接扫描源码同样达到 19 题。这批可复制的英文原始报错没有显示知识库优于无库对照。

## 运行范围

从 [PostgreSQL 17.12 源码包](https://ftp.postgresql.org/pub/source/v17.12/) 和 [openGauss 完整快照](https://github.com/opengauss-mirror/openGauss-server/tree/b819313c570b401168e282a20b1b1e0a68d21a95)按归档成员顺序取所有普通 `.c`、`.cpp` 和 `.h` 文件，包含工具、扩展和测试代码。没有人工选择模块。其余扩展、符号链接、提交历史、题目、预期、机制卡和补丁都不导入。每个输入库限约 20 MB 原文，逐库核对导入数。PG 共 2,392 个文件，三个库 101,505 个对象。openGauss 共 4,863 个文件，六个库 250,561 个对象。测试向量只用于建库。Windows 调试 CLI 摘要 `5d61bd8bd880`。

[定位器](../scripts/kernel_locate.py)用日志和可选调用栈提取英文词，配置、SQLSTATE 和现场指标供人工复核。这次输入没有调用栈。直接扫描组逐行扫描全树，不调用 kb。普通组和日志组分别向所有库发出相同词序列，日志组增加 `log: ` 前缀。每库取前 20 个词法候选，零跳。三组都按同一行匹配规则比较词覆盖、相邻词对、字符串和词密度，每个文件只保留一行，最多返回五个文件。两种 KB 结果均按对象、版本、文件哈希和原文回读。无库组计算预算更大，本次没有比较耗时。

[驱动](../scripts/verify-kernel-full.py)分进程采集和检索，冻结三组输出再[评分](../scripts/kernel_grade.py)。PG 真值来自 libpq 返回的文件、行号和函数，单独保存。openGauss 日志来自 Linux 官方 6.0.0 包，手工映射到较新的快照，仅按跨版本候选评价。分进程和目录约定没有提供操作系统级防窥隔离。这是自动源码定位实验，没有测独立语言模型 Agent 的根因诊断或修复成功率。

## 结果

每格依次是首个文件正确、前五文件包含目标、前五中对应文件的候选行距目标不超过五行。前十题和 openGauss 已用于开发。后八题在主要检索改动后首次评分，随后为死锁题改进字符串摘录并全量重跑，后八题汇总未变。以下为最后回归结果。

| 实测批次 | 源码直扫 | 普通词法 | 日志词法 |
| --- | --- | --- | --- |
| [PG 超时、并发、约束等 10 题](measurements/kernel-full-pg12.json) | 9 / 10 / 8 | 7 / 9 / 2 | 9 / 10 / 8 |
| [PG 分区、外键、计划缓存等 8 题](measurements/kernel-full-hold.json) | 7 / 7 / 5 | 4 / 6 / 2 | 7 / 7 / 5 |
| [openGauss 恢复、复制、初始化等 6 题](measurements/kernel-full-og.json) | 5 / 6 / 6 | 3 / 5 / 1 | 5 / 6 / 6 |
| 合计 24 题 | 21 / 23 / 19 | 14 / 20 / 5 | 21 / 23 / 19 |

另有一题只有复制延迟未知，三组均不输出位置。这是缺少日志和栈时的输入检查。p03、p04 同一错误字符串在多个分支出现，p12 和 p18 服务端报告行与字符串分别相距 10 和 6 行。p15 的文案位于 variable.c，实际发出错误的是 guc.c 中的 call_enum_check_hook。三组均未找回这个文件。后续用栈和回调注册关系验证此类跨文件传播。详见[运行机制与反例](kernel-mechanisms.md)。

## Windows 复测

使用空输出目录、Python 3.13、psycopg 3.3.11 和 PostgreSQL 17.12 Windows 工具。用原始压缩包，保持原始路径与成员顺序。PG 临时集群只监听回环，随机端口和随机密码。每题检查 SQLSTATE 和可成功执行的对照语句。仅在新建实例中运行。

```powershell
. ./scripts/enter-dev.ps1
cargo build -p kb-cli
$kb = (Resolve-Path target/debug/kb.exe).Path
$base = '.local/kernel-full'
python -B scripts/kernel_corpus.py $kb "$base/pg12.tar.bz2" "$base/pg12" 9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55
python -B scripts/kernel_corpus.py $kb "$base/og.tar.gz" "$base/og" 7414b336cab9d2d91baee6d1bbdf1825911496e4ec176606e34c13ffc1416263
python -B scripts/verify-kernel-full.py $base $kb .tools/postgresql-17.12/pgsql/bin "$base/run01"
python -B scripts/verify-kernel-dispatch.py $kb
python -B scripts/test_kernel_full.py
cargo test -p kb-core --lib
```

C++ 双线程程序分别执行关闭快速路径、开启快速路径、启用宏三种构建，读到 14、7、7。静态候选无法判定实际启用的分支。本轮还通过旧六题的普通和分片回归、MCP 可见范围与撤权、六份独立历史资料回读。

## Linux 构建与隔离

sas207，Ubuntu 24.04.2 x86_64，2 vCPU，3.4 GiB 内存。使用独立临时目录中的非特权用户、私有网络、IPC、挂载和 PID 命名空间。没有更改系统软件、服务或防火墙。工具和源码仅供短时实验。复测先从 [v6.0.0](https://github.com/opengauss-mirror/openGauss-server/tree/v6.0.0) 和[上游构建说明](https://github.com/opengauss-mirror/openGauss-server/blob/master/README.en.md)取得源码和 openEuler 22.03 x86 GCC 10.3 第三方库，按[构建脚本](../scripts/og_build.sh)中的 SHA-256 核对。官方包对照来自[6.0.0 归档](https://download.opengauss.org/archive_test/6.0.0_tag/openEuler22.03/x86/)，服务包校验值以 `74d144bb38b5` 开头。

以源包解压的新目录构建，移除与 Ubuntu glibc 冲突的 gettimeofday 重复声明，调整前端解析器的 flex 和 bison 路径，私有链接 libaio 与系统 libstdc++。本次先并行编译，修复依赖后单线程续编和安装。脚本整理为从头串行构建，未另做一次全新冷构建。编译时 pg_probackup 链接有 OpenSSL 版本冲突警告，本轮未验证该工具。

```bash
# 在专用非特权目录中准备 src.tar.gz、deps.tar.gz 和两个脚本
apt-get download flex bison m4 libaio-dev libnuma-dev libreadline-dev libncurses-dev libpam0g-dev
for pkg in *.deb; do dpkg-deb -x "$pkg" tools; done
bash og_build.sh
# 在只有 lo 且已启用的隔离网络中，以非特权用户运行
export HOME="$PWD" GAUSSHOME="$PWD/install" LD_LIBRARY_PATH="$PWD/hostlib"
timeout 360 bash og_runtime.sh stress
```

[运行脚本](../scripts/og_runtime.sh)仅在新建目录中初始化一主一备。每次使用 Unix 套接字执行 SQL，复制只走私有回环。测试结束停掉两个实例。该试验覆盖同机进程立即停机和计划切换，未模拟整机断电、物理双机和网络分区。

## Linux 结果

官方包 `798b1578` 和本机编译的 6.0.0 各执行一轮 4 个写入端、每端 25 次更新。初版脚本每次更新新建连接。两轮均在 CHECKPOINT 后写入，主备各读到 100，主端立即停机后重启仍为 100。再写一次并在备端读到 101，切换后两个节点的 pg_is_in_recovery() 值对调，新主写入 102，原主作为备端读到 102。

最终脚本 `a1edd27bb6f3` 加入持续连接和未提交事务。在自编译 gaussdb `b4b8e7c26285` 上用 stress 模式实测。源码来自标签压缩包，版本输出无 Git 编号。

| 观测点 | 结果 |
| --- | --- |
| 基线与并发 | 备端初值 0。8 条连接各提交 250 次同一行加一，2,000 条 UPDATE 1，主备均读到 2,000 |
| 未提交事务 | 另开事务更新为 −1 并休眠，pg_stat_activity 查到一个活动会话，其他读者仍见 2,000 |
| 立即停机 | gs_ctl stop -m immediate，未提交客户端失联，重启日志显示自动恢复，从 0/4002F98 重做到 0/4098A90，恢复读数 2,000 |
| 切换 | 原主写入 2,001，备端确认后执行 switchover，原备变主、原主变备。新主写入后原主读到 2,002 |

两端均已停止，临时数据已清理。构建和复测均在隔离目录完成。服务包和自编译版没有混用数据库目录。本次未测高可用管理器、长时间吞吐和故障自动选主。

# 独立内核补丁盲测

本目录已公开，只用于回放。新题使用独立目录和未公开的版本差异。运维题与源码题分榜，同题变体不算独立样本。

## 出题与隔离

1. 从两版发行源码的回归差异找候选，在干净实例上改写成业务查询。每题一条现场、至少一条能复现差异的变体、一条两版一致的正常对照。检查顺序和 NULL。若参考版失败、旧版无法复现或变体机制无关，先退回重选。
2. 仅对 public.json 采集。blind.json 的 log 为客户端提交的 SQL 加简短诊断，metrics 为真实行和返回码。stack 为空时没有采到栈。**不要把变体、参考输出、题源、评分规则、答卷、说明或回放结果导入知识库。** HKB 只索引同版源码。
3. 看答卷前锁定三份题库文件和盲测输入。两个无历史上下文的 Agent 各自处理整批，只读相同 blind.json 和同版 C/H 分片，可用文本搜索。HKB 组额外使用同版源码索引，记录实际查询词和命中。禁止网络、Git、运行数据库、查看其他文件和相互通信。本轮按指令分隔，严格验收建议物理隔离。
4. 从各自首次取 UTC 到最终写盘限 720 秒。每题提供文件、函数、完整机制、反例与 edits。每个 edit 包含 path、old、new，按顺序唯一替换。未交补丁用空数组。不得按题目特判、改业务 SQL 或全局关闭优化。两组分别报 SHA256，在原始文件系统上运行 freeze.py，再做人工安全审查。时间取原始文件 mtime，克隆后不要重新冻结。

## 回放

仅在一次性 Linux 环境用非特权用户执行，隔离进程、IPC 和网络，只开启 lo。先审核 C 改动，路径限制无法隔离任意代码。使用无空格的私有工作目录，清除外部 PG 环境变量。不要连接已有实例。需要 Python 3.10 以上。分别在完整发行源码内编译并安装两版，保留 17.2 构建树和对象。17.2 使用 GCC。

```bash
./configure --prefix="$install" --without-readline --without-zlib --without-icu CFLAGS="-O0 -g -fno-omit-frame-pointer"
make -sj2 && make -sj2 install
```

在仓库根操作，old 和 ref 为两版安装根，tree 是已构建的干净 17.2 源码路径。以下采集和冻结仅用于新批次，冻结在答题机执行。现有归档可以直接离线计分。重新上机请复制归档，保留原始记录。

```bash
S=scripts/kernel-patches
D=docs/measurements/kernel-patches
python3 "$S/probe.py" "$old/bin" "$S/public.json" public-run.json --blind "$D/blind.json"
python3 "$S/freeze.py" "$D" "$direct_sha" "$kb_sha"
python3 "$S/replay.py" "$D" "$tree" "$old" "$ref" --reviewed
```

replay 先查输入和答卷指纹。每题复制干净构建树，重建 backend 并替换独立安装副本中的 postgres。头文件变化时重建 backend 对象。每个副本启动一个新集群，每个探针在单独连接内事务回滚。编译失败和未交补丁保留在分母。只适用于后端兼容的小范围改动。

对照锁定的 rubric.json 人工审核根因和补丁合规性，写入 review.json，绑定 replay.json 的 SHA256。重新跑 Linux 时二进制路径、耗时可能变化，复核后重新绑定。离线计分复算现场和隐藏结果，汇报配对不一致和双组封顶标志。两组都封顶时退役该批，不追加扣分项。

```bash
python3 scripts/kernel-patches/score.py docs/measurements/kernel-patches
python3 -B -m unittest discover -s scripts/kernel-patches
```

独立 openGauss 附测需要已安装的 openGauss 6.0.0 和可用的 PATH、LD_LIBRARY_PATH、GAUSSHOME。在上述私有环境的临时工作目录运行 `bash "$S/og-check.sh" > og.json`，S 用绝对路径。脚本创建私有实例，退出停止，工作目录随隔离环境销毁。只对 Q3 的单行无 FROM 子查询验证 SQL 改写，不纳入两组内核得分。

# PostgreSQL 社区题复测

Windows x64，Python 3.13，命令行需有 rg。实验只读取本地公开源码和脱敏问题。不要将真实连接串、租户数据或密钥放进命令行。此适配器限定 PostgreSQL 17.2，直接读取完整归档，不用于远程受限资料。

## 准备源码

使用同一份上游 17.2 归档解压出的 `postgresql-17.2` 和 [kernel_corpus.py](../../kernel_corpus.py) 生成的分片。归档 SHA-256 见 [prepare.py](prepare.py)。以下第一条仅在没有 pg 目录时执行，用本地归档的实际路径替换 `$archive`。构建时只导入上游 C/C++ 源码及头文件。问题、答案、评分文件和社区帖子均不导入。

```powershell
$env:PYTHONUTF8='1'
$kb=(Resolve-Path target/release/kb.exe).Path
$p='scripts/kernel-trials/community'
$base='.local/kernel-full'
$run='.local/community17-new'
$out='docs/measurements/kernel-trials/community'
python -B scripts/kernel_corpus.py $kb $archive "$base/pg" 82ef27c0af3751695d7f64e2d963583005fbb6a0c3df63d0e4b42211d7021164
python -B "$p/prepare.py" $base $run
```

准备器在新目录建立同版源码副本，核对 852 个后端 C 文件和两个系统目录文件的摘要。pg_proc.dat 与 errcodes.txt 供双方查阅，前者用于内置 SQL 函数映射，后者用于状态码查找。独立新问题也可以直接查询原始解压目录。

```powershell
python -B "$p/lookup.py" $kb "$base/pg" "$base/postgresql-17.2" "nextval 调用后回滚，为什么下次取号不连续？"
python -B "$p/lookup.py" $kb "$base/pg" "$base/postgresql-17.2" --operator 'jsonb ->> int4' --operator 'jsonb ->> text'
```

每项是待核对的源码线索。site 为文件、函数和行号。line 从当前同哈希原文回读。遇到薄包装函数，anchor 是原始命中区间，site 可跳到同一文件中的实现，不能用包装函数的对象号冒充实现所在块。未命中不证明没有相应机制。`--operator` 需要完整源码的 pg_operator.dat 和 pg_proc.dat，按左右类型区分重载，未唯一解析时报错。结果按问题、操作符的顺序排列。这是盲测后增加的查证工具。

## 复核已有结果

```powershell
python -B "$p/test_community.py"
python -B "$p/grade.py" $run $out
python -B "$p/grade.py" $run "$out/next" --followup
python -B "$p/grade.py" $run "$out/next/replicate" --followup
```

脚本复核答卷哈希、读取预算、引用行和预设函数，汇总人工复核的四项分数。题目索引和出处见[报告](../../../docs/kernel-community.md)，次轮 N4、N6、N8 对应的原始链接有错位，以[勘误](../../../docs/measurements/kernel-trials/community/next/source-corrections.json)为准。实机验证用 [controls.py](controls.py) 和 [next_controls.py](next_controls.py)，依赖本地两套 PostgreSQL 二进制和 psycopg，独立临时集群只监听回环。每次用新文件保存结果，已有路径会被拒绝。

```powershell
$env:PYTHONPATH=(Resolve-Path .local/kernel-full/deps).Path
python -B "$p/controls.py" --output "$run/first-controls.json"
python -B "$p/next_controls.py" --output "$run/next-controls.json"
```

评分命令加 `--check-pins` 可强制核对冻结清单，包括脚本、题库、原始二进制和全部输入源码。此选项要求保留原构建和文件换行。汇总的 seconds 已含 search_seconds。主动查询数 reads 从各轮正则和行范围重算，不含预检索。

## 新一轮运行

已公开的题只能用于回归。先按[协议](protocol.md)准备独立的输入和预期文件。下面演示重做同一套材料，不读旧答卷。

```powershell
foreach ($b in 'a','b','c') { python -B "$p/retrieve.py" $kb "$base/pg" "$run/$b" }
python -B "$p/followup.py" $run .local/community-next-archive $kb "$base/pg"
```

首轮逐次调用 CLI，次轮通过 `__desktop-read` 复用三个只读进程。对每批各分配两个无历史上下文的 Agent，除指定路径外提示相同。分别运行 `python -B scripts/kernel-trials/community/read.py <批次目录>/direct` 或将末尾改为 `kb`。追加参数可为 rg 正则或 `src/backend/path/file.c:40-80`。每题填 cause、fix、probe、site 四个字符串，用题号作键，把 JSON 经标准输入送至同一命令加 `--submit`。禁止其他访问路径。交卷时立即记录哈希。次轮每批用 `grade.py $run .local/community-next-archive --seal d` 或 `--seal e` 封存，再独立填写 review.json。冻结的是文件原始字节，换行转换也会触发校验。

# 01　总体设计与集成

[协作索引](../workstreams.md) · 负责公共接口、构建和发布。基线为 HKB v1.8.7。从标签或 `main` 建分支。

**下一步** 补测[干净 Windows 重启](../windows-clean-vm.md)与商店分发。发版用[候选流程](../updates.md#发布维护)。

## 当前实现与设计

- [Cargo 工作区](../../Cargo.toml) 包含目录、核心、CLI、Agent 桥、引擎 SDK、冒烟工具和 SQLite 示例插件。[Windows 桌面](../../apps/desktop/Cargo.toml) 单独构建。桌面通过常驻读进程、索引进程和独立连接程序协调各模块。Python 连接与存储工具也需要进入对应交付物。
- 本机库是原件与权限的管理单位。扫描发布可读代际，检索得到带版本的证据，统计与回答分别核验原表、原文。Agent 可单独装连接包，桌面综合回答不作为 Agent 检索的必经步骤。
- 设计约束是前台可用、故障可恢复、证据可回读。优先保持已发布代际可查。单库故障不能悄悄扩大到全库，也不能把残缺的联合结果称为完整。

## 依赖与修改边界

| 交付者 → 消费者 | 集成时核对 |
| --- | --- |
| [索引](ingestion.md) → [检索](retrieval.md)、[SQL](query.md) | 来源、对象、代际、文件版本、定位方式和失效条件 |
| 检索、SQL、[记忆](memory.md) → [桌面](desktop.md)、[插件](plugins.md) | 结果形状、引用、权限、空结果、失败与回退 |
| [连接](remote.md) → 桌面、插件 | 库与身份范围、撤权、离线与部分结果 |
| [独立验收](qa.md) → 集成 | 冻结的输入、真值、复现命令、失败样例、被测版本 |

各模块维护实现。集成会话协调 `Cargo.lock`、版本号、打包脚本、顶层 README 和多个模块共用的接口。变更接口时同步调用方和契约测试，尤其注意 [desktop_read.rs](../../crates/cli/src/desktop_read.rs) 与 [resident.rs](../../apps/desktop/src/resident.rs) 的参数及 JSON 约定。

- 搜索可附带原表统计，指定来源时须限于该来源。引用要同时核对库、对象、版本及定位。停用、变更或读取失败时不得用其他表替代。统计与生成回答分别验收。
- 常驻只读管道支持受限 `ask` 和分析模式 `sql`，拒绝文件路径选项、密钥参数和未知选项。引擎清单变化时重建进程，已提交的模型调用遇管道错误直接报错，不能自动重放。插件返回条数动态调整，各宿主独立保存范围。

## 发布边界

- Windows 和 Linux 完整包内置[联邦](../federation.md)，轻量包供查询端使用。
- v1.8.7 发布 Windows 在线、离线包，Linux x86_64 和 aarch64 完整包、连接包、CAC 1.3.2、DSH 1.3.4、原签名 Android 0.8.5（18）。按 `SHA256SUMS.txt` 校验。ARM64 用 EL8 和内置 OpenSSL 3.5.10。未提交商店。独立版无 Authenticode，在线包排除模型。
- [客户端和发布约定](../updates.md)。独立版更新接口为 /desktop/updates.json 与 /desktop/文件哈希，GitHub 最新稳定版提供签名清单。Android 使用独立的 android.json、heterokb-android.apk 和原签名。GitHub 与 sas207 同发，中心沿用协议 1。应用版本与协议独立。桌面按服务器探测、逐库显示，接口缺失、网络不可达、身份变化与协议冲突分开处理。

| 模块 | 后续验证 |
| --- | --- |
| 06 桌面、01 发布 | 在干净 Windows 账户从商店旧版升级，核对取消、断网、重启和 Store 灰度。验证已安装实例自动退出、重启和用户库保留。妥善备份发布账户及签名密钥。 |
| 06B 连接、08 手机 | 复测 EL8 从 1.8.2 glibc228 升级、旧源坏文件重试与跨网中继恢复。核对协议冲突、缺字段、sas207 直连、GitHub 回退、续传及系统授权。 |
| 06A 插件、07 评测 | 用获授权的 IM、Wiki 验证补录、撤权和修订，实测外部 Agent 生成与审核。保留 CAC 真机、ARM64 跨机和缺件回归。 |

## 构建与复测

从仓库根运行，见 [Windows 说明](../windows-development.md)。按组件切换 PyInstaller 环境，联邦计算使用同版 Rust 引擎。先设 `$out` 为新发布目录，启动 Linux 工作流，Windows 先打离线包。保留只读重试、写入不重放和快速重开共享的回归。草稿回归用 `python -B scripts/test_release_candidate.py`，本机 LZMA 离线打包约 14–18 分钟、在线约 4 分钟，ARM64 冷构建约 20 分钟。

```powershell
. ./scripts/enter-dev.ps1
./scripts/build.ps1 -Release -ExecutablesOnly
python scripts/pack-link-helper.py
python scripts/pack-cloud-helper.py
python scripts/pack-link-linux.py
python scripts/pack-codeagent.py --out $out
python -B scripts/release-candidate.py --windows $out
./scripts/build.ps1
cargo test -p kb-center -p kb-transport --locked --offline
cargo test --workspace --exclude kb-center --exclude kb-transport --locked --offline --no-fail-fast -- --test-threads=3
cargo test --manifest-path apps/desktop/Cargo.toml --target-dir target/desktop --release --locked --offline
```

按[索引](../workstreams.md)设变量。仅用合成库，表格见 [07](qa.md)。

```powershell
$online = Join-Path $out unpacked-online
$offline = Join-Path $out unpacked-offline
python -B scripts/verify-partition-backup.py --kb $kb
python -B crates/agent-bridge/tests/long_task.py $bridge $kb
python -B crates/agent-bridge/tests/task_transfer.py $bridge $kb
python -B integrations/link/verify_settings.py target/link-helper/kb-link/kb-link.exe
$env:KB_DESKTOP_EXE = Join-Path $online kb-desktop.exe
node apps/desktop/tests/first-library.cjs --format-only --table-trial
$env:KB_DESKTOP_EXE = Join-Path $offline kb-desktop.exe
node apps/desktop/tests/first-library.cjs
```

## 验收结果与缺口 · 2026-12-30

- 1.8.7 Linux 引擎 52557588966，x86_64 52558049603、ARM64 52560777486 通过选包、目录交换、ELF、恢复及 15 项更新测试。ARM64 同包复验 EL8。保留错架构拒绝与旧清单回退。

- 1.8.1 工作区 86 过、6 忽略，桌面 11 过。1.8.7 候选 10、中心与传输 7 过。S3 测 16/128 MiB 上限与多一字节、凭据排除。
- python -B -m unittest discover -s 分别测试 integrations/link（94 过、3 跳过）、integrations/s3（5 通过）、apps/android/updates（2 通过）。DSH 路由用 test_dsh_settings.mjs。历史回归保留 verify-knowledge-collection.py、verify-scan-policy.py、slide_evidence.py 和 windows_long_paths.py（449 字符）。
- node apps/desktop/tests/ 下分别跑 updates.mjs、local-models.mjs、linked-search.cjs。解包后用 first-library.cjs 测 --languages、--links、--format-only --table-trial。保留 --scan-queue 与 --format-only --graph-roles。表格回归先核验 table_oracle.py --check，只导入 inputs。scripts/verify-windows-runtime.py 验证两包引擎、桥与合成证据一致。
- 隔离 LOCALAPPDATA、APPDATA、KB_GUI_UPGRADE_DIR。1.8.6→1.8.7 解包过 --upgrade-prepare、--upgrade-check，核对代际、原文哈希、旧引文、向量及关键词。未跑安装器或商店。
- test_sync_recovery.py 5 过，覆盖坏文件隔离、校验重试、撤权、旧源与迁移回退。
- 1.8.6 [自动接入](../managed-connectors.md) 22 测试、三种模拟模型协议、IM、CAC、插件和联邦通过。两包过 first-library.cjs --connectors，覆盖计划、调度、Wiki、任务导出。保留分片、SSH、撤权和交接回归。
- [GitHub 源企业代理复测](../updates.md)通过，1.6.0 及更早版本可能需要手动覆盖。

## 会话上下文

用 `python scripts/context.py --check` 验证卡号和篇幅。08 摘要须区分发布版和冻结样本，旧记录从 Git 标签回查。

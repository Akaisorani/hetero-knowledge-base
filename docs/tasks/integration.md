# 01　总体设计与集成

[协作索引](../workstreams.md) · 负责公共接口、构建和发布。基线为 HKB v1.8.2。从标签或 `main` 建分支。

**下一步** 在干净 Windows 账户补测安装程序自动重启和商店分发。发版用[候选流程](../updates.md#发布维护)。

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
- v1.8.2 同发 Windows 在线、离线包，Linux x86_64 与 aarch64 完整包、连接包和 DSH 1.3.3。Android 0.8.5（18）沿用原签名。Linux 引擎、桥、kb-center 和 kb-transport 基于 `57f9f1a`（Actions 51764622635）。商店 MSIX 单独构建，未提交商店。独立安装程序无 Authenticode 签名。安装件以发布页 `SHA256SUMS.txt` 为准。在线包隔离暂存，防止带入离线模型。
- [客户端和发布约定](../updates.md)。独立版更新接口为 /desktop/updates.json 与 /desktop/文件哈希，GitHub 最新稳定版提供同一签名清单。Android 使用独立的 android.json、heterokb-android.apk 和原签名。本次仅同步更新源，中心沿用协议 1。应用版本与协议独立。桌面按服务器探测、逐库显示，接口缺失、网络不可达、身份变化与协议冲突分开处理。

| 模块 | 后续验证 |
| --- | --- |
| 06 桌面、01 发布 | 在干净 Windows 账户从商店旧版升级，核对取消、断网、重启和 Store 灰度。验证已安装实例自动退出、重启和用户库保留。妥善备份发布账户及签名密钥。 |
| 06B 连接、08 手机 | 补测企业 ARM64 发行版的 glibc 与 OpenSSL 兼容性。升级协议前准备协议 1、将来版本和缺失字段的主机样例，确认旧库兼容和冲突提示。用不同运营商真机复测 sas207 直连、GitHub 回退、断点续传及系统授权。 |
| 06A 插件、07 评测 | 复测 ARM64 远程检索与证据回读，分离输入和预期。 |

## 构建与复测

从仓库根运行，见 [Windows 说明](../windows-development.md)。按组件切换 PyInstaller 环境，联邦计算使用同版 Rust 引擎。先设 `$out` 为新发布目录，启动 Linux 工作流，Windows 先打离线包。保留只读重试、写入不重放和快速重开共享的回归。草稿回归用 `python -B scripts/test_release_candidate.py`，本机 LZMA 离线打包约 780 秒、在线 202 秒，Linux 缓存命中约 3 分钟。

```powershell
. ./scripts/enter-dev.ps1
./scripts/build.ps1 -Release -ExecutablesOnly
python scripts/pack-link-helper.py
python scripts/pack-cloud-helper.py
python scripts/pack-link-linux.py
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

## 验收结果与缺口 · 2026-12-25

- 1.8.2 原生完整包工作流 x86_64 51765578261、aarch64 51767646446，ELF、更新选包、检索、恢复、目录交换和 13 项更新测试通过。保留错架构拒绝与旧清单回退。

- 1.8.1 按上面两条工作区命令分组执行，86 通过、6 忽略。独立桌面 11 通过，1.8.2 发布候选测试 9 通过。S3 测 16/128 MiB 上限与多一字节、凭据排除。
- python -B -m unittest discover -s 分别测试 integrations/link（61 通过、1 Linux 专用跳过）、integrations/s3（5 通过）、apps/android/updates（2 通过）。DSH 路由用 test_dsh_settings.mjs。历史回归保留 verify-knowledge-collection.py、verify-scan-policy.py、slide_evidence.py 和 windows_long_paths.py（449 字符）。
- node apps/desktop/tests/ 下分别跑 updates.mjs、local-models.mjs、linked-search.cjs。解包后用 first-library.cjs 测 --languages、--links、--format-only --table-trial。保留 --scan-queue 与 --format-only --graph-roles。表格回归先核验 table_oracle.py --check，只导入 inputs。scripts/verify-windows-runtime.py 验证两包引擎、桥与合成证据一致。
- 共用隔离的 LOCALAPPDATA、APPDATA 和 KB_GUI_UPGRADE_DIR。用 1.8.1 和 1.8.2 离线包解出的桌面分别运行 --upgrade-prepare 和 --upgrade-check，核对代际、原文哈希、旧引文及向量和关键词检索。未在用户日常安装上运行安装程序，未实测商店分发。
- 此前在 sas207 执行 python3 scripts/verify-linux-package.py BUNDLE，E5 384 维，三个引擎共返回 4 行，PDF 第 2 页、5 条检索证据、备份恢复后引文均通过。用包内 kb-link 和合成库复验四来源、中心重启、撤权和快速重开共享通过。旧版回验更新时，库和输入放在解包目录外。
- [GitHub 源企业代理复测](../updates.md)通过，1.6.0 及更早版本可能需要手动覆盖。

## 会话上下文

用 `python scripts/context.py --check` 验证卡号和篇幅。08 摘要须区分发布版和冻结样本，旧记录从 Git 标签回查。

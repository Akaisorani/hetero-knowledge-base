# 01　总体设计与集成

[协作索引](../workstreams.md) · 负责公共接口、构建和发布。发布基线为 [v1.6.1](https://github.com/Akaisorani/hetero-knowledge-base/releases/tag/v1.6.1)，后续分支从标签或更新的 `main` 建立。

**下一步** 在干净 Windows 账户补测安装程序自动重启和商店分发。协作工具按卡号读取摘要，维护时跑 `python scripts/context.py --check`。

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

- v1.6.1 同发 Windows 在线、离线包，Linux 完整包及连接包。Android 0.8.5（18）沿用原签名。Linux 引擎和桥基于 `34bb7d3`。商店 MSIX 单独构建，未提交商店。独立安装程序无 Authenticode 签名。安装件以发布页 `SHA256SUMS.txt` 为准。在线包隔离暂存，防止带入离线模型。
- [客户端和发布约定](../updates.md)。独立版更新接口为 /desktop/updates.json 与 /desktop/文件哈希，GitHub 最新稳定版提供同一签名清单。Android 使用独立的 android.json、heterokb-android.apk 和原签名。本次仅同步 sas207 更新包，未重新部署云端主机。云端 v1.5.0 与新版仍使用协议 1。应用版本与协议独立。桌面按服务器探测、逐库显示，接口缺失、网络不可达、身份变化与协议冲突分开处理。

| 模块 | 后续验证 |
| --- | --- |
| 06 桌面、01 发布 | 在干净 Windows 账户从商店旧版升级，核对取消、断网、重启和 Store 灰度。验证已安装实例自动退出、重启和用户库保留。妥善备份发布账户及签名密钥。 |
| 06B 连接、08 手机 | 保持 /v1/info 的版本字段一致。升级协议前准备协议 1、将来版本和缺失字段的主机样例，确认旧库兼容和冲突提示。用不同运营商真机复测 sas207 直连、GitHub 回退、断点续传及系统授权。 |
| 06A 插件、07 评测 | Linux 服务升级后复测宿主重连、权限与证据回读。新样例继续分离输入与预期。 |

## 构建与复测

从仓库根运行，原生依赖见 [Windows 说明](../windows-development.md)。连接与存储分别用对应的 PyInstaller 环境。离线安装包构建可能联网下载 WebView2。

```powershell
. ./scripts/enter-dev.ps1
./scripts/build.ps1 -Release -ExecutablesOnly
python scripts/pack-link-helper.py
python scripts/pack-cloud-helper.py
python scripts/pack-link-linux.py
./scripts/build-desktop.ps1 -Release -SkipEngineBuild -Bundle -Online
./scripts/build-desktop.ps1 -Release -SkipEngineBuild -Bundle
./scripts/build.ps1
cargo test --workspace --locked --offline --no-fail-fast -- --test-threads=3
cargo test --manifest-path apps/desktop/Cargo.toml --target-dir target/desktop --release --locked --offline
```

将两个 NSIS 安装程序分别解压到空目录，使用[协作索引](../workstreams.md)中的变量，另把 `$online`、`$offline` 设为对应解包根目录。仅使用合成库，将真值留在导入目录外。表格题见 [07 命令](qa.md)，不设置在线测试密钥。

```powershell
python -B scripts/verify-windows-runtime.py target/release $online $offline
python -B scripts/verify-partition-backup.py --kb $kb
python -B crates/agent-bridge/tests/long_task.py $bridge $kb
python -B crates/agent-bridge/tests/task_transfer.py $bridge $kb
python -B integrations/link/verify_settings.py target/link-helper/kb-link/kb-link.exe
$env:KB_DESKTOP_EXE = Join-Path $online kb-desktop.exe
node apps/desktop/tests/first-library.cjs --format-only --table-trial
$env:KB_DESKTOP_EXE = Join-Path $offline kb-desktop.exe
node apps/desktop/tests/first-library.cjs
```

## 验收结果与缺口 · 2026-12-23

- 从 e23907a 集成分批索引、文件类型选择、本地模型管理和跨库综合回答。Windows 隔离目录执行 cargo test --workspace --locked --offline，81 通过、6 忽略。独立桌面 10 通过。首轮向量写入测试缺少可选进度回调，已补 None。S3 旧样例仍按 2/32 MiB 分界，改为覆盖 16/128 MiB 上限与多一个字节，保留凭据排除测试。
- python -B -m unittest discover -s 分别测试 integrations/link（34 通过、1 Linux 专用跳过）、integrations/s3（5 通过）、apps/android/updates（2 通过）。Linux test_updates 6 通过。scripts/verify-knowledge-collection.py --kb 指向 Release CLI，课件、代码尾部、分片恢复、跨库 SQL 与引用回读通过。verify-scan-policy.py、slide_evidence.py 和 windows_long_paths.py（索引路径最长 449 字符）通过。
- node apps/desktop/tests/ 下分别跑 updates.mjs、local-models.mjs、linked-search.cjs。解包后 first-library.cjs 分别传 --languages、--links、--scan-queue、--format-only --graph-roles、--format-only --table-trial 通过。表格回归先核验 table_oracle.py --check，只导入 inputs。scripts/verify-windows-runtime.py 验证两包引擎、桥与合成证据一致。
- 共用隔离的 LOCALAPPDATA、APPDATA 和 KB_GUI_UPGRADE_DIR。分别用 1.5.0、1.6.0 离线包解出的桌面运行 --upgrade-prepare 和 --upgrade-check，核对代际、原文哈希、旧引文及向量和关键词检索。未在用户日常安装上运行安装程序，未实测商店分发。
- Linux 完整包在 sas207 临时目录执行 python3 scripts/verify-linux-package.py BUNDLE，E5 384 维，三个引擎共返回 4 行，PDF 第 2 页、5 条检索证据、备份恢复后引文均通过。用 1.5.0 的连接包回验签名清单，windows、linux、client 的版号、哈希与大小匹配。复测更新用单独的旧版解包目录，库和原始输入放在目录外。
- [GitHub 源企业代理复测](../updates.md)通过，1.6.0 及更早版本可能需要手动覆盖。

## 会话上下文

从 e23907a 整理入口与任务卡。python scripts/context.py 08 可查手机基线和真机待测项。旧记录按标签回查。十张卡的路由和篇幅已复核。

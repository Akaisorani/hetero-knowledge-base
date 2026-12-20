# 01　总体设计与集成

[协作索引](../workstreams.md) · 负责公共接口、构建和发布。发布基线为 [v1.4.0](https://github.com/Akaisorani/hetero-knowledge-base/releases/tag/v1.4.0)，后续分支从标签或更新的 `main` 建立。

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

## 01 交接 · 2026-12-21 · Windows x64

从 `main` 的 `f269e9f`（v1.3.0）接手，原有 92 个修改文件、89 个新文件。实现、锁文件、测试与打包基线为 `5edec80`。发布标签包含配套文档和任务卡。保留独立的设计草图与历史试验记录，未纳入本机模型、用户库、凭据、运行日志、工具链和安装文件。旧卡的开发目录、版本和通过率只对应原测试。

- Cargo 工作区、桌面、Tauri 和连接程序的 MCP 版本为 1.4.0。DSH 包与其握手版本为 1.3.2，宿主范围见[清单](../../integrations/dsh/package.json)。SDK 和 SQLite 示例仍为 1.0.0，manifest 和进程协议仍用 v1。
- 搜索可附带原表统计，指定来源时须限于该来源。引用要同时核对库、对象、版本及定位。停用、变更或读取失败时不得用其他表替代。统计与生成回答分别验收。
- 常驻只读管道新增受限 `ask` 和分析模式 `sql`，拒绝文件路径选项、密钥参数和未知选项。引擎清单变化时重建进程，已提交的模型调用遇管道错误直接报错，不能自动重放。插件返回条数动态调整，各宿主独立保存范围。
- Windows 在线构建改用独立暂存目录，排除 E5 和公式模型残留。此次离线包带 E5，不含可选视觉与公式模型。完整下载件哈希见发布页 [SHA256SUMS.txt](https://github.com/Akaisorani/hetero-knowledge-base/releases/download/v1.4.0/SHA256SUMS.txt)。

## 复测步骤

Windows 11 专业版 10.0.26300、VS 2022 17.14、Rust 1.91.0、Python 3.13。将 Git 索引导出至独立目录，比对全部 695 个文件。复用本机工具链、Cargo 依赖和本地 E5，重新编译项目。以下从新检出的源码根运行，原生依赖见 [Windows 说明](../windows-development.md)。分别使用安装了对应依赖的两个 PyInstaller 虚拟环境打包连接和存储工具。Tauri 的离线安装包构建可能联网下载 WebView2。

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

## 验证与边界

- 两个安装包解压后分别启动并核对。独立和内置 CLI 的 SHA-256 前 16 位均为 `07cc545f8bfd3f62`，Agent 桥均为 `5fac18aa3e180ac8`，桌面在线版为 `cb6c40a02f60c041`、离线版为 `016a3c5353b9bc94`。同库检索的代际、对象、文件版本和原文哈希一致。在线包不带 E5，离线包的模型和分词器匹配固定哈希，WebView2 安装程序签名有效。两份 GitHub 安装包本身未签名。
- 桌面 Rust 测试 10/10。离线包通过首次建库、导入、PDF 和聊天引用、版本更新、拒绝复制旧证据、停用、重启、启用、移除、SQL、备份恢复及迁移，原件未被应用改写。
- 工作区默认 80/80，通过独立环境补跑忽略项 6/6。其中 PostgreSQL 17.12 回环测试 3 项（含百万行合成销售数据），E5 2 项，独立 SQLite 插件 1 项。复现时在专用空库按顺序导入 `fixtures/federation/postgres.sql` 和 `campaign.sql`，只在当前进程设置 `KB_TEST_POSTGRES_DSN` 和指向 Release 引擎的 `KB_TEST_CLI`，执行 `cargo test --workspace --locked --offline --no-fail-fast -- --ignored --test-threads=1`。本地事件回放 `python -B scripts/verify-event-knowledge.py $kb target/debug/kb-sqlite-plugin.exe --model $model` 通过。
- 在线包解压后，桌面脚本的 `--languages`、`--format-only --graph-roles`、`--format-only --table-trial` 分别通过。对同一合成库的混合检索同时指定 `--top-k 1 --limit 1`，只限候选数仍可能返回多条关联证据。
- 07 普通与四分片 E5 索引各 18/18，使用本地模型模拟服务注入错误输出。三行表逐行引用、30,001 行 CSV 边界、课件旧图拒绝、449 字符路径、扫描排除通过。备份恢复 19 个文件、5 个分片，5 组路由一致。
- 连接策略 11/11、存储文件策略 1/1。独立 Windows 连接包通过本机网关的设置、选择隔离、过期码和不可用库测试。长期任务 18 步恢复、身份与撤权、4 个合成任务的训练及迁移通过。
- 历史失败样例为 v1.3.0 刚启动时 `--upgrade-prepare` 提前切页，填写只读的 `#workspace-field` 超时 90 秒。等待 `body[data-ready=true]` 后用全新临时目录重跑，已生成旧库和引用。切换到解包的 v1.4.0 运行 `--upgrade-check` 通过，旧库代际、原文哈希和版本 1 引用均可核对。升级测试要为前后版本复用同一个隔离的 AppData、WebView 和 `KB_GUI_UPGRADE_DIR`，仅使用测试目录及标记文件。
- 未在全新 Windows 主机运行安装器或验证卸载，未提交商店。Linux 客户端仅校验归档、执行位、模块语法和 Windows Python 下启动帮助，未实测原生 Linux。未覆盖原生 DSH 登录、跨公网多机、线上生成模型和 PostgreSQL 增量汇总全量矩阵。长日志仅留本机 `.local/github-release-v1.4.0/`。

## 下一步与模块配合

| 接手方 | 需补的验证和交付 |
| --- | --- |
| 07 → 03、04 | 先冻结含否定筛选、空值、重复交易、同名表和跨格式枚举的留出集。分开保存输入与真值，分别记录缺行、重复行和数值错配。 |
| 02 → 03、06 | 用同一批课件与大表回传代际、版本和单元格或页码，覆盖改小重扫、原件替换和停用，检查旧引用被拒绝。 |
| 03、04 → 06 | 对照实际召回、模型上下文与界面引用。未执行的条件要明确提示，部分结果不得显示为完整。用隔离 PostgreSQL 回放常驻 SQL、清单撤销和增量汇总。 |
| 05 ↔ 06A、06B | 换设备、撤权和证据过期后，从新进程恢复任务，确认旧检查点和派生记忆不越权，宿主间选择不串用。 |
| 06、06A、06B → 01 | 在干净 Windows 上测安装和覆盖升级，原生 DSH 0.3.0-rc.4 验证插件重启，Linux 验证独立加入、离线和恢复。回传程序哈希、通过数和最小失败样例。 |

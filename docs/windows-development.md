# Windows 开发环境

这些工具只在开发机需要，最终用户不需要 Rust、Python、C++ 工具链或数据库服务器。

## 所需工具

1. Visual Studio 2022 Build Tools：`Microsoft.VisualStudio.Workload.VCTools`，包含 x64 MSVC 和 Windows SDK；另选 `Microsoft.VisualStudio.Component.VC.CMake.Project`。
2. Rust 1.91.0，目标 `x86_64-pc-windows-msvc`，rustfmt、clippy。
3. Protocol Buffers 编译器 `protoc`：供 Lance 等原生构建依赖使用，解压后将 `bin` 加入当前开发会话 PATH；项目的 `.tools/protoc/bin` 会自动加载。
4. OpenSSL 3：Ladybug 0.21.2 的原生依赖，需要 headers、Windows import libraries 和运行时 DLL。将自包含 SDK 放在 `.tools/openssl/{include,lib,bin}`，或显式设置 `OPENSSL_DIR`、`OPENSSL_ROOT_DIR` 和 DLL 搜索路径。
5. Python 3.9+：仅供 Ladybug 构建时生成合并头文件。项目设置 `PYTHONUTF8=1`，避免中文 Windows 默认 GBK 读取上游 UTF-8 源码失败；终端用户运行 CLI 不需要 Python。
6. 构建桌面版时准备 Node.js、npm 和 WebView2 Runtime。准备模型与 PDF 运行库另需 Python 3.11+。

官方入口：[Microsoft Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/)、[Rust 安装](https://www.rust-lang.org/tools/install)、[Protobuf 发布](https://github.com/protocolbuffers/protobuf/releases)。只使用官方安装器与发布产物。

`scripts/enter-dev.ps1` 通过 `vswhere` 发现已安装的 C++ Build Tools。Rust 可安装到用户工具链目录，也可放在项目内的 `.tools/cargo` 和 `.tools/rustup`，由脚本加载到当前开发会话。

## 加载环境

```powershell
. ./scripts/enter-dev.ps1
./scripts/doctor.ps1 -RequireBuildTools
./scripts/build.ps1
```

`enter-dev.ps1` 仅改变当前 PowerShell 进程的环境。`doctor` 检查工具路径；是否真正可编译仍需以下步骤确认。

## 构建、验证、运行

首次联网下载依赖：

```powershell
cargo fetch --locked --target x86_64-pc-windows-msvc
cargo fmt --all
./scripts/build.ps1
cargo test -p kb-catalog --locked
cargo run -p kb-cli --locked -- smoke
./scripts/verify.ps1 -Locked
./scripts/dependency-report.ps1
```

在仓库根目录构建并启动桌面版。先准备项目固定版本的向量模型和 PDF 运行库，再构建应用及本机运行组件。构建产物位于 `target/desktop/debug`。仅验证 CLI 冒烟时，可以跳过桌面步骤。

```powershell
./scripts/setup-local-model.ps1
./scripts/setup-pdfium.ps1
./scripts/build-desktop.ps1 -Launch
```

构建后可直接用仓库的合成样例试用 CLI。下面指定测试 Embedding，可在没有模型权重时验证摄取与回读。

```powershell
./target/debug/kb.exe ingest --root ./fixtures/feature-trace --data-dir .local/demo --embedding test
./target/debug/kb.exe search group_by_root --data-dir .local/demo --top-k 5
```

已有 `Cargo.lock` 时不要重新解析依赖。只有维护者明确调整依赖组合时才执行 `cargo generate-lockfile`，随后重新通过本阶段兼容性验证。

独立冷构建时选择尚不存在的目录，避免复用已编译产物：

```powershell
./scripts/build.ps1 -Offline -TargetDirectory .local/cold-check
cargo test --workspace --locked --offline --target-dir .local/cold-check
```

这会复用已下载且校验过的源码包，但从头编译 Rust 与原生库；它不代替全新操作系统上的安装验证。

原生库首次编译可能耗时较长；仓库将 Cargo 和 CMake 并行度默认限制为 2，减少桌面内存压力。测试产物位于 `target`；运行数据位于 `.local/smoke`，二者均不纳入版本控制。

Ladybug 默认使用锁定 crate 内的 C++ 源码编译，不采用上游构建脚本默认的“下载最新原生库”。这是为了让原生代码版本也可复现。请勿在验收构建中另设 `LBUG_LIBRARY_DIR`、`LBUG_INCLUDE_DIR` 或 `LBUG_SOURCE_DIR`，除非同步记录替代库的版本和 Hash。

本机实测默认 Debug 原生归档超过 MSVC 的 4 GiB 限制，默认 Debug 共享库超过 Windows 导出数量限制。因此仅对 `lbug` 设置优化级别 1、关闭调试信息，让 cmake-rs 选择 Release。优化静态归档虽然可生成，但与 LanceDB 的 Zstandard 产生重复符号；当前使用上游支持的 `LBUG_SHARED=1` 和 CMake 共享库目标隔离这些符号，关闭静态归档，不修改上游源码。

`build.ps1` 从 Cargo 的 JSON 构建消息获取准确的原生输出目录，将 Ladybug 和 OpenSSL DLL 放到 CLI 与测试程序旁，再运行测试。首次构建必须先运行此脚本；单独 `cargo run` 不负责复制 Windows DLL。

CLI 嵌入应用级 UTF-8 manifest，使 Ladybug 的窄字符 Windows 文件 API 正确读取 UTF-8 路径，不改变系统区域设置。依据：[Microsoft 应用清单 activeCodePage](https://learn.microsoft.com/en-us/windows/win32/sbscs/application-manifests#activecodepage)。目标为支持该设置的 Windows 10 1903+ / Windows 11；实际验收平台是当前 Windows 11。

本次 OpenSSL SDK 从本机已有的 Conda `openssl-3.5.7-hbb43b14_0` 提取到项目 `.tools/openssl`，同时保留许可证和逐文件 SHA-256（`.local/reports/openssl-provenance.json`）。运行不需要 Conda 或 Python，但需要对应的 OpenSSL DLL。该 SDK 的来源是本机开发环境，不应将此记录理解成已经提供了可公开发行的完整依赖供应链。

`dependency-report.ps1` 将带锁文件 Hash 的 Windows Cargo 依赖/许可证声明清单保存到 `.local/reports/dependencies.json`，包括构建与测试依赖。它不是完整发行 SBOM，原生库内捆绑的第三方代码、许可证正文和运行时 DLL 仍需单独核对。

工具暂未安装时可单独运行 `python scripts/check-catalog.py` 检查真实迁移的 SQLite 约束、来源关联、重启与补偿任务保留；此检查不能替代 Rust 或三引擎验收。

## V0.0 人工验收

- CLI 退出码为 0；打印两份 `verified_after_process_restart` JSON 和最终 `PASS`。
- 两份报告均为三库和 DataFusion 成功，JOIN 一行，来源为合成路径 `fixture://smoke/design.md`。
- 再次运行创建新目录，不覆盖已有数据库。
- 将构建工具版本、`Cargo.lock`、完整输出保存在验收记录中。
- 开发环境可用 `dumpbin /DEPENDENTS target/debug/kb.exe` 查看直接运行时依赖；这不能替代干净主机验证或递归 DLL 检查。
- 后续检查二进制动态依赖与许可；在没有开发环境的 Windows 主机上验证发行文件。当前探针通过也不等于 MSI/Standalone 发行已通过。

`./scripts/package-smoke.ps1` 将已编译 CLI、Ladybug DLL、两份 OpenSSL DLL 和 OpenSSL 许可证复制到新的 `.local/packages/smoke-*` 目录，在只保留 Windows 系统目录的 PATH 下运行同一探针。它验证不依赖 Rust/Conda/CMake 的 PATH；本机仍已安装 VC++ Runtime，因此不能替代干净主机的运行时与安装包验收。

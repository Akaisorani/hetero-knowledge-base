# V0.0 本机集成验证记录

日期：2026-10-27，Windows 11 x64。

## 已验证结果

- `scripts/doctor.ps1 -RequireBuildTools`：通过。Rust 1.91.0、VS Build Tools 17.14.43、MSVC 19.44.35229、CMake 3.31.6、protoc 33.0、Python 3.13.9、OpenSSL 3.5.7。
- `scripts/build.ps1 -Offline`：通过。Ladybug 0.21.2 从锁定源码编译为优化 DLL，随 CLI/测试程序放置。
- `cargo test --workspace --locked --offline`：**6 项通过，0 失败**。
- `python scripts/check-catalog.py`：5 项通过。
- Rust 格式、PowerShell 脚本语法、TOML/Fixture JSON 检查：通过。
- `cargo clippy --workspace --all-targets --locked --offline -- -D warnings`：通过，零警告。
- 用户人工验收：在项目根目录运行 `target/debug/kb.exe smoke`，已确认看到 `PASS`。
- 最终配置的独立冷构建：**通过**。使用全新 `.local/cold-build-v0.0-20261027` 目录，离线从源码重新编译 Rust 与 Ladybug，耗时 17 分 08 秒；随后 6 项 Rust 测试再次全部通过。本机并行度为 4。

Rust 测试覆盖：SQLite 重启保留数据、较新 Schema 拒绝打开、迁移失败整体回滚、缺失数据库不静默创建、既有目录不覆盖，以及真实三库重启查询。跨进程测试使用 `知识库 smoke data` 目录。

查询实际调用 LanceDB Top-1、Ladybug 关系读取、SQLite 来源读取，再用 DataFusion JOIN。写入进程完全退出后，两个独立读取进程均返回：

```json
{
  "phase": "verified_after_process_restart",
  "sqlite": true,
  "lancedb": true,
  "ladybug": true,
  "datafusion": true,
  "joined_rows": 1,
  "path": "fixture://smoke/design.md",
  "vector_search": "exact_top_k_on_two_fixture_vectors_no_ann_index",
  "ladybug_library_source": "source",
  "ladybug_crate_version": "0.21.2",
  "ladybug_link_mode": "dynamic"
}
```

## 独立目录运行

`scripts/package-smoke.ps1`：**通过**。仅保留 Windows 系统目录的 PATH，运行新目录内 CLI 和应用 DLL，两个读取进程均正确返回，并输出 `PASS`。

本次验收包：`.local/packages/smoke-36fc8f96479e4e3cbd0fc8cf9167fdd9`。包含 `kb.exe`、Ladybug DLL、两份 OpenSSL DLL、OpenSSL 许可证、运行日志和 SHA-256。这是本机 Debug 开发验收包。

`dumpbin /DEPENDENTS` 已确认 CLI 直接依赖 Ladybug DLL 和系统/VC++ Runtime；Ladybug DLL 另依赖 OpenSSL DLL。没有发现 Python、Conda 或数据库服务的运行依赖；移除开发工具 PATH 后的运行也已通过。

## 复验

无需再次编译，在仓库根目录运行：

```powershell
.\target\debug\kb.exe smoke
```

应输出两份成功 JSON 和最终 `PASS`。每次使用新目录，数据默认保留在 `.local/smoke`。

重新编译参见 [Windows 开发说明](windows-development.md)。证据保存在 `.local/reports/dynamic-build.log`、`dynamic-tests.log`、`cold-build.log`、`cold-tests.log`、`package-smoke.log`、`runtime-provenance.json`、`openssl-provenance.json` 和 `dependencies.json`。

## 尚未覆盖

- 没有开发环境的全新 Windows 主机安装。
- VC++ Runtime 正式分发、原生第三方完整许可清单、签名与 MSI/安装包。
- 真实文档/代码/聊天导入、真实 Embedding、ANN、检索质量和性能基准。
- 生产增量索引、跨引擎恢复、统一 SQL 专用算子与 GUI。

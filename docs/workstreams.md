# Hetero KB 协作索引

| 卡 | 范围 |
| --- | --- |
| [01](tasks/integration.md) | 集成、接口、构建、发布、开发工具 |
| [02](tasks/ingestion.md) | 扫描、解析、分片、存储、向量 |
| [03](tasks/retrieval.md) | 召回、排序、图扩展、回答与引用 |
| [04](tasks/query.md) | SQL、优化器、原表统计与洞察 |
| [05](tasks/memory.md) | 记忆、反馈、长期任务与迁移 |
| [06](tasks/desktop.md) | 桌面交互、图谱与国际化 |
| [06A](tasks/plugins.md) | 插件与宿主 |
| [06B](tasks/remote.md) | 跨设备连接、授权与云端管理 |
| [07](tasks/qa.md) | 独立验收、留出集与[表格专项](table-query.md) |
| [08](tasks/mobile.md) | Android、会议转写与随身采集 |

## 按需查看

- [企业流程迭代与验收](enterprise-roadmap.md) · [跨系统证据测试](enterprise-validation.md) · [多核扫描和远端计算](cpu-indexing.md) · [内核变更与长任务](kernel-impact.md) · [数据库案例](db-kernel-eval.md)
- `python scripts/context.py 04` 取卡首和章节目录，`--section 验收` 只取对应节。也可直接看卡首。换独立目标时用新会话带上卡号、目标与阻塞，原问题的复现、修复和复测尽量放在一起。
- `git status --short --branch`、`git rev-parse --short HEAD` 后按路径看差异。并行任务协调同一文件的修改，隔离构建目录与测试库。新工作树不含未提交文件。
- 先用 `git grep -n -I -e 符号 -- 子目录` 缩小范围，在 PowerShell 可接 `| python scripts/context.py -`（最多 40 行、每行 200 字符，正文约 4000 字符，省略处回原文件查看）。查看指定行用 `python scripts/context.py 文件 --start 120`。测试长日志留本地，保留命令退出码，不写入密钥、邀请和私人数据。

## 交接

卡首写当前基线或边界、下一步，正文保留接口和失败语义、受影响卡、复测命令与结果、最小反例及未测项。替换过期状态，旧版按标签或 `git log -- 路径` 查。改卡后可跑 `python scripts/context.py --check` 检查入口和篇幅。摘要限 500 字符，单节 2000，整卡 4800。

## 复测环境

仅按所测组件设置，路径指本机 Release 构建。桌面需 WebView2、Node 和 Playwright，必要时设置 `NODE_PATH`。

```powershell
$env:PYTHONUTF8 = '1'
$kb = (Resolve-Path target/release/kb.exe).Path
$bridge = (Resolve-Path target/release/kb-agent-bridge.exe).Path
$model = (Resolve-Path .local/models/multilingual-e5-small).Path
$env:KB_DESKTOP_EXE = (Resolve-Path target/desktop/release/kb-desktop.exe).Path
```

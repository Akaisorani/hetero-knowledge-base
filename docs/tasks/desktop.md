# 06　桌面体验、插件与跨设备入口

[协作索引](../workstreams.md) · [插件子卡](plugins.md) · [连接子卡](remote.md)。已用首次启动的临时库复测中英文空状态与同题原文。**下一步在不同 Windows 缩放下核对动态内容、复杂图谱和真实宿主窗口。**

## 当前实现与设计

- [导航与表单](../../apps/desktop/ui/index.html)、[交互](../../apps/desktop/ui/app.js)、[语言](../../apps/desktop/ui/language.js) 和 [英文文案](../../apps/desktop/ui/english.js) 共同维护。统一用「知识库」「数据源」。新建时填名称并选父目录。知识库、库内数据源、插件检索范围分开，普通检索默认覆盖已启用来源。
- [关闭主窗口](../../apps/desktop/ui/window-close.js)默认每次询问，勾选「下次不再提示」会记住本次操作，取消或按 Esc 不保存。可在「通用设置」改回每次询问、最小化到系统托盘或直接退出。单击[托盘图标](../../apps/desktop/src/tray.rs)恢复窗口，右键菜单可直接退出。用 `first-library.cjs --window-close` 在 Windows 交互桌面复测关闭、恢复和重启。
- [后台扫描](../../apps/desktop/src/background_scan.rs)、[监控](../../apps/desktop/src/source_watch.rs)、[调度](../../apps/desktop/src/scheduler.rs) 和 [常驻读进程](../../apps/desktop/src/resident.rs) 协调前台检索与后台任务。进度要区分已发布、当前处理、未处理和失败文件。转入后台不能丢掉正在执行的任务。
- v1.8.1 通过 `withBatchYield` 暂停派发，按本次扫描的票据取消正在运行的分批进程，等进程退出后再执行前台操作。暂停、停用、移除和修改扫描规则只针对同一来源。安装更新、切库、修复、重建、切换计算设备、手动发布快照、备份迁移和优先索引让队列整体让路。检索、检查和下载更新可并行。保留已发布批次，未提交分区可能重做，盘点中断可重新盘点。升级失败恢复队列，成功则重启后按库恢复。
- 用 `first-library.cjs --interrupt-batch` 复测暂停、切换计算设备、停用及移除，`--scan-queue` 检查其他目录可插队。`linked-search.cjs` 模拟安装失败和重试，并在中英文界面同时扫描和检索，确认侧栏直接下载、验证后列出阻塞任务、任务结束后手动安装。`updates.mjs` 覆盖下载期间任务结束、安装准备期间新增任务及商店版。检查与下载阶段不应取消扫描，安装前必须释放锁。
- Windows 在线和离线包共用安装前检查。运行 `python scripts/verify-windows-update-locks.py` 验证桥接进程仍在运行、CRT 占用和拒绝改名时保留原桌面。复测中止后的新桌面配旧 kb-link，用签名版本修复，禁止降级。01 下版在独立账户复测宿主持续连接下的完整覆盖安装及重启。
- [图谱](../../apps/desktop/ui/knowledge-graph.js) 用颜色区分检索角色，图标区分格式。标题优先，位置和原件可核对。结果与节点双向定位。[综合回答](../../apps/desktop/ui/synthesis.js) 和 [原表统计](../../apps/desktop/ui/insights.js) 各有展示路径，统计可返回检索结果。
- [Agent 接入](../../apps/desktop/ui/host-connection.js) 管理安装与本机授权。[跨设备连接](../../apps/desktop/ui/links.js) 管理共享、身份与加入。宿主偏好由插件持有。桌面端不重复配置各宿主检索范围。

## 依赖与交付

[02](ingestion.md) 提供异步进度和预览。[03](retrieval.md) 提供证据与回答。[04](query.md) 提供统计及计划。[05](memory.md) 提供记忆节点。`app.js`、`index.html`、`english.js` 和 `first-library.cjs` 是共享文件，建议由桌面会话统筹修改。子卡分别维护宿主侧和连接协议。切库、切换来源和新查询后旧异步结果不能覆盖新状态。

## 已知问题与待办

1. 统计分组和部分服务端诊断仍有中文生成文本，英文界面需逐项排查。先区分系统文案与用户原文，避免翻译文件名、引用和 SQL 值。[早期说明](../desktop-sources.md) 中的项目收藏和固定返回条数不作为当前界面要求。
2. 追踪弱设备、大目录、空库、模型未配置、网络切断与缺失依赖下的提示。对同一路径反复扫描，确认不会多出同名来源、旧共享或旧统计。
3. 增补真实混合结果下的图谱拥挤、缩小后重开、鼠标锚点、拖动标签、嵌套弹窗与原文长图。合成角色测试不等于实际检索能召回所有类型。

## 验收标准与证据

- 建库取消不创建文件，已有目录不被覆盖。普通提交无重复设置。下拉框当前项唯一，文字选择清晰，两种语言无关键按钮溢出。外部点击只关闭最上层，扫描转入后台。
- 节点与结果回读同一对象、同一版本和对应页。重开图谱恢复合适视野，记忆与资料可区分。单库、跨库、授权失败和撤销都有明确反馈。
- `fb70c49` 的 Windows WebView2 临时库回归覆盖图谱角色、格式、版本、导航、清理，以及表格统计、两张工作表分别回读和返回检索。
- 1.8.4 Windows 离线解包后跑 `--languages`，9 页 × 3 种宽度（900、1024、1440）× 2 种语言均通过水平溢出和按钮裁切检查。随后用测试向量扫描同一合成目录，在 900 宽度分别用中英文界面词法检索 ALPHA_DOCUMENT，核对原文、完整路径和版本 1。每轮在 `.local/v13-ui/<UUID>` 单独保存两种语言的 18 张页面图和 2 张原文图。切库时 14 秒等待曾超时，现与主流程共用 90 秒上限。未测 Windows 系统缩放。

单点改动只跑对应场景。例如关闭行为只需 `node apps/desktop/tests/first-library.cjs --window-close`。以下是专项验收命令，按需选择。见[复测环境说明](../workstreams.md)，涉及检索时先确认独立合成数据已生成。

```powershell
node apps/desktop/tests/first-library.cjs --languages
node apps/desktop/tests/first-library.cjs --format-only --graph-roles
node apps/desktop/tests/first-library.cjs --format-only --table-trial
```

更多入口见[桌面测试脚本](../../apps/desktop/tests/first-library.cjs)。`--languages` 与 `--format-only` 分开执行，避免早返回跳过场景。

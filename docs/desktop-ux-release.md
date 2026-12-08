# 桌面体验与发行方案

## 桌面体验

按用户目标导航。先添加来源，再检索，当需要迁移、备份或接入 Agent 时打开对应页。把来源选择、索引状态和失败恢复放在同一任务内。默认值应可见，遇到异常应能恢复。设计用识别替代回忆、用就地进度代替等待时猜测。全文摘选、SQL 示例、外部数据源等低频入口就近折叠。测试从第一次导入到第一条可核对引文的操作次数、耗时和错误恢复。 [Nielsen 的可用性原则](https://www.nngroup.com/articles/ten-usability-heuristics/)

知识检索先提供直接命中和引用列表，再展示同一批证据与关系的图。范围为小、中、大，大范围降低相关性阈值并放宽候选上限。图可用滑轮和按钮缩放，节点可拖动和展开，也可由键盘在下方节点名单中选取。关系来自实际结果，点选后回读证据。范围和分页仍受引擎预算约束。 [Shneiderman 的信息可视化任务模型](https://drum.lib.umd.edu/items/155a868e-fb83-4115-9899-9187ea8c0498)

插件连接在首次建立本地索引后自动可用。新连接默认读写，已存在的只读设置继续有效，暂停状态跨重启保存。授权的写入内容是知识记录和记忆，对原件的访问走只读核验。DSH 支持选择随包 .tgz，也可复制命令或提示词。ChatGPT 页展示本机 ZIP 的位置及本地市场命令。该 ZIP 记录本机运行路径，适用于本机备份和检查。官方的本地市场适合这个版本，带本机 MCP 的公开 ZIP 提交通道需要发行资格。 [OpenAI 本地市场](https://developers.openai.com/plugins/build/plugins#build-your-own-curated-plugin-list) · [OpenAI 桌面专用插件提交](https://developers.openai.com/plugins/deploy/desktop-only)

跨设备连接用于访问另一台电脑上的资料，配置包括主机地址、主机 ID 和一次性邀请。配对成功后应用在本机保存设备凭据，原有凭据文件也可导入选择。SSH 转发仍依赖主机准备，跨设备服务保持由主机单独开启和授权。旧版凭据不必重新签发。 [远端工作区](remote-workspace.md)

PostgreSQL 示例清单描述连接、暴露的表和列，以及存放 DSN 的环境变量。URI 和密码保存在该变量里。查询优化器通过已实现的适配器判断关系下推能力。自研进程式适配器的能力握手按 SDK 契约处理。 [示例模板](../apps/desktop/ui/postgres-template.json) · [异构查询优化](heterogeneous-query-optimization.md)

## Windows 签名与自动更新

正式发布操作和 A → B 升级验收见 [Microsoft Store 发布与升级验收指南](microsoft-store-release.md)。

公开 Windows 默认渠道选 Microsoft Store 的 MSIX。通过认证后 Store 免费重签并负责分发自动更新。开发阶段用 `build-store-msix.ps1` 生成 x64 候选包，按需下载 E5，私有验收可使用单独的测试身份。正式提交需要 Partner Center 预留名称对应的 `Name`、`Publisher` 和 `PublisherDisplayName`。 [微软代码签名选项](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options) · [Windows 分发路径](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/choose-distribution-path)

GitHub Releases 保留预发行、独立离线安装包、插件包和校验值。独立 NSIS/MSI 渠道需要自动更新时，由开发者把 Tauri updater 编译进应用。用户只安装 Hetero KB。客户端检查版本，下载 GitHub Release 中的安装包并验证更新签名。安装在当前扫描和维护任务结束后进行。Tauri 的更新签名和 Windows 安装包的代码签名分别负责更新完整性与安装者身份。Store 安装走系统更新。 [GitHub Releases](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases) · [Tauri updater](https://v2.tauri.app/plugin/updater/)

应用已在 Microsoft Store 可搜索。两版商店签名 MSIX 的升级验收仍需覆盖普通用户权限、原工作区与引用回读、模型复用和插件调用，并核对宿主能否找到升级后的桥接组件。独立渠道仍需 GitHub 发布端点和更新签名密钥。DSH 继续随包分发，后续验证 GitHub 源安装和升级。ChatGPT 继续使用私有本地市场。 [Microsoft Store](https://apps.microsoft.com/detail/9NRRD306XKD9) · [升级验收](microsoft-store-release.md#4-用同一个产品走真实升级)

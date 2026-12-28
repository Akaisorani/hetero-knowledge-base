# 06A　Agent 插件与宿主配置

[协作索引](../workstreams.md) · [桌面主卡](desktop.md) · **下一步用内网 CAC 测试帐号做交互验收，跑 Linux 双架构原生工作流**。发版时核对内置包与独立包清单及原生窗口设置页，同时保留旧版桌面代理与同源 Web 回归。

## 当前实现与设计

- [DSH 清单](../../integrations/dsh/package.json) 标记 1.3.3。[组件声明](../../integrations/dsh/cordis.patch.yml) 只有一个 `heterokb`。[客户端](../../integrations/dsh/client.js) 与 [插件入口](../../integrations/dsh/index.js) 提供宿主设置和工具。旧版四个组件曾因重复服务名冲突，不能当作当前结构。
- [CodeAgent CAC](../../integrations/codeagent/README.md) 用单个 `heterokb.zip` 分发。Node 按平台启动包内 Windows x64 连接程序或 Linux x86_64、aarch64 通用 zipapp，后者需系统 Python 3 和 cryptography。独立宿主键 `codeagent`，入口为 `/hkb` 和 `/hkb-settings`。1.1.0 的 [Hook](../../integrations/codeagent/hooks/hooks.json) 在明确授权目录和个人目标库后，按 [CAC 回执规则](../../integrations/link/codeagent_capture.py) 捕获偏好、测试和已验证变更。模型工具不能开启；按授权隔离待写入表，提交前复核授权。不会自动迁移或更正旧偏好。
- [宿主设置](../../integrations/link/agent_settings.py) 提供 `read_settings`、`configure_retrieval` 和面板资源。Codex、Claude Code 的显示形式由宿主扩展能力决定。可用本地设置页或 `kb-link configure --agent codex --terminal`。首次加入、恢复身份及扩大授权由用户在本机完成，已获授权范围可由会话调整。
- [多库协调](../../integrations/link/hub.py) 合并本地、桌面已连接及插件另加的远端库。默认发现可用本机库，检索相关记忆和保存个人记忆默认开启，保留用户关闭决定。`recall_policy` 按问题及库数调整请求预算，仍有传输与上下文保护上限。自动捕获还需要宿主事件和相应目录授权。

## 依赖与交付

[06](desktop.md) 负责本机授权、安装包发现。[06B](remote.md) 负责加入、身份、远端路由和凭据。`hub.py` 的偏好及检索策略由本卡维护，服务器与授权变更由连接卡维护，修改同一文件时串行。[03](retrieval.md) 提供检索与回读，[05](memory.md) 提供读写及撤回。宿主选择只能缩小已有权限。

## 已知问题与待办

1. 版本声明允许安装不等于真实运行验证。核查内置包、独立包和旧版升级后是否都只有一个组件。发版时保留真实桌面、Web 模拟转发和普通浏览器三种结果。
2. 测无本地 HKB、已有本地库、桌面已连远端和纯 Linux 终端。确认宿主独立保存、同库不重复、清空选择不会重新启用全部库。核对当前 Codex 和 Claude 可用面板，缺失时展示可操作的替代入口。
3. [旧使用说明](../remote-link.md) 还有固定条数及历史版本示例，交付时按实际设置和测试矩阵更新。确认安装日志、工具返回和错误页面不暴露凭据。

## 验收标准与证据

- 在隔离配置安装、打开、保存、刷新、重启和卸载。分别用 Codex、Claude Code、DSH 查询同一合成标记并回读原件。宿主间设置不串用，无重复注册，禁用记忆后不读写。
- 只读授权、关闭选项、任意库 ID 和跨来源请求全部按授权拒绝。插件不替用户申请新权限。设置页不可访问时保留本机诊断和终端入口。
- `fb70c49` 记录的复测覆盖设置策略，包含默认值、宿主隔离、授权和面板契约。没有在日用宿主安装或升级。真实宿主差异见[历史验收](../validation-remote-link.md)。
- Windows DSH 0.3.0-rc.5 桌面代理发送 `dsh-desktop-session`，旧版用 `dsh-auth-*`。插件 1.3.2 在仅安装一份时也会返回 403。1.3.3 兼容两种名称，仍要求宿主已认证、本机回环、桌面标记和代理剥离来源头。
- 本机 DSH 桌面版从插件 1.3.2 升至 1.3.3，核对包内容并正常退出重启，原生「设置 → 知识库」可加载 4 个库并刷新。未改用户设置。保存与重读使用独立配置、模拟桌面转发及已安装的连接程序复测。

```powershell
python -B -m unittest discover -s integrations/link -p 'test_agent_settings.py'
node integrations/link/test_dsh_settings.mjs
```

已打包连接程序后可在临时配置运行 `python integrations/link/verify_settings.py target/link-helper/kb-link/kb-link.exe`。真实 DSH 测试另需[独立登录实例及合成测试数据](../../integrations/link/verify_dsh.cjs)，不要把登录日志提交到仓库。

## CodeAgent CAC

在 Windows 构建环境准备好 Release 的 kb、kb-agent-bridge 和 kb-transport，使用已安装 PyInstaller 和连接程序依赖的 Python。先重建两份连接程序，旧版不识别 `--agent codeagent`。

```powershell
python scripts/pack-link-helper.py
python scripts/pack-link-linux.py
python scripts/pack-codeagent.py
python -m unittest discover -s integrations/link -p test_codeagent_capture.py
python scripts/verify-codeagent.py --kb target/release/kb.exe
```

产物 `target/codeagent/heterokb.zip`。内网 CLI 1.2616.02 将 `${CAC_PLUGIN_ROOT}` 当作相对路径，1.0.0 可安装但 MCP 启动失败。1.1.1 的 MCP 和五个 Hook 均用 `${CODEAGENT3_PLUGIN_ROOT}`。验证脚本拒绝旧占位符。1.1.0 已测隔离网关远端个人库偏好读回。历史已测 PowerShell 和 Git Bash。

- Windows AMD64 用 HKB v1.8.4 发布的 CAC 1.1.1 和本机 Release 引擎复测。6 项单测、工具发现、版本原文、三类个人记忆与关闭授权通过。五种模拟事件覆盖 PowerShell 环境变量、路径展开、失败标记和 Stop 清理。Linux 在本机只测启动分支及 Windows Python 运行 zipapp。
- [Linux 原生工作流](../../.github/workflows/codeagent-linux.yml) 手动指定已发布的 HKB 版本。x86_64、aarch64 各自核对 Node 架构和发布包校验和，再用完整引擎跑同一组模拟事件。也可在目标机用 `/usr/bin/python3 -IB scripts/verify-codeagent.py --package heterokb.zip --kb /完整安装路径/kb`。本机无 Linux 环境，原生结果待补。
- 内网验收在独立测试帐号运行上面的带 `--kb` 命令，末尾追加 `--host CLI绝对路径 启动参数`。按该版本实际加载方法启用同包，参数中的 `{plugin}` 可替换为临时解压目录。脚本隔离 HOME、应用数据目录、项目及索引。请勿在参数中传凭据。核对 `/hooks`、工具调用和原文，按提示分两次输入，退出后填写六位数。脚本校对随机原文值、该偏好的自动保存回执及 MCP 原文。此模式不注入 Hook。查值依赖人工确认，不能据此认定另四类事件已触发。CAC FAQ 与早期上传模板的事件名有差异，上架、实际 stdin 和内网宿主加载均待实测。

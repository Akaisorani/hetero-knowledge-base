# 06A　Agent 插件与宿主配置

[协作索引](../workstreams.md) · [桌面主卡](desktop.md) · **下一步核对发版时内置包与独立包的清单及原生窗口设置页**。同时保留旧版桌面代理与同源 Web 回归，避免只用 Web 会话模拟新版桌面。

## 当前实现与设计

- [DSH 清单](../../integrations/dsh/package.json) 标记 1.3.3。[组件声明](../../integrations/dsh/cordis.patch.yml) 只有一个 `heterokb`。[客户端](../../integrations/dsh/client.js) 与 [插件入口](../../integrations/dsh/index.js) 提供宿主设置和工具。旧版四个组件曾因重复服务名冲突，不能当作当前结构。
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

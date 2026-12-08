# ChatGPT 桌面版私有插件

[Windows 快速入门](../../docs/get-started-windows.md#接入-chatgpt-桌面端)给出使用 Hetero KB 桌面应用生成市场和连接的操作。V0.9.9 已验证桌面安装和桥接检索。宿主原生调用请按 [V1.0 端到端验收指导](../../docs/chatgpt-desktop-acceptance.md) 验证。

`package_local.py` 生成用于本机测试的插件和 marketplace，并打包当前平台的桥接程序。连接文件留在用户原处。可用独立只读 profile（本地原生查询需在其中指定 `kb_path`），或者引用已配对的远程设备凭据。用户在桌面会话中使用已有宿主模型。

```powershell
python integrations/chatgpt/package_local.py --output .local/chatgpt-heterokb --bridge .\target\debug\kb-agent-bridge.exe --profile PATH_TO_PROFILE_JSON
codex plugin marketplace add ./.local/chatgpt-heterokb
```

在支持本地 marketplace 的桌面入口中安装 `heterokb`，用合成资料测试检索和回读。不同部署可用的桌面能力以实际客户端和工作区权限为准。公开提交含本地 MCP 服务的插件需要发行渠道批准。[私有 marketplace 安装说明](https://developers.openai.com/plugins/build/plugins) · [桌面专用插件提交条件](https://developers.openai.com/plugins/deploy/desktop-only)

生成器使用兼容格式 `.codex-plugin/plugin.json` 和 `.mcp.json`，以便当前客户端识别打包的本地 MCP 声明。

本机 profile 使用当前构建的桥。官方桌面程序生成的私有市场直接指向本机已安装的桥接程序。脚本生成的市场指向输出目录内的桥接副本，移动市场目录后需重新生成。新版本的 `get_connection_status` 用于区分连接可用、未配置或已撤销，以及旧会话的授权已变化。新会话使用 `@heterokb` 显式选中插件。

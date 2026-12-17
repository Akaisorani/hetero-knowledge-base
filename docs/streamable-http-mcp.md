# 远端 Agent 通过 Streamable HTTP 访问知识库

> 开发版推荐使用[跨设备连接与独立插件](remote-link.md)。共享和加入在同一页完成，Codex、Claude Code 和 DSH 使用同一份知识库列表。以下保留旧版本接口和测试说明。


知识库主机上的 `kb remote serve` 同时提供 `/mcp` 和原有远程 API。Linux 上的 Codex 等原生 MCP 客户端可直接连接 `/mcp`。远端保留自己的 Agent 和模型配置即可，HeteroKB 的可执行文件、索引及 Embedding 模型都留在主机。

## Windows 主机

在桌面版打开 **Agent 接入 → 远程 MCP**，点「启动服务」。如果另一台设备与主机在同一个受信任的局域网，可先勾选「允许同一局域网连接」，并选择对应的 IPv4 地址。服务启动后会显示可复制的连接地址。若 Windows 防火墙阻挡连接，点击「打开 Windows 防火墙」，仅允许查询组件通过专用网络。局域网直连使用未加密的 HTTP。访问其他网络时，使用 SSH 隧道或 HTTPS 代理。 [Windows 防火墙指引](https://support.microsoft.com/en-us/windows/security/firewall/risks-of-allowing-apps-through-windows-firewall)

点击「添加设备」，输入名称、选择已有索引的工作区、共享范围和权限。为同事选择[团队项目](team-collaboration.md)，并逐项检查来源。仅在需要共享所有可检索资料时选择「整个工作区」，再生成凭据。新凭据默认只读，可以在设备列表修改权限或撤销。设备的工作区在签发时绑定；要更换工作区，签发新凭据并撤销旧凭据。复制 Codex 或 Claude Code 配置即可粘贴到相应宿主的个人配置。复制内容包含设备令牌。关闭应用会停止由桌面启动的服务，已生成的凭据在下次启动后仍可使用。设备令牌在 Windows 本地使用用户级 DPAPI 加密保存。

### 命令行部署

沿用已授权的 [工作区 profile](validation-agent-integrations.md)。用独立 profile 或不同设备凭据区分用途。初次配对只有 profile 内的读取权限。需要保存笔记、记忆或其他已授权的变更时，profile 须有 `allow_write`，对应设备也须获得写入许可。

```powershell
$stateDir = Join-Path $env:LOCALAPPDATA 'HeteroKB-Remote'
kb remote serve --state $stateDir --listen 127.0.0.1:8787
```

在另一个终端，沿用同一服务状态目录并为一个远端 Agent 配对。把令牌转入该 Agent 的秘密存储。

```powershell
$stateDir = Join-Path $env:LOCALAPPDATA 'HeteroKB-Remote'
$profilePath = Read-Host 'Path to the workspace profile JSON'
$invite = kb remote invite --state $stateDir --profile $profilePath |
  ConvertFrom-Json
$credential = Join-Path $env:LOCALAPPDATA 'heterokb-research-agent.device'
$device = $invite.code | kb remote pair --url http://127.0.0.1:8787 --host-id $invite.host_id --credential $credential |
  ConvertFrom-Json
$mcpToken = kb remote mcp-token --credential $credential
```

需要写入时运行 `kb remote grant-write --state $stateDir --device $device.device_id`。停止该设备访问可运行 `kb remote revoke --state $stateDir --device $device.device_id`。同一个设备令牌适用于原有远程 API 和 `/mcp`，可为不同 Agent 单独配对。令牌属于设备凭据，应与其他服务密钥一样传递和存放。

## Linux Agent

默认监听 Windows 回环地址。桌面开启局域网连接后，Linux 可直接使用界面生成的地址和配置。已有 SSH 服务时，可在 Linux 建立端口转发。若已部署 HTTPS 反向代理，也可以使用代理提供的 `https://<主机名>/mcp`。代理应把 `Authorization` 和 `MCP-Protocol-Version` 传给后端。

```bash
ssh -o ExitOnForwardFailure=yes -N -L 127.0.0.1:8877:127.0.0.1:8787 user@windows-kb
```

在启动 Linux Codex 的环境中设置 `HETEROKB_MCP_TOKEN`，将以下配置加入 Codex 的 `config.toml`。令牌使用配对设备的令牌。

```toml
[mcp_servers.heterokb]
url = "http://127.0.0.1:8877/mcp"
bearer_token_env_var = "HETEROKB_MCP_TOKEN"
```

Claude Code 的 MCP 配置可以使用以下格式。 [Codex MCP 配置](https://developers.openai.com/codex/mcp) · [Claude Code MCP 配置](https://code.claude.com/docs/en/mcp)

```json
{
  "mcpServers": {
    "heterokb": {
      "type": "http",
      "url": "http://127.0.0.1:8877/mcp",
      "headers": { "Authorization": "Bearer ${HETEROKB_MCP_TOKEN}" }
    }
  }
}
```

Agent 可以用 `search_knowledge` 检索，按对象 ID 和文件版本调用 `get_evidence` 核对原文。拿到写入权限后，`apply_knowledge_change` 可提交变更，查询到的工具和可见资料按设备与 profile 实时核对。资料仍受来源和工作区授权限制。可用 `get_job` 确认发布状态。

## 实现范围

当前采用无会话的 JSON 响应，支持工具发现和调用。Agent 自己的模型可以直接使用工具结果。服务端反向调用宿主模型需要支持 MCP Sampling 的双向传输，现有 stdio 路径仍提供这项能力。HTTP 端点面向原生 MCP 客户端，会拒绝带浏览器 `Origin` 的请求。 [MCP Streamable HTTP 规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

## 2026-12-08 验收

桌面 WebView2 验收覆盖两个独立合成工作区，完成 GUI 启动、停止、重启、签发设备、提权降权、撤销、复制配置和版本化原文回读。关闭桌面后连接失效，重新启动桌面并开启服务后，保留有效凭据和撤销状态。通过 Windows 主机的私网 IPv4 验证局域网监听只提供 `/mcp`。从界面复制的配置分别交给真实 Codex 和 Claude Code，Codex 完成原文回读，Claude Code 显示连接成功。 [桌面验收脚本](../apps/desktop/tests/remote-mcp.cjs)

Windows 11 专业版 build 26300 运行和索引一个合成知识库。Ubuntu 24.04.5 x86_64 虚拟机中的独立测试账户只安装 Codex CLI 0.166.0，MCP 配置仅引用 URL 和令牌环境变量。通过 SSH 转发连接 Windows，真实 Codex 用本地测试模型驱动工具调用。只读凭据完成检索和版本化原文回读，写入工具对该凭据不可见，直接调用也被拒绝。写入凭据保存记录、回读版本 1，Windows SQLite 中正文正确，同一幂等键重试没有重复写入。验收还覆盖来源和工作区隔离、设备与 profile 双重授权、撤权后的拒绝及 Origin 校验。 [测试脚本](../crates/agent-bridge/tests/streamable_http.py)

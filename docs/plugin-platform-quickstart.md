# 企业模型与插件市场开发版

## 模型认证插件

Windows 1.7.1 支持从 ZIP 安装独立登录插件。[安装、启用和进程协议](model-auth-plugins.md)。下文的企业连接是独立的全局配置，有全局配置时需先停用它才能启用插件。

## 企业模型

Windows 开发版从 `%LOCALAPPDATA%/com.heterokb.desktop/enterprise-model.json` 读取企业模型配置。也可设 `KB_ENTERPRISE_MODEL_CONFIG` 指向另一份 JSON。安装到默认位置后，桌面内置查询与主动维护自动选择企业连接。使用命令行登录后重新打开桌面即可更新连接状态。临时使用 API Key 时，CLI 可显式传入 `--api-url`、`--model` 和 `--key-file`。已有 API Key 连接的配置和凭据仍由 `kb llm-config` 管理。

公司身份平台提供经授权的设备登录时，可以使用 OAuth Device Authorization。配置 `auth.type` 为 `oauth_device`，添加 `client_id`、`scope`、`device_url`、`token_url`、`revoke_url`。运行 `kb llm-auth login`，按 CLI 打印的地址和用户码在公司登录页授权。认证使用平台给出的访问和刷新令牌，推理使用 Bearer。该接入要求企业 IdP 已开启设备授权，并允许该客户端请求所需模型权限和刷新权限。 [设备授权协议](https://www.rfc-editor.org/rfc/rfc8628.html)

公司提供会话交换网关时，用下面的配置模式。域名需替换成企业批准的服务，示例使用保留域名。

```json
{
  "api_url": "https://model.example.com/v1",
  "model": "company-model",
  "user_agent": "example-model-client",
  "stream": true,
  "auth": {
    "type": "session_exchange",
    "exchange_url": "https://sso.example.com/exchange",
    "refresh_url": "https://sso.example.com/refresh",
    "revoke_url": "https://sso.example.com/revoke"
  }
}
```

从企业批准的登录工具取得短期、允许兑换的 SSO 会话，再通过 stdin 交给 `kb llm-auth login`。把会话直接输入管道或由企业工具输出至管道，避免写入命令参数和项目文件。交换网关会收到 JSON 的 `session` 与 `audience`，后者是最终推理 URL。续期和撤权访问各自的 URL，请求包含 `refresh_token` 与 `audience`。交换和续期返回 `access_token`、`expires_in`（秒），首次交换还需要 `refresh_token`。只保存授权后的令牌，使用 Windows 凭据管理器。企业专用网关字段不同可以通过部署方的适配器转换，浏览器会话的取得由企业登录工具负责。

推理请求发往兼容 OpenAI 的 `/chat/completions`，附加配置的 User-Agent 和 `X-Auth-Token`。SSE 在收到完整的 JSON、正常结束原因和 `[DONE]` 后交给 Agent 校验。模型返回 401 时，客户端尝试续期并重发一次。配置指纹绑定登录、令牌和模型目标，换端点、认证方式或模型后需要重新登录。

```powershell
kb llm-auth status
kb llm-config --mode test
kb llm-auth refresh
kb llm-auth revoke
```

撤权要求网关确认请求。已经移除的远端账号如果无法访问撤权端点，可用 `kb llm-auth forget` 清理本机凭据。

## 插件市场与包格式

在 Windows「插件市场」输入可信目录 JSON 的 HTTPS 原始文件地址或选择本机目录 JSON。搜索支持按插件名和仓库筛选，再次搜索可检查更新。目录项可用 `download_url` 指向[内部市场附件](internal-plugin-market.md)。未指定时使用 GitHub Release，校验固定标签和资产。两种方式都检查大小和目录中固定的 SHA-256。选择支持的版本后，勾选信任提示并授权当前工作区。新摘要对应新授权。回滚会切到本机保留的上一个版本。

当前以用户选定的目录作为信任根。可信进程模式下，插件拥有本机当前运行账号的操作系统权限。1.8.8 起，新安装的插件和从旧版迁移的插件默认启用，包括旧版从未授权或已撤销授权的插件。所有知识库共用一个开关，停用后无法发起新调用，更新和回滚保留开关状态。命令行使用 `kb plugin disable HOME ID` 和 `kb plugin enable HOME ID`。发布者签名或构建证明、系统级目录和网络隔离属于后续版本。公开 Release 可直接读取。读取有权限的私有 GitHub Release 可用 `KB_PLUGIN_GITHUB_TOKEN`，该凭据用于 GitHub API。

目录格式为 `{"version":1,"releases":[...]}`。每项包含 `id`、`name`、`release`、`platform`（例如 `windows-x86_64`）、`requires_host`、`repository`（`owner/repo`）、`tag`、`asset` 和 `sha256`。ZIP 根目录包含 `plugin.json`、平台可执行文件和所需数据文件。清单例如

```json
{
  "version": 1,
  "id": "demo.handbook",
  "release": "1.0.1",
  "source_protocol": 1,
  "entry": "kb-demo-virtual-source.exe",
  "requires_host": ">=0.9.9, <2.0.0",
  "permission": "trusted_current_user"
}
```

## 虚拟来源 SDK

Rust 调用 `kb_engine_sdk::source::read/write`。其他语言也可按同样的 JSON 协议实现。单次调用经 stdin 请求和 stdout 响应，带版本、来源名称及操作。当前支持文本和 Markdown。示例使用合成手册。搜索、原文回读和快照可通过桌面已安装的同一插件执行。

```powershell
$pluginHome = Join-Path $env:LOCALAPPDATA 'com.heterokb.desktop/plugins'
kb plugin enumerate $pluginHome demo.handbook .local/knowledge handbook
kb plugin changes $pluginHome demo.handbook .local/knowledge handbook s1
kb plugin open $pluginHome demo.handbook .local/knowledge handbook decision r1
kb plugin snapshot $pluginHome demo.handbook .local/knowledge handbook .local/handbook-snapshot
kb ingest --data-dir .local/knowledge --root .local/handbook-snapshot
```

列举固定快照，分页检测重复游标和重复对象。打开文档时检查返回的 ID 与修订；旧版本可由插件继续提供，缺失时明确报错。增量清单可报告更新和删除，过期游标会提示重新抓取快照。导出在新目录暂存，每八个对象落盘，重试校验已保存的文档与快照身份。全部完成后原子发布目录，再由普通索引入口摄取。导出清单保留对象 ID、修订、来源定位和内容摘要。需要对同一个来源持续增量更新时，请注册[托管连接器](managed-connectors.md)。独立快照仍可用于核对旧引文。

## 开发验收

构建后用回环 HTTP 服务测试，不需要真实企业账号、GitHub 凭据或模型 token。

```powershell
./scripts/build.ps1 -Offline
python -B scripts/verify-plugin-platform.py --kb target/debug/kb.exe --example target/debug/kb-demo-virtual-source.exe
```

加上 `--desktop target/desktop-im/debug/kb-desktop.exe` 可用 WebView2 回归测试操作插件市场，需准备桌面测试使用的 Node.js 和 Playwright。真实企业 IdP 与实际 GitHub 插件制品需按各自部署配置另行验收。

市场测试使用两个版本的合成手册插件。验证项包括发现固定制品、拒绝摘要不符与越界 ZIP、旧版迁移、跨库启用、停用后拒绝、更新与回滚保留停用状态。66 份样本覆盖分页和中断续导，导入后可回读原文。企业测试覆盖设备登录、会话交换、令牌到期与 401 续期、主动撤销与服务端撤权，以及截断 SSE 拒绝。

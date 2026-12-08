# IM 实时推送协议 v1

Hetero KB 使用一个 HTTP 接收地址处理 QQ、微信、WeLink 及其他来源。历史文件仍通过「来源目录」导入。实时接收器把消息写成已有的聊天来源格式，因此消息和历史导出可用同一套检索、SQL 和引用入口。

## 发送方接入

请求为 `POST /v1/im/events`，请求头为 `Authorization: Bearer <发送端令牌>` 和 `Content-Type: application/json`，正文为 UTF-8。每次发送一条事件。接收器按令牌核对平台、租户、账号和会话白名单。首次部署选 HTTP POST，发送端可以独立重试每条事件，协议不依赖持久在线连接。

```json
{
  "version": 1,
  "source": {
    "platform": "qq",
    "tenant_id": "personal",
    "account_id": "qq-bot-1"
  },
  "conversation": {
    "kind": "group",
    "id": "release-room",
    "title": "发布联调群"
  },
  "event": {
    "type": "message.upsert",
    "message_id": "msg-101",
    "revision": 1,
    "occurred_at": "2026-12-09T10:00:00+08:00",
    "message": {
      "sent_at": "2026-12-09T10:00:00+08:00",
      "sender": {"id": "user-17", "name": "小林"},
      "text": "本周五下午执行发布演练，先完成回滚校验。"
    }
  }
}
```

| 字段 | 规则 |
| --- | --- |
| `source` | `platform` 使用 `qq`、`wechat`、`welink`、`feishu` 等小写标识。支持数字、下划线和连字符。租户和账号使用稳定 ID |
| `conversation` | `kind` 为 `group`、`direct` 或 `channel`。使用原生会话 ID。展示用 `title` 可省略 |
| `event` | 新消息和编辑使用 `message.upsert`，每次携带完整的当前正文。撤回使用 `message.withdraw`，省略 `message` |
| `message_id` 和 `revision` | 上游原生消息 ID 使用字符串。修订号从 1 开始，每条消息单独递增。相同事件重试时复用原修订号、时间和正文。没有原生修订号的适配器应持久化自己的编号 |
| 时间与回复 | `occurred_at` 是本次事件的发生时间，`sent_at` 是首发时间，使用带时区的 RFC3339。可选的 `reply_to_id` 指向同会话的原消息 |
| `sender` 与正文 | 发送人使用稳定 ID，可附显示名称。可用 `role: "bot"` 标记机器人生成的回帖。正文为非空文字，最多 32 KiB，v1 只索引文本消息 |

[QQ 群消息](../integrations/im/examples/qq-message.json) · [微信私聊和回复](../integrations/im/examples/wechat-message.json) · [QQ 撤回](../integrations/im/examples/qq-withdrawal.json) · [可复用的 JavaScript 发送函数](../integrations/im/send-event.mjs)

### 应答、重试和索引

| HTTP | 结果 | 发送方行为 |
| --- | --- | --- |
| 200 | `stored` 已保存，`duplicate` 已保存过，`stale` 已有较新版本 | 都可确认这次投递。读取索引受桌面监控或扫描进度影响 |
| 400、413、415 | 版本、内容字段或请求大小错误 | 修正提交内容。请求正文上限 128 KiB |
| 401、403 | 凭据无效或超出账号、会话范围 | 更新接收端配置或凭据 |
| 409 | 同修订号内容冲突，或试图恢复已撤回消息 | 核对上游版本和映射 |
| 408、503 或连接中断 | 未收到确定应答 | 退避后重发同一事件。批量通道宜使用持久发送队列 |
| 507 | 会话达到当前文件容量 | 保留未确认消息，待容量问题处理 |

接收器按平台、租户、账号、会话类型和 ID 定位文件。每条消息只保存最新事件，撤回保留一个无正文的状态。即使先收到撤回，也能拒绝迟到的旧正文。通过同目录原子替换提交，一次实例重启后仍可识别重复提交。旧版的 OneBot 接收地址已移除，以前索引过的 JSON 来源仍能读。离线历史和实时来源使用独立身份，跨来源合并需先确认平台 ID 是否能对齐。

本版每个会话一个文件，上限 2 MiB 或 10,000 条消息状态，包括撤回记录。单个接收器写一个来源目录。HTTP 成功应答表示消息已写入该目录。开启 Windows 桌面的文件监听后，后续自动扫描与索引由现有流程完成。撤回会使已发布的当前证据失效。此前导出的备份或宿主对话里的摘录仍按各自保留策略处理。

## Windows 本机试用

从仓库根目录执行。先生成两份不同的随机令牌。此示例将一个 QQ 群和一个微信私聊写入同一个来源目录。

```powershell
$env:HETEROKB_IM_QQ_TOKEN = python -c "import secrets; print(secrets.token_hex(32))"
$env:HETEROKB_IM_WECHAT_TOKEN = python -c "import secrets; print(secrets.token_hex(32))"
$imInbox = Start-Process python -WindowStyle Hidden -ArgumentList @(
  '-B', 'integrations/im/inbox.py', '--directory', '.local/im-inbox',
  '--config', 'integrations/im/examples/senders.json'
) -PassThru
```

接收器启动后，在同一个 PowerShell 窗口发送：

```powershell
$env:HETEROKB_IM_TOKEN = $env:HETEROKB_IM_QQ_TOKEN
node integrations/im/send-event.mjs integrations/im/examples/qq-message.json
$env:HETEROKB_IM_TOKEN = $env:HETEROKB_IM_WECHAT_TOKEN
node integrations/im/send-event.mjs integrations/im/examples/wechat-message.json
```

接收服务默认绑定 `127.0.0.1:8181`。如果发送端在另一台设备，可在可信网络内通过 HTTPS 代理把此路径转发到回环地址，并保留鉴权头。随接收端配置分别管理发送方令牌，修改配置后重启服务。实际令牌只出现在环境变量中，示例配置仅包含变量名。

第一次发送后，在桌面「来源目录」添加输出目录，按需预览、选择会话并建立索引，再开启「文件变化时增量扫描」。如果按会话限定，新授权的会话需要重新预览和选择。也可登记一个仅由接收器写入的专用目录，以自动纳入服务端白名单允许的所有会话。

## DSH 和 ChatGPT 的职责

```mermaid
flowchart LR
  Bot["DSH-IM 机器人"] --> Session["DSH 会话"]
  Session <-->|"MCP 检索、引用和保存选定知识"| KB["Hetero KB 工作区"]
  Adapter["独立授权采集端"] -->|"实时消息"| Inbox["Hetero KB IM HTTP"]
  Inbox --> KB
```

**DSH 会话由宿主管理。** 进到 Agent 的 DSH-IM 消息留在 DSH 会话中。DSH 会话日志目前没有自动同步到 Hetero KB。连接获准写入时，用户可以让 Agent 保存选定的项目结论、知识记录或记忆。[DSH 会话持久化](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/persistence.md) · [Hetero KB 的 DSH 插件](../integrations/dsh/README.md)

**ChatGPT 插件通过 MCP 使用知识库。** 检索、引用与获授权写入沿用插件原有能力。需要独立推送聊天消息时，由获授权的采集端使用本协议。

验收脚本 `python -B scripts/verify-work-im.py` 需要 Node 运行示例发送端。它验证同一 HTTP 端口接收两个平台、账号及会话隔离、编辑、撤回、消息版本和接收器重启重放。Windows WebView2 的 `--im-inbox` 测试已从真实的本机 HTTP 请求走到自动索引、引用回读和撤回后的索引更新。[桌面验收脚本](../apps/desktop/tests/first-library.cjs)

# QQ 与微信实时接入

开发版支持两种授权机器人。仅收取平台实际投递的新增文本，不读取本机聊天数据库，不接管客户端进程。测试覆盖合成平台和真实 HKB 引擎。尚未用真实机器人账号联调。

| 包 | 平台允许接收的范围 | 连接方式 |
| --- | --- | --- |
| [QQ](../integrations/connectors/packages/qq.zip) | 机器人收到的群内提及、机器人私聊 | [腾讯 QQ Bot Webhook](https://github.com/tencent-connect/qqbot-nodejs/blob/main/src/protocol/transport/webhook.ts) |
| [微信](../integrations/connectors/packages/wechat.zip) | 发给已绑定 ClawBot 的私聊文本 | [腾讯微信 iLink getUpdates](https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md) 长轮询 |

## 桌面安装

1. 使用包含此功能的 HKB 和 kb-link。启动进程之前，在当前运行账号的环境中设置相应机器人凭据。请勿将凭据填入需求、配置文件、截图或聊天。多个账号可用变量名后缀，例如 `HKB_IM_WECHAT_TOKEN_WORK`。
2. 打开「数据源 → 自动接入 → 安装 IM 适配包」，选择上表对应 ZIP。核对显示的摘要。安装只保存经过校验的字段映射，不启动机器人。包绑定到当前工作区。
3. 设置实例名，替换生成配置里的 `CHANGE_ME`。填写机器人账号 ID 和平台原生会话 ID，按需增加会话。输入的 `token_env` 是环境变量名。点击「验证并预览」，确认范围后启用。预览校验配置和包内容，启用后才连接。无凭据时会显示监听错误。
4. 查看「已收 / 已发布 / 积压」和最近错误。等待已发布水位前进后，使用「知识检索」选择对应连接器。关闭桌面或切换库会停止服务，需要常驻时用[同一托管服务](managed-connectors.md)的 `serve`。一个实例只运行一个调度器。

### QQ

- 使用 QQ 开放平台的 Bot AppID 和 AppSecret。将 AppSecret 放入 `HKB_IM_QQ_SECRET`。账号 ID 填 AppID。群使用 `{"kind":"group","id":"实际 group_openid"}`，私聊使用 `{"kind":"direct","id":"实际 user_openid"}`。不能用普通群号或 QQ 号代替开放平台标识。
- 在开放平台订阅获准的 `GROUP_AT_MESSAGE_CREATE` 与 `C2C_MESSAGE_CREATE`。将受控的公网 HTTPS 回调路径转发至本机 `http://127.0.0.1:8182/qqbot/webhook`。仅转发这个路径，保留原始 JSON 字节、Content-Length 和签名头。支持修改端口。不要把 HKB 其他接口暴露到公网。
- 按[腾讯 SDK 的签名协议](https://github.com/tencent-connect/qqbot-nodejs/blob/main/src/protocol/transport/webhook-verify.ts)处理地址验证和请求验签。成功投递在持久接收后确认。合法但不在白名单内的消息忽略。相同消息重试不重复入库，同 ID 异文报告冲突。服务停机期间未获平台重投的消息无法靠本适配器补齐。

### 微信

- 需要已授权 ClawBot 的 iLink Bot 令牌，放入 `HKB_IM_WECHAT_TOKEN`。账号 ID 填绑定的机器人 ID，允许的发件人使用 `{"kind":"direct","id":"实际 from_user_id"}`。需通过官方渠道另行完成账号绑定。当前宿主未提供扫码登录。
- 宿主只向固定的 `https://ilinkai.weixin.qq.com/ilink/bot/getupdates` 发起长轮询，不需要入站端口。请避免与其他消费同一机器人消息流的实例并行运行。只接收用户私聊，合并同一消息中的多个文本项，跳过群消息、机器人回复和媒体。
- 整页允许接收的事件持久化后才更新本机 `ilink.json` 游标。部分写入后断线可按消息 ID 重放。队列已满、字段不合法或消息冲突时不推进游标。鉴权失效时暂停轮询，更新环境变量后重启服务。平台可供回放的历史范围取决于服务端。

两个适配器只处理新增事件，不推测撤回和编辑。通用 [IM v1](connector-im.md) 的编辑、撤回能力需上游提供相应事件和修订号。已入库正文沿用工作区的共享、备份、检索和回答策略。暂停采集保留历史，移除实例同时删除该实例的本地队列和索引。

## 自动开发与安装验收

分别输入「开发 QQ 官方机器人实时采集连接器」或「开发微信 ClawBot 实时采集连接器」。识别到单个平台时本地规划直接选择事件推送，不把描述另发给规划模型。可以导出开发任务并显式启动外部 Codex。开发任务仅含需求、协议说明和合成样例。外部 Agent 按自身授权和额度运行。

开发任务要求生成原生事件的字段映射、独立参考转换器和离线测试。HKB 托管网络、签名、凭据、白名单、持久存储和索引发布。只接管 ZIP 根目录唯一的 `im.json`。宿主限制事件类型和字段路径，不允许可执行文件、网络地址、命令或凭据。当 Windows 沙箱生成的文件不可读时，宿主会校验 Codex 最终返回的 JSON 并重新打包，输出 `*-host.zip`。桌面安装生成物前再次核对 SHA-256。

本次交付使用 Codex 的结构化结果打包。可用 `Get-FileHash` 核对仓库内制品。

| 包 | SHA-256 |
| --- | --- |
| qq.zip | `b9ae874ad946d1b69d8add30502282259518b495af875712a351b2e46fab7602` |
| wechat.zip | `9f480b48917021f8585ff904efb588b893c0274bcc042810944f63408d9c3d66` |

源码复测需要 Python 3.11+、[连接组件依赖](../integrations/link/requirements.txt)和编译后的引擎。以下命令在仓库根目录运行。测试使用独立临时目录，不读取生产机器人令牌，不索引测试脚本或预期。

```powershell
python -B -m unittest -v integrations.connectors.test_im_adapters
python -B scripts/verify-im-adapters.py --kb target/release/kb.exe
$env:KB_DESKTOP_EXE = (Resolve-Path target/desktop/release/kb-desktop.exe).Path
node apps/desktop/tests/first-library.cjs --connectors
```

若需要重新委托 Codex 开发两个适配器并运行相同验收，显式执行下列命令。新任务目录保留，可能消耗外部服务额度。

```powershell
python -B scripts/verify-im-adapters.py --develop (Join-Path .local ([guid]::NewGuid().ToString()))
```

独立验收覆盖安装前摘要不符、额外可执行文件、验签拒绝、两种 QQ 会话、微信游标、媒体与范围过滤、重复消息冲突、停启和重放。两轮发布后，真实引擎中有两个稳定来源和四条消息，SQL、文本检索与旧引用回读均通过。WebView2 测试验证打包后的 QQ 签名接收、自动发布和微信安装预览。测试没有连接公网回调或真实微信服务。

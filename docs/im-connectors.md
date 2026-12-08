# QQ、微信和 WeLink 聊天接入

更新于 2026-12-09。用户已用真实 QQ 群导出完成扫描和检索。接入后的新消息可以由外置采集插件通过统一 HTTP 协议推送到同一套索引流程。历史覆盖和实时可见范围分别记录。

| 场景 | 公开方案及覆盖范围 | Hetero KB 当前入口 |
| --- | --- | --- |
| QQ 个人历史 | Mirai、go-cqhttp 和 NapCat 是社区方案。QQChatExporter 的 Windows 版本依赖 NapCat。NapCatQQ 主仓库已发布结束公告，采集能力随客户端和账号环境变化。[Mirai](https://github.com/mamoe/mirai) · [go-cqhttp](https://github.com/Mrs4s/go-cqhttp) · [NapCat 公告](https://github.com/NapNeko/NapCatQQ/blob/main/README.md) · [QQChatExporter](https://github.com/shuakami/qq-chat-exporter) | 导入已经取得的 QQChatExporter JSON，按群聊或私聊选择 |
| 微信个人历史 | 微信客户端的备份迁移面向设备之间恢复。社区中的 WeFlow 等工具曾提供 ChatLab 格式导出。本轮确认的是导出格式，没有验证客户端、版本或账号的采集能力。[微信聊天迁移](https://consumer.huawei.com/cn/support/content/zh-cn16058724/) · [WeFlow 项目记录](https://github.com/hicccc77/WeFlow/issues/1163) · [ChatLab 格式](https://github.com/ChatLab/ChatLab/blob/main/docs/cn/standard/chatlab-format.md) | 导入已有的 ChatLab JSON 或 JSONL |
| WeLink | 官方文档提供企业应用授权及消息操作，例如把选中的消息转发到邮箱。尚未找到公开的普通用户全量会话历史 API。企业内优先使用管理员批准的导出或事件回调，内容范围以实际授权为准。[企业应用接入](https://open-doc.welink.huaweicloud.com/docs/quickstart/isv/freeapp_third.html) · [消息操作](https://support.huaweicloud.com/usermanual-welink/welink_appuse_02.html) | 导入组织已批准的资料。需要按会话、人员和时间查询的导出可转换为 ChatLab 或 Hetero KB 消息格式。已用合成数据验证格式，尚未联通真实租户 |
| DSH-IM | QQ 通道使用官方机器人，微信通道扫码绑定 iLink 机器人。消息可见范围由平台和机器人权限决定。实际提交给 Agent 的消息由 DSH 会话保存。[DSH-IM 通道说明](https://github.com/xmanrui/dsh-im) | Hetero KB 插件可检索、核对引用，以及按用户请求保存选定的知识或记忆。整个 DSH 会话目前不会随插件接入自动索引。[宿主接入边界](im-push-api.md#dsh-和-chatgpt-的职责) |
| 各平台实时消息 | 由获准的接入端将收到的消息及撤回转换为统一格式，再推送给 Hetero KB。 | 统一 HTTP 接收器支持来源和会话白名单，用 QQ、微信合成推送验证。[实时推送协议与发送示例](im-push-api.md) |

## Windows 导入历史消息

1. 将打算索引的聊天导出副本放在专用目录。打开桌面版的「来源目录 → ＋ 添加来源」，选择该目录。
2. 展开「限定聊天导出的会话」，选中导出文件，点击「预览会话」。可以依次预览同目录的多个文件，勾选要导入的会话。
3. 点击「扫描并索引」。在「知识检索」输入聊天里的关键词，点击「核对原文」。引用指向本地导出文件、版本和消息 ID。SQL 可以查询 `knowledge.messages`。

同一来源重新提交会话选择时，保留需要继续索引的已勾选项。普通目录扫描表示授权索引目录内全部受支持的文件。当前每个聊天导出最大 2 MiB，长会话可从导出端按范围缩小文件。可持续更新的导出尽量保持原路径和原生 ID。缺少稳定账号或会话 ID 时使用文件身份，移动文件后应重新预览并核对权限。

QQChatExporter 导入纯文本，排除标记为已撤回或系统的记录。ChatLab 0.0.1 和 0.0.2 导入文字和文字回复。导出提供原生回复 ID 时可建立到原消息的边。媒体、附件正文和平台消息回链不随这两个适配器导入。导入和使用内置 Agent 是两步，工作聊天若要求留在本机，可在「Agent 配置」关闭主动维护，并使用关键词或本地语义检索。

## 插件分工与后续工作

采集端宜采用独立、按需安装的外置插件。平台登录、授权状态、版本兼容和推送由采集端承担。KB 内置格式适配器共享会话范围、去重、时效索引和证据引用，统一由现有的工作区权限保护。这个分工也适用于飞书、钉钉、Telegram 等后续来源。

1. **把已授权的导出接进来。** 在平台侧确认账号、会话、时间范围和授权。对快照格式按原子文件交付处理。小范围验证真实导出的发送人、时间、回复和准确引用。
2. **让持续消息可恢复。** 为长期会话加入按时间分片和持久游标。身份用平台、租户、采集账号、原生会话和消息 ID 联合确定。事件持久化后再推进发布点。撤回同步应覆盖索引和派生知识，快照与实时有重叠时按上游权威 ID 合并。当前历史导出与实时推送采用独立来源身份。
3. **接通企业授权来源。** WeLink 优先验证企业授权的导出或回调。

合成回归由 `python -B scripts/verify-work-im.py` 执行。覆盖文件格式预览、会话隔离、时间、回复、逐条原文、损坏导出恢复、发送端权限、重复推送及撤回重放。Windows WebView2 还通过了 ChatLab 会话选择、监听原子替换、读取新版本引用和隔离未选私聊的测试。[桌面测试](../apps/desktop/tests/first-library.cjs)

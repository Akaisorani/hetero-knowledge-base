# Hetero KB Windows 快速入门

## 安装并查到第一条引用

1. 在 Microsoft Store 搜索 **Hetero Knowledge Base**，确认发布者为 **Han Yue** 后安装。也可在 GitHub Release 下载 Windows x64 在线包或完整离线包，并用同页的 `SHA256SUMS.txt` 核对文件。 [Microsoft Store](https://apps.microsoft.com/detail/9NRRD306XKD9) · [GitHub Release](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest)
2. 打开 Hetero Knowledge Base，在「数据源 → 添加目录」选择已有的 Markdown、文本或 PDF 目录。保留默认的工作区，点击「扫描并索引」。也可以先「预览文件」确认范围。扫描窗口会显示当前阶段、正在处理的路径和完成后的失败明细。
3. Store 版和独立在线版在首次建立语义索引时会准备约 465 MiB 的本地 E5 模型。以后使用同版本模型时复用本机文件。完整离线版已带模型。完成后在「知识检索」输入一个资料里的词，点结果中的「核对原文」。关系图可拖动、缩放和展开。

开发版可在「知识库管理 → 本地模型 → 本地推理设备」选择一块显卡或仅使用 CPU。默认索引优先用显卡、检索用 CPU。[查看设备策略](desktop-priority.md)

开发版在「LLM 配置」连接模型并启用自然语言查询后，提交文本问题默认会生成综合回答。点回答里的数字即可核对原文，也可以在「引用来源」和「全部结果」之间切换。「回答设置」可为当前工作区关闭自动回答，关闭后仍可点击「综合回答」。生成回答会将问题、相关原文节选、领域知识和匹配的任务方法发送给所选模型。DSH 和 Codex 的常规检索不受此开关影响。[查看支持范围](desktop-sources.md#综合回答与引文)

工作区默认保存在当前用户的 AppData 中。点击窗口底部的数据位置可以在资源管理器打开。普通索引、知识检索和直接 SQL 使用本地引擎。下面两种外部接入使用各自宿主的模型。用 Hetero KB 桌面自身的自然语言查询和后台维护时，可在「LLM 配置」为两者设置同一个模型服务。后台维护使用少量节选提炼有原文支持的决策、偏好和事件，可以随时关闭。

以下接入步骤使用 GitHub 1.2.0 的界面名称。如果已安装的版本没有「Agent 接入」页，可在「索引管理」查找插件设置。

可在「LLM 配置 → 领域知识」为当前工作区填写术语、别名和分类规则。内置 Agent 处理本机查询和知识摄取时会把这段文字发给所选模型服务。[领域知识的作用范围](embedded-agents.md#为工作区设置领域知识)

## 接入 DeepSeek Harness 桌面端

1. 首次索引完成后打开「Agent 接入 → DeepSeek Harness」，点击「打开插件包位置」。安装包已带桥接组件。命令行用户可以复制安装命令，也可以复制提示词给宿主 Agent。
2. 在 DeepSeek Harness 桌面端点「插件 → 添加插件」或「安装第三方插件」，选择上一步打开的 `dsh-heterokb` 插件包。按提示启用。`.tgz` 保持原样。[DSH 插件安装说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/client/ui-plugin-manager/README.md)
3. 使用 DSH 已选的模型开启新会话，发送「请用 Hetero KB 查找关于〔资料主题〕的原文，告诉我文件名和引用」。首次安装 Harness 时在它自己的模型设置中配置一次。

当前发行方式是本地安装包。命令行、独立配置和项目记忆可按需使用。[DSH 进阶接入](../integrations/dsh/README.md)

## 接入 ChatGPT 桌面端

1. 打开「Agent 接入 → ChatGPT」，点击「复制安装提示词」，交给支持运行本机命令的宿主 Agent。也可以在安装了 Codex CLI 的 PowerShell 粘贴本地市场命令。页面可定位生成的 ZIP，供检查和备份。依赖本机桥的这个版本通过本地插件市场安装。[OpenAI 桌面专用插件说明](https://developers.openai.com/plugins/deploy/desktop-only)
2. 重启 ChatGPT 桌面应用。在支持本机插件的 Codex 或 Work 中打开「Plugins／插件」，选择 `heterokb-local`，安装 `heterokb`。在「此电脑」的新会话里用 `@` 从菜单选择 `heterokb`，再发测试问题。也可以在 ChatGPT 插件详情点击「立即试用」。[OpenAI 本机插件市场说明](https://developers.openai.com/plugins/build/plugins#build-your-own-curated-plugin-list)

新建本机连接默认读写，允许保存知识和记忆。SQL 和来源原件为只读。升级保留已有只读选择。摘录可能进入所选宿主的模型请求和对话记录。「暂停插件访问」同时停用两种本机插件的访问。新版宿主原生调用复验可沿用 [V1.0 ChatGPT 桌面验收指导](chatgpt-desktop-acceptance.md)。

## 同一局域网接入 Codex 或 Claude Code

在「Agent 接入 → 远程 MCP」勾选局域网连接并启动服务。在设备列表添加远端设备，选择已索引的工作区和只读或读写权限，复制对应 Agent 的配置。远端只需使用自己的 Agent，无需安装 Hetero KB。Windows 防火墙的设置入口和连接说明在同一页面。 [远程 MCP 接入说明](streamable-http-mcp.md)

## 自动维护来源和分批扫描

导入大目录时可勾选「分批建索引」。点击扫描窗里的「转到后台」即可继续使用桌面。已完成的批次立即参与检索，关闭桌面后下次打开会继续未完成的批次。需要用其他磁盘存储大型索引时，可以先在「知识库工作区」保存新的存储路径。[容量说明](workspace-scale.md)

「数据源管理」默认在文件变化时增量扫描。目录和单个聊天记录可分别扫描、停用或移除索引。已登记路径移走时会显示不可用并保留旧索引，移回原路径会恢复监控。没有保存过文件类型选择的旧来源，需先手动扫描一次。网络盘无法启动文件监控时可以选定时扫描。[Windows 文件通知机制](https://docs.rs/crate/notify/8.2.0)

在「数据源 → 添加聊天记录」选择 QQChatExporter JSON 或 ChatLab JSON / JSONL，预览并勾选要导入的会话，只登记所选文件。如果该文件已被父目录索引覆盖，可以先移除父目录的索引，再单独导入。[聊天记录导入与实时接收](im-connectors.md)

在「数据源 → 添加数据库」复制 PostgreSQL 清单模板，替换连接信息和可查询的表，再添加填好的文件。「数据源管理」可单独停用或移除每份清单。数据库表通过统一 SQL 查询。

## 升级与目录选择

- 从 V0.9.6 切换到在线版时，直接运行新版安装程序。安装程序保留原包中的 E5 文件供新版本校验和复用，原工作区和引用沿用既有索引。
- 预览会显示所选资料的合计大小。达到单次扫描上限时，可限定文件类型或选择更小的目录。如果已有成功索引的父目录，子目录已在其范围内。要独立管理，选择另一工作区；尚未成功发布的旧失败登记可以在重试时自动释放。
- 「知识库管理 → 知识库工作区」可以查看磁盘占用，并通过「迁移当前工作区」将已发布索引迁到另一个盘。首次默认安装路径是 `%LOCALAPPDATA%\Hetero Knowledge Base`，桌面设置和工作区独立保存在 `%LOCALAPPDATA%\com.heterokb.desktop` 下。[容量与迁移](workspace-scale.md)

## 可选：把一份资料库放到私有对象存储

1. 打开「知识库管理 → 对象存储」。阿里云 OSS 填地域和桶名称即可自动生成端点，其他 S3 服务填 HTTPS 端点。为不同资料库指定不同的对象前缀。
2. 输入 AccessKey ID 和 Secret，点击「保存连接」和「测试连接」。保存不上传文件，密钥只保存在当前 Windows 用户的凭据管理器。
3. 确认可以分享此工作区内的全部原件、路径和索引历史后，点「发布当前工作区」。若有私密来源，请另建独立工作区。用「刷新云端用量」查看桶内此前缀的占用。
4. 在「检索云端」输入关键词，打开结果回读原文。也可粘贴可信的历史摘要，点击「使用此版本」。这不会覆盖本地资料。

服务商可能收取请求、存储和流量费用。仅需要本机检索时可跳过整节。[服务部署与权限范围](object-storage.md)

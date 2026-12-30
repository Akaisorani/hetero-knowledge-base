# 模型认证插件 v1

HKB 1.7.1 Windows 桌面版支持把账号登录、凭据管理、模型发现和供应商协议封装在独立插件中。HKB 只渲染表单、管理插件开关和转交模型请求。供应商的端点、客户端身份、登录和续期逻辑随插件交付。

## 安装与切换

1. 打开已有知识库，在「插件市场」选择「从 ZIP 安装」，选择发行方提供的单个插件包。导入时会检查平台、版本、清单和文件路径，不运行插件。
2. 对照发行方通过可信渠道提供的 SHA-256。1.8.8 起，安装后默认启用，可在「插件市场 → 已安装」中停用。本地 ZIP 的摘要用于标识版本和检测修改，无法证明发布者身份。
3. 打开「LLM 配置」，在「认证方式」选择插件。按提示登录，选择模型并「测试并启用」。启用前原连接仍然生效。启用后当前知识库的桌面问答、视觉问答、索引代理和相关维护任务可向插件传递问题、图片及知识库节选。外部或手填模型需要单独确认。
4. 切回原有连接会结束插件进程，原有 API Key 不变。切换知识库或更换插件后请重新选择连接。要删除插件保存的凭据，请先在插件界面退出，再在市场停用或卸载。卸载会移除该插件在本机的全部版本和开关设置。独立 CLI、MCP 和其他进程不继承桌面会话。

插件按当前用户的操作系统权限运行，**没有沙箱**。同一插件的开关适用于所有知识库，更新和回滚保留开关状态。只安装来源可靠的插件。不要把登录密码、远端令牌、特定企业配置或真实响应放入公开仓库、日志或命令参数。

## 升级和重启后恢复

从 HKB 1.8.2 起，在插件中选择保存账号并登录后，桌面会记住最近一次使用的知识库和插件。「测试并启用」成功后，还会记住模型、推理强度及该模型的确认状态。旧版没有保存这些选择。首次升级后，已有凭据的用户可点「使用已保存账号」，选定模型并测试启用一次。

再次启动时，HKB 核对当前知识库、插件摘要和启用状态，通过 `status` 确认已保存账号仍与上次一致，再调用 `restore`。插件须返回相同的非空 `saved` 和 `account` 才支持此流程。若上次已启用模型，HKB 通过 `activate` 重新测试同一模型。恢复在后台进行，可能触发登录、目录探测和模型测试请求。遇到网络故障、模型下架或新增外部模型确认要求时，请在「LLM 配置」查看提示并重新确认。强制企业连接优先。

桌面偏好只记录选择信息和账号摘要。凭据由插件保管，桌面不保存密码、服务令牌或会话密钥。未保存凭据时，登录仅在当前会话有效。切回 API Key 或退出插件账号会取消自动恢复。

## 包格式

以下示例文件名为 plugin.json。把它和对应的 Windows x64 可执行文件直接放在 ZIP 根目录。包大小至多 32 MiB，解压后至多 64 MiB，最多 64 个平铺文件。ID 用小写 ASCII 字母、数字、点、下划线或短横线。每次更换包内容都要提高 release。来源插件仍使用 source_protocol，两种协议互斥。

```json
{
  "version": 1, "id": "example.login", "name": "Example Account",
  "release": "1.0.0", "platform": "windows-x86_64", "requires_host": ">=1.7.1, <2.0.0",
  "entry": "example-login.exe", "model_auth_protocol": 1, "permission": "trusted_current_user"
}
```

也可以在受信目录按[插件市场协议](plugin-platform-quickstart.md)发布。命令行安装使用 `kb plugin install-local HOME ZIP`。桌面 HOME 为当前用户的 `%LOCALAPPDATA%/com.heterokb.desktop/plugins`。启用、停用、回滚和卸载见 `kb plugin --help`。

## 进程接口

桌面在用户选择已启用的插件时启动入口，工作目录为包目录。按 UTF-8 JSON 行从 stdin 读、向 stdout 写，每次请求只发一个最终响应并刷新。收到 EOF 时关闭监听、清理会话并退出。宿主限制单个请求 64 KiB、总响应 2 MiB、操作时间 180 秒。stdout 仅用于协议。下面每行分别表示一次请求或响应。

```json
{"version":1,"op":"status"}
{"version":1,"account":null,"saved":null,"fields":[{"key":"account","type":"text","label":"账号"},{"key":"password","type":"password","label":"密码"}],"hint":"按组织要求登录","active":null,"connection":null,"models":[]}
{"version":1,"op":"login","values":{"account":"example","password":"<synthetic>"}}
{"version":1,"account":"example","summary":"Example team","remaining":3600,"models":[{"id":"model-1","name":"Text","verified":true,"external":false,"images":false,"contextWindow":8192,"maxTokens":1024}],"active":null,"connection":null}
{"version":1,"op":"activate","model":"model-1","effort":"","confirm":false}
{"version":1,"account":"example","models":[{"id":"model-1","name":"Text","verified":true}],"active":"model-1","connection":{"url":"http://127.0.0.1:49152/v1","secret":"<random-per-session-local-credential>","model":"model-1"}}
```

- status 返回当前状态。fields 支持 text、password、select 和 checkbox。key 匹配 `[a-z][a-z0-9_]{0,39}`。select 的 options 为值与显示名的二元数组列表。可用 value 指定默认值，密码不接受默认值。required 默认为 true，复选框传布尔值。禁止返回 HTML 或脚本。
- login 接收 values。restore 使用插件自身保存的凭据。refresh 刷新模型。logout 退出并清除已保存凭据。成功响应都返回完整状态。account 为当前账号，saved 为可恢复的账号显示名，summary 为可选说明，remaining 以秒计，denied 为未通过探测数量。可用 notice 和 errorHint 提示用户。失败仅返回 `{"version":1,"error":"可安全展示的提示"}`。
- preview 附带 model、prompt、effort 和 confirm，可在最终状态前发送多行 `{"version":1,"delta":"正文增量"}`。只显示正文。插件应校验模型访问权限，手填或外部模型需检查 confirm。effort 为空或标准推理强度值。last 可返回 model、status、elapsed_ms、input、output。
- activate 应先用目标模型完成结构化 JSON 连接测试。只有通过后才返回 active 与 connection，后续成功响应需保持相同连接，直至退出或再次激活。仅接受 IPv4 回环随机端口和 /v1 路径，secret 为每次激活独立生成的 32 至 1024 个可打印无空格 ASCII 字符。插件只绑定 127.0.0.1，验证 Host、Bearer 临时凭据和模型 ID，拒绝浏览器跨域请求。远端凭据仅由插件使用。
- 宿主重新校验插件开关、当前版本和包文件后，将连接交给本知识库的单次工作进程，绕开常驻模型任务缓存。工作进程向 /v1/chat/completions 发送 OpenAI 兼容的非流式请求。插件负责协议转换和流式聚合，返回 choices[0].message.content 中的完整 JSON 字符串与 finish_reason=stop。存在强制企业连接时不允许使用插件。宿主不向 WebView 返回 connection。

## 结构化回答与错误提示

综合问答等结构化任务使用 `response_format.type=json_object`。插件可以按当前模型目录的最大输出与剩余上下文设置上游输出预算。请勿将上下文窗口直接用作输出上限。聚合推理流时只回传最终正文，若上游给出了推理用量，可在调用状态中另行报告。截断和不完整的 JSON 不可作为完整回答使用。

HKB 1.8.2 将桌面插件回环请求的响应上限从 128 KiB 提高到 2 MiB。其他模型连接维持原上限。插件在非成功 HTTP 响应中可附加 `X-HKB-Model-Error`，值使用固定代码 `output_limit`、`context_limit`、`policy`、`empty_output`、`incomplete_stream`、`invalid_json`、`rate_limit` 或 `upstream`。宿主只显示预设提示，不展示原始响应。旧宿主仍可在「查看调用状态」查看插件提供的 `errorHint`。

## 验证

运行 `python -B scripts/verify-plugin-platform.py --kb target/release/kb.exe --example target/debug/kb-demo-virtual-source.exe`，验证安装、跨库开关、协议混用、篡改、回滚和卸载，并回归旧来源及企业认证。测试清单内的假入口仅用于文件和权限校验。

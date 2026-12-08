# V0.3 Windows 桌面工作台

## 打开应用

在仓库根目录运行：

```powershell
./scripts/build-desktop.ps1 -Launch
```

在「统一 SQL」页面可以直接查看预载的银行示例计划。点击引擎名称可定位到对应节点，点击节点显示算子详情，点击节点左侧箭头可折叠或展开输入。EXPLAIN 页签提供逻辑和物理文本，可复制。结果页提供分页、耗时及银行样例的实际候选批数和图请求数。Ctrl+Enter 运行查询。

从「载入示例」选择银行或知识库查询后，可直接点「运行」，也可提前点「准备示例数据」。首次运行会按需创建合成社交图和内置文档的 E5 索引。知识库与银行混合示例共用该索引。安装版将内置文档与索引放在 `%LOCALAPPDATA%\com.heterokb.desktop\examples` 下，开发版放在 `.local/desktop-examples` 下。

查询编辑区会标出本次使用的工作区。点「使用我的工作区」即可对自己的索引运行 SQL。新安装显示的 `%LOCALAPPDATA%\com.heterokb.desktop\knowledge` 是默认保存路径，首次成功扫描才会创建可查询索引。也可在「索引管理」选择一个已有索引的工作区。

## 计划结构

界面读取 DataFusion `ExecutionPlan` 的子节点、原生算子说明、输出分区和 Arrow 字段。节点路径标识同一棵树里的位置。引擎标识根据项目的算子归属生成，通用关系算子归属 DataFusion。银行图扩展融合在 `BatchApplyExec` 中，展开说明可看到 LadybugDB、步数和去重方式。

```powershell
.\target\debug\kb.exe sql --mode plan --fraud-dir .local/fraud-v02 --file fixtures/fraud/fraud.sql
```

`--mode plan` 只创建逻辑和物理计划，返回 JSON 树和对应的文本。计划生成与执行为独立命令。执行结果页显示整条查询的耗时和可用统计。

## 知识库使用

- 在「索引管理」选择工作区、来源目录和文件类型。保存后可手动扫描，也可在桌面应用运行期间每 60 秒检查。增量扫描与索引发布沿用现有派生代际和文件校验。
- 「本地模型」可指定固定 E5 模型目录并重建索引，测试向量作为独立选项。「索引状态」显示模型、维度、文件数、任务统计与已发布代际，并可触发修复。
- 「证据检索」可选择图扩展跳数，核对文件、页码／行号、版本和证据关系。可定位原件到资源管理器，也可复制带引用的所选证据作为 RAG 上下文。
- 来源目录、模型路径和自动扫描配置保存在本机桌面应用的设置中。

## 打包

```powershell
./scripts/build-desktop.ps1 -Bundle
```

生成的 NSIS 安装程序位于 `target/desktop/debug/bundle/nsis`，包含本地查询程序与原生 DLL、应用本地 Visual C++ 运行库、已核对 SHA-256 的 E5 模型和离线 WebView2 安装介质。构建脚本从已锁定的 Node 包里获取 Tauri CLI，首次打包需要下载 NSIS 工具与微软离线安装介质。当前安装包使用每用户安装。参考 [Tauri Windows 安装说明](https://v2.tauri.app/distribute/windows-installer/)和 [Visual C++ 运行库分发说明](https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files)。

## 验证记录

### V0.3.3 LLM 配置

在「LLM 配置」填写协议、Base URL、模型和 API Key，或从原密钥文件导入。点「保存配置」后，查询与索引 Agent 立即使用同一份 Windows 凭据。点「测试连接」可测试表单中的配置，测试请求只含简短示例。已保存的密钥不会显示在输入框里，留空可保留同一服务的密钥。

本机使用 DeepSeek 验证了 `deepseek-flash` 在 Chat Completions、Responses 和 Anthropic Messages 三种协议下的真实连接。自动测试覆盖直接输入、配置重读和更换服务地址时的密钥隔离。桌面验证了缺少密钥时的设置引导、重载后的连接测试、导入旧密钥文件以及自然语言查询返回证据。CLI 默认测试 23 项通过。[Agent 配置接口](embedded-agents.md#5-首版接口)

### V0.3 和 V0.3.1 桌面工作台

2026-12-01 用户确认桌面版能生成示例数据并运行查询。下一阶段见 [统一多模 SQL 设计](multimodal-sql.md)。

2026-11-30 在实际 Tauri WebView 窗口验证银行计划树的点击、折叠和引擎定位，核对逻辑和物理计划文本，执行合成数据 SQL 并检查 2,568 行的分页。取消执行后再次执行小查询成功。临时来源目录中同时新增、修改和删除文档，自动扫描发布了新代际。证据页面验证了文件引用和所选证据生成的 RAG 上下文。

银行混合查询的结构化计划包含 22 个节点，标出 DataFusion、LanceDB、SQLite 和 LadybugDB 四个执行引擎。CLI 默认套件 19 项测试以及查询引擎和桌面端 Clippy 均通过。

对 0.3.0 x64 安装包做了本机临时安装。应用进程的 PATH 仅含系统路径，并设置不可用的 HTTP 和 HTTPS 代理。安装后的程序从安装目录加载本地查询组件和内置模型，完成 384 维索引导入、中文向量 SQL 和计划节点检查。临时安装已卸载。0.3.0 安装包大小为 629.58 MiB，SHA-256 为 `CF9929D15FC8C3D0B6710329E4A6A61A2F9039A48EC25F401C9FDB3C33E9B402`。

2026-12-01 对 0.3.1 x64 安装包做了本机临时安装。全新的测试目录中，首次查看 EXPLAIN 未写入示例数据，运行知识库示例后以随包 E5 模型创建索引并返回证据，运行银行混合示例后复用索引并返回三条案例。切换到未索引的个人工作区后，界面显示操作指引，且没有创建该目录。安装包 SHA-256 为 `D11CDA10F5C4CDFCCC012EBE87C1C2C34C31553DD3DDE39453D85019F636D78C`。这是未签名的本机验收版，干净 Windows 主机仍待复验。

# HeteroKB for CodeAgent（CAC）

ZIP 内含连接程序，无需单独安装或注册 kb-link。按安装方式选择一个包。

打包时会在 ZIP 根目录生成 AgentCenter 的 `agcpm.json`，类型为 `extension`，名称和版本与 CAC 扩展清单一致。`files` 包含隐藏配置、命令、技能、Hook、启动脚本和 Windows、Linux 连接程序目录。无需通过 AgentCenter 安装额外插件或 CLI。宿主仍需提供下文列出的运行环境。

| 用途 | 文件名 | 扩展 ID | 设置命令 |
| --- | --- | --- | --- |
| 新安装、对外发布 | `codeagent-heterokb.zip` | `codeagent-heterokb` | `/codeagent-heterokb:hkb-settings` |
| 原有 heterokb 插件原地升级 | `heterokb.zip` | `heterokb` | `/heterokb:hkb-settings` |

两个包共用同一个 MCP 服务和 CodeAgent 设置，只启用一个。已有本地 marketplace 的用户请替换该插件的源目录，更新清单中固定的版本号（如有），再通过 CodeAgent 升级并新开会话。仅替换源目录时，CLI 可能仍加载旧缓存。请核对已安装版本为 1.3.1。

## 第一次使用

1. 输入上表的设置命令，CodeAgent 会先在对话中列出已授权的知识库和当前选项。按本次编号回复，例如「只查 2、3、4，切换到关键词检索」。也可直接说「打开记忆检索，暂停项目自动沉淀」。修改后会回读核对。工具列表变化后请新开会话。
2. 首次加入服务器、增加授权或更换自动沉淀目录时，请说明「加入服务器」或「打开本机设置」。加入码和身份密钥只在本机输入。无图形界面时在自己的终端执行返回的命令。配置会询问自建网关，连接失败可只改网关重试，填错序号或路径时仅重填该项。
3. 输入 `/codeagent-heterokb:hkb 登录超时的重试间隔是多少？请附原文出处`，旧 ID 使用 `/heterokb:hkb`。也可以直接要求 CodeAgent 查知识库。

## 两个同名的共享库

本机库直接访问本机索引。服务器共享库通过登录账号访问服务器发布的库。联邦子库由其他设备提供，名称通常为「提供者 · 原库名」。登录账号不代表共享库的所有者。子库显示「仅部分数据可用」时，请勿把检索结果视为完整数据。

若本机共享登记中的服务器身份、工作区 ID 及路径都匹配，会标注「同一库的另一入口」。两条路径可能有不同权限，不会自动合并或更改选择。通常只需保留一个入口。无法验证时不凭名称判重。

## 开启项目自动沉淀

自动沉淀默认关闭。查库和手动保存都不需要设置目录。要启用时，请在设置对话中要求打开本机设置，并选择允许写入的个人库。终端若只有一个目标会直接询问是否启用。首次授权可回车使用终端当前项目目录，以后回车沿用旧目录，也可输入相对路径或输入 0 跳过。

只有工作目录在授权项目或其子目录内的会话才会触发自动沉淀。此设置不导入项目目录，也不限定检索范围。选择远端时，下表中的记忆会传到该个人库。聊天里可以暂停或恢复已有授权，彻底撤销请在本机设置中关闭。请核对公司数据要求。

| 记忆 | 写入条件 |
| --- | --- |
| 偏好 | 在项目内单独说一句「我希望以后先写回归测试。」等明确长期偏好。跳过临时要求、引述、常见凭据和重复表述。 |
| 测试 | 识别到支持的测试命令、成功状态和通过计数，例如 pytest 的 `7 passed`。仅记录测试工具和计数。 |
| 变更 | 同轮有 Edit、Write 或 MultiEdit 回执，修改后启动测试且通过，停止时文件指纹仍一致。保存项目相对路径、SHA-256 和测试摘要，最多八个文件。 |

在用户输入中说明「不要记录」可跳过该轮。关闭项目自动沉淀会停止后续采集，已有记忆保留。扩展不向共享库自动写入，不保存完整会话、源码或原始工具输出。识别规则无法保证过滤所有敏感内容，敏感项目请保持关闭。

**验证**　新开会话，在授权项目内输入「我更喜欢用紫色标记回归测试。」稍后在另一会话要求「只查个人记忆，回读紫色标记的原话」。重新打开设置可查看最近事件、保存数和待写入数。离线时在本机暂存筛选后的记录，后续事件触发重试。超过七天的待写入项在处理新事件时清理。

1.3.1 的 Hook 在启动连接程序前跳过无关的 Shell 命令和子 Agent 事件。失败事件仍会使本轮验证失效。Linux Hook 最多复用 5 分钟的解释器探测结果，缓存仅保存路径和文件元数据的摘要，解释器变化后重新探测。MCP 和设置页每次启动都重新检查依赖。

**排查**　输入 `/hooks`，在 Plugin 来源中核对 heterokb 的 UserPromptSubmit、PreToolUse、PostToolUse、PostToolUseFailure 和 Stop。若一直显示等待事件，请确认授权目录、当前工作目录、Node.js、插件根目录和宿主的 Hook 支持。Hook 不调用额外模型、不读取会话日志，缺少必要回执时跳过相应记忆。

## 运行条件

以运行 MCP 的机器为准。CodeAgent CLI 1.2616.02 需要允许启动本地 stdio 服务，在 PATH 中能找到 Node.js（建议 18 或更新版本），并将 `${CODEAGENT3_PLUGIN_ROOT}` 展开为扩展安装目录。无需 npm install。

| 环境 | 包内连接程序 | 其他条件 |
| --- | --- | --- |
| Windows x64 | `windows/kb-link.exe` 和 `kb-transport.exe` | 已包含 Python 运行环境，支持直连和中继 |
| Linux x86_64、aarch64 | `linux/kb-link`，跨架构 Python zipapp | Python 3.8+ 可在 `-I` 模式下导入 sqlite3、ssl 和 cryptography，使用加密中继 |

远程开发时，本机库指 MCP 运行机器上已建索引且开放访问的库。包内不含索引引擎和模型。无图形界面时，按 `/hkb-settings` 返回的命令在该机器自己的终端配置。也可从解压后的扩展根目录手动运行以下命令。

Windows PowerShell

```powershell
.\windows\kb-link.exe configure --agent codeagent
```

## Linux 启动与自检

在已安装插件根目录（有 `server.cjs` 的目录）运行。MCP 和 Hook 由 Node.js 直接调用解释器，无需给 zipapp 设置执行权限或修改第一行。启动时依次检查已激活的虚拟环境、Conda 环境、PATH、用户主目录中的 anaconda3、miniconda3、miniforge3 以及系统路径的 python3。自动跳过版本过旧或缺少依赖的解释器。

```sh
node server.cjs --check
node server.cjs --configure
```

`--check` 显示实际启动程序，发起 MCP 握手并确认 open_settings、list_libraries、search_knowledge 可发现。出现 `MCP OK` 后可用 `--configure` 在终端中加入服务器、选择库。若需固定解释器，在启动 CodeAgent 的同一个终端指定绝对路径，例如：

```sh
export HETEROKB_PYTHON="$HOME/anaconda3/bin/python3.13"
node server.cjs --check
```

显式指定的解释器优先于自动发现，配置无效时会报告原因。请让 CodeAgent 主进程继承此变量并重启。如果通过 IDE 或服务启动，请在该进程的环境里设置。普通终端执行 `kb-link --help` 无法验证 MCP。若能列出工具但没有可用库，请核对所选库、主机访问开关和网络。卸载扩展不会删除本机知识库和连接设置。

# HeteroKB for CodeAgent（CAC）

把 `heterokb.zip` 原样上传到 CAC，启用扩展后新开会话。ZIP 已包含连接程序，无需单独安装或注册 kb-link。请保留文件名，扩展 ID 为 `heterokb`。

## 第一次使用

1. 输入 `/hkb-settings`。已有 HeteroKB 桌面版索引时，核对当前本机库和远端库。没有桌面版也可以加入远端服务器。请在设置页中输入服务器 ID 和加入码，妥善保存身份密钥，勿粘贴到聊天。公司使用自建网关时请填写内网网关地址。
2. 选择允许 CodeAgent 检索的库，按需调整记忆读写和检索方式，保存。宿主之间分别保存选择。工具列表变化后请新开会话。
3. 输入 `/hkb 登录超时的重试间隔是多少？请附原文出处`，或直接要求 CodeAgent 查知识库。可要求“只查工程文档库”或“只查个人记忆”。

## 开启项目自动沉淀

自动沉淀默认关闭。用 `/hkb-settings` 勾选「允许 Agent 保存个人记忆」和「在指定项目中自动保存个人记忆」，填写运行 MCP 的机器上已存在的项目绝对路径，选择已勾选的当前本机库或远端个人库，保存。终端模式也会询问是否启用。一次授权一个项目及其子目录。选择远端时，下表中的记忆会传到该个人库。项目目录限制采集范围，查询仍按个人库授权。请核对公司数据要求。

| 记忆 | 写入条件 |
| --- | --- |
| 偏好 | 在项目内单独说一句「我希望以后先写回归测试。」等明确长期偏好。跳过临时要求、引述、常见凭据和重复表述。 |
| 测试 | 识别到支持的测试命令、成功状态和通过计数，例如 pytest 的 `7 passed`。仅记录测试工具和计数。 |
| 变更 | 同轮有 Edit、Write 或 MultiEdit 回执，修改后启动测试且通过，停止时文件指纹仍一致。保存项目相对路径、SHA-256 和测试摘要，最多八个文件。 |

在用户输入中说明「不要记录」可跳过该轮。关闭项目自动沉淀会停止后续采集，已有记忆保留。扩展不向共享库自动写入，不保存完整会话、源码或原始工具输出。识别规则无法保证过滤所有敏感内容，敏感项目请保持关闭。

**验证**　新开会话，在授权项目内输入「我更喜欢用紫色标记回归测试。」稍后在另一会话要求「只查个人记忆，回读紫色标记的原话」。重新打开设置可查看最近事件、保存数和待写入数。离线时在本机暂存筛选后的记录，后续事件触发重试。超过七天的待写入项在处理新事件时清理。

**排查**　输入 `/hooks`，在 Plugin 来源中核对 heterokb 的 UserPromptSubmit、PreToolUse、PostToolUse、PostToolUseFailure 和 Stop。若一直显示等待事件，请确认授权目录、当前工作目录、Node.js、插件根目录和宿主的 Hook 支持。Hook 不调用额外模型、不读取会话日志，缺少必要回执时跳过相应记忆。

## 运行条件

以运行 MCP 的机器为准。CodeAgent CLI 1.2616.02 需要允许启动本地 stdio 服务，在 PATH 中能找到 Node.js（建议 18 或更新版本），并将 `${CODEAGENT3_PLUGIN_ROOT}` 展开为扩展安装目录。无需 npm install。

| 环境 | 包内连接程序 | 其他条件 |
| --- | --- | --- |
| Windows x64 | `windows/kb-link.exe` 和 `kb-transport.exe` | 已包含 Python 运行环境，支持直连和中继 |
| Linux x86_64、aarch64 | `linux/kb-link`，跨架构 Python zipapp | 系统 `/usr/bin/python3`（3.8+）可在 `-I` 模式下导入 `cryptography`，使用加密中继 |

远程开发时，本机库指 MCP 运行机器上已建索引且开放访问的库。包内不含索引引擎和模型。无图形界面时，按 `/hkb-settings` 返回的命令在该机器自己的终端配置。也可从解压后的扩展根目录手动运行以下命令。

Windows PowerShell

```powershell
.\windows\kb-link.exe configure --agent codeagent
```

Linux 终端

```sh
/usr/bin/python3 -I linux/kb-link configure --agent codeagent --terminal
```

如果没有发现工具，先在同一环境检查 `node --version`，Linux 还可运行 `/usr/bin/python3 -I -c "import cryptography"`。若能列出工具但没有可用库，请核对所选库、主机访问开关和网络。卸载扩展不会删除本机知识库和连接设置。

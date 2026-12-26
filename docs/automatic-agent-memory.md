# DSH 与 Codex 自动沉淀项目记忆

使用 CodeAgent CAC 时请看 [HeteroKB 扩展的项目自动沉淀说明](../integrations/codeagent/README.md)。CAC 1.1.0 在 `/hkb-settings` 单独授权项目和个人写入目标，支持仅连接远端个人库的机器。下文中的桌面授权、偏好修订和桥接程序配置适用于 DSH 与 Codex。

项目授权一次后，插件根据宿主事件自动检查并写入记忆。用户表达偏好时，无需在消息里另行要求保存。首版规则判定使用本机连接和宿主事件，无需配置额外的模型 API。

| 内容 | 保存条件 | 记忆里的来源 |
| --- | --- | --- |
| 用户偏好和长期习惯 | 项目会话中的明确第一人称陈述，例如「我更喜欢历史播客」或「我希望以后先写回归测试」。可从含有多句话的输入中提取 | 用户原话、宿主会话和事件标识、保存时间 |
| 测试结果 | 受支持的测试命令成功结束，宿主返回了可识别的通过摘要 | 测试工具、通过摘要、宿主会话和事件标识 |
| 已有验证回执的开发任务 | 同一轮内记录到文件新增或修改、最后一次编辑后启动的测试、通过结果和结束检查点。编辑回执、测试开始和结束检查点的文件指纹能够对上 | 用户请求的简短原话（可识别时）、项目内文件路径和 SHA-256、测试命令及通过摘要、各宿主事件标识 |

自动保存的记忆归当前连接的主体所有，范围限于该项目。同一主体跨宿主重复表达相同偏好时，保留第一条记录。主动跳过临时要求、引述、代码块、明显凭据和明确要求不保存的输入。更广泛的任务总结以及隐含偏好仍待验证。可验证流程继续沿用现有的流程学习入口。

用户明确说「我以前喜欢历史播客，现在更喜欢科技播客」或 `I used to prefer XML output, but now I prefer JSON output.` 时，按同一主体、同一项目内可确定的旧偏好发布新修订。如果新偏好已经有独立记录，则合并到该记录并停用旧条目。日常召回返回当前表述，`memory_history` 对原作者保留旧修订的原话摘录。延迟到达的旧偏好和同一更正的重放都沿用版本状态。存在多条无法判断的旧记录时，保持原有内容。

DSH 读取直接用户输入、关联工具开始和结束事件，并在一轮结束时补查待处理项。Codex 使用 `UserPromptSubmit`、`PreToolUse`、`PostToolUse`、`Stop` 和 `SessionStart` hooks。输入与工具结果到达后可立即处理，长任务无需等到结束。候选先写入本地待处理表。工作区暂忙时，下一次宿主事件和活跃连接的五分钟检查都会重试，提交使用已有的幂等回执。 [Codex hooks](https://learn.chatgpt.com/docs/hooks) · [DSH 会话事件](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/session.md#sessionevent--emit)

### 任务成果记录

单条测试结果仍可在长任务进行时保存。整条任务成果记录在轮次结束检查点生成，沿用项目的私有记忆权限，可用 `recall_memories` 查找，再用 `get_evidence` 回读。记录按轮次关联编辑、测试开始和结束回执，保留经过核对的文件指纹和通过摘要。文件又被修改、测试较早启动、最后一次验证失败或用户要求不记录时，跳过任务成果记录。测试通过证明的是所记录命令运行的结果。编辑回执、测试回执和用户请求各有自己的来源标识。

当前覆盖 Codex `apply_patch`，以及 DSH 的 `write`、`edit` 和收到的标准 patch 回执。Cron、任意 shell 写文件、文件删除与跨仓交付留待后续适配。短期关联仅保存格式化回执与符合范围的简短请求，最多保留七天。Codex 需升级钩子以启用测试开始捕获。桌面「安装 Codex 钩子」可升级软件生成的完整旧配置，定制配置可复制片段合并并通过 `/hooks` 重新检查信任。

## 启用

在 Windows 开发版打开「Agent 接入 → 宿主自动沉淀」，选择项目文件夹并点击「启用」。范围包含该项目及其子目录。使用个人的宿主配置，共享机器人配置保持关闭。

**DSH。** 安装新版 [dsh-heterokb 插件](../integrations/dsh/README.md)并重启宿主。

**Codex。** 点击「安装 Codex 钩子」，然后在 Codex 中通过 `/hooks` 检查并信任。项目已有 `.codex/hooks.json` 时，可以通过「复制 Codex 配置」取出待合并的配置。

### 独立连接或命令行配置

给已有的本机连接 profile 增加 `auto_capture_root`，值为授权项目的绝对路径（替换下例的占位符），并核对 `allow_write` 与 `allow_memory` 均为 `true`。保留该连接原有的工作区、项目和主体字段。

```json
{
  "auto_capture_root": "<PROJECT_ABSOLUTE_PATH>",
  "allow_write": true,
  "allow_memory": true
}
```

**DSH。** 通过 `HETEROKB_BRIDGE` 和 `HETEROKB_PROFILE` 显式指定桥接程序与本机连接。

**Codex。** 从仓库根目录运行生成器，把生成的配置放入目标项目的 `.codex/hooks.json`。如果已有配置，将相应处理器合并进去。在 Codex 中通过 `/hooks` 检查并信任后，hooks 才会运行。

```powershell
python integrations/codex/configure_capture.py --bridge target/debug/kb-agent-bridge.exe --profile .local/heterokb-profile.json --output .local/heterokb-hooks.json
```

验证时在授权项目输入「我更喜欢历史播客」，再开一个会话调用 `recall_memories` 查询「历史播客」，回读应包含原话和原会话标识。移除 `auto_capture_root` 可暂停自动写入。已生成的记忆可通过现有工具撤回。

## 开发版验收

Windows 上的 Codex CLI 与 DeepSeek Harness 0.2.1-rc.3 均使用隔离会话及合成模型应答完成偏好写入，测试模型未调用保存工具。回归覆盖偏好更正、早期数据兼容、延迟旧事件、原话回读、主体隔离，以及 Windows 界面的启用、暂停恢复和保护已有钩子配置。[宿主事件回归](../crates/agent-bridge/tests/agent_capture.py) · [桌面回归](../apps/desktop/tests/first-library.cjs) · [Codex CLI](../crates/agent-bridge/tests/codex_model.py) · [DSH](../crates/agent-bridge/tests/model_hosts.py)

四个独立合成项目使用真实 pytest 输出和合成的宿主回执。两组在新 stdio 会话中仅取首条记忆并回读一次。以请求、文件名、文件 SHA-256、测试文件和通过摘要都可核对为通过条件，旧版单条测试记忆是 **0/4**，串联后的任务记录是 **4/4**。七个反例覆盖先测试后修改、缺少测试开始回执、文件后来改动、后续失败、用户要求不记录、没有修改和轮次取消。另核对写锁解除后可补写已排队的任务记录。真实 DSH 的 Windows PowerShell 链路也复验了测试失败时不生成成果记录。 [留出样本](../fixtures/task-capture/heldout.json) · [复跑脚本](../crates/agent-bridge/tests/task_capture.py)

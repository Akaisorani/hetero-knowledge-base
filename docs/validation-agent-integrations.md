# 外部 Agent、本机 MCP 与远程工作区实测

本页保留 V0.9.2 的主机配对与互操作记录，连接示例已更新为 V0.9.5 的宿主模型模式。各用例使用合成内容和测试设备身份。[V0.9.5 实测](validation-v0.9.5.md) · [接入设计](agent-integrations.md) · [远程工作区设计](remote-workspace.md)

## 把本机知识库接入宿主

1. 在桌面或用 `kb ingest` 建立工作区，并确认 `kb status --data-dir <目录>` 有已发布代际。
2. 在个人配置目录新建 UTF-8 JSON 文件，例如 `research.json`。以下例子把已导入的整个研究工作区交给一个受信任的宿主读取，允许它看到原文结果和自行运行 SQL。使用前把路径改为实际安装位置和工作区位置。

```json
{
  "version": 1,
  "workspace_id": "research",
  "scope_id": "personal",
  "principal_id": "owner",
  "data_dir": "<WORKSPACE_ABSOLUTE_PATH>",
  "kb_path": "<KB_EXE_ABSOLUTE_PATH>",
  "whole_workspace": true,
  "allow_excerpts": true,
  "allow_sql": true,
  "allow_model": false,
  "allow_memory": true,
  "allow_write": false
}
```

3. 选择宿主，注册名为 `heterokb` 的本机 stdio 服务。Codex 或 Claude Code 可在 PowerShell 中执行以下对应一行。改变可执行文件和配置路径后重新连接。宿主模型处理自然语言，`scope_id` 对应记忆项目。改成 `allow_model: true` 会额外公告使用知识库自身模型的工具。DeepSeek Harness 可安装[本项目 DSH bundle](../integrations/dsh/README.md)。

```powershell
$kbExe = (Get-Command kb -ErrorAction Stop).Source
$profilePath = (Resolve-Path './research.json').Path
codex mcp add heterokb -- $kbExe mcp --profile $profilePath
claude mcp add --transport stdio --scope local heterokb -- $kbExe mcp --profile $profilePath
```

DeepSeek Harness 0.2.1-rc.3 随包的 `dsh` 可加载 profile 补丁。例如保存以下 YAML 为 `./heterokb.patch.yml`，然后在已配置模型的宿主使用 `dsh --profile headless --patch ./heterokb.patch.yml "查找有关优化器的引用"`。若安装版本提供 MCP 设置界面，填写相同的 `command` 和逐项 `args`。[DeepSeek MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)

```yaml
- insert:
    - id: kb-research
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: heterokb
        transport: stdio
        command: '<KB_EXE_ABSOLUTE_PATH>'
        args: ['mcp', '--profile', '<PROFILE_ABSOLUTE_PATH>']
```

4. 在宿主中列出工具，先调用 `get_catalog({})`。用 `search_knowledge({"query":"优化器","limit":3})` 找到引用，再向 `get_evidence` 传入返回的 `object_id` 和 `file_version`。需要让内置 Agent 写 SQL 时，先在知识库设置里配置其 LLM，再调用 `query_knowledge`。用户或主 Agent 写的 SQL 可交给 `query_sql`，例如 `{"sql":"SELECT COUNT(*) AS n FROM knowledge.current_objects LIMIT 1","params":[]}`。高级查询才需要 `get_catalog({"dialect":true})` 的方言说明。

可选的 `heterokb-query` 技能只包含路由、引用和保存策略。把该技能目录复制到宿主认可的技能根下即可。停用本机服务可用 `codex mcp remove heterokb`、`claude mcp remove --scope local heterokb` 或移除 DeepSeek 对应补丁。删除或修改连接配置后，已有本机 MCP 会话的下一次访问会重新核对授权。[技能文件](../integrations/skills/heterokb-query/SKILL.md) · [Codex MCP](https://developers.openai.com/codex/mcp) · [Claude Code MCP](https://code.claude.com/docs/en/mcp)

### 全库和限定会话如何选

所有布尔权限默认关闭。SQL 和内置 Agent 都需要明确的原生读取范围及 `allow_excerpts: true`。范围可设为整个工作区，也可列出具体来源和会话。`allow_sql` 开放手写 SQL，`allow_model` 开放由内置 Agent 生成查询。宿主能把获准读取的结果放入自己的模型上下文。

对仅应查看某个群聊的连接，把 `scope_id` 固定为该群的受众，将 `principal_id` 固定为该主体。用 `kb sources --data-dir <工作区>` 取得已登记的 `source_id`，用 `kb im-preview --file <原始导出.json>` 取得对应会话的 `selection_id`，在该群的连接配置中填写以下字段。需将两个大写占位符替换为实际标识。普通工具参数无法切换这些范围。

```json
{
  "whole_workspace": false,
  "allow_excerpts": true,
  "allow_sql": true,
  "allow_model": false,
  "native_grants": [
    {"source_id": "SOURCE_ID", "conversation_ids": ["SELECTION_ID"]}
  ]
}
```

如需开放某个来源内的全部资料，应明确填写 `{"source_id":"SOURCE_ID","whole_source":true}`。单独填写来源 ID、空会话列表或同时指定整源与会话，会在加载配置时报错。删除所有原生授权时，应同时关闭 `allow_sql` 与 `allow_model`。此时仍可按 `scope_id` 检索知识记录，并按 `snapshot_sources` 检索另行开放的已接收快照。让不同私聊或群使用各自的 `scope_id`，以隔离写入的记录。更改已有会话的配置后，重新连接即可使用新范围。

每次限域原生查询会根据当前已发布代际构建临时只读库，复用可见对象已生成的向量。只保留两个端点和证据都在范围内的图边。混有多个会话的原始导出文件不能用作跨消息的中间节点。附件只有在可核实为已授权会话独享时才可见。此方式需要临时磁盘空间，当前验收使用小型合成工作区，尚无大型工作区的并发和延迟基线。

开启 `allow_write` 后，`record.put` 创建时传 `expected_revision: 0`，更新和 `record.retract` 传上次版本。原请求重试沿用同一幂等键。成功收据的 `job_id` 与 `revision` 可用于回读。记录及收据保存在工作区的 `agent-records.sqlite3`。[权限与幂等检查](../crates/agent-bridge/tests/scope.rs)

## 两台机器连接同一个工作区

如果远端只需要 Agent 工具，可以使用 [Streamable HTTP MCP](streamable-http-mcp.md)，直接使用 URL 和设备令牌。下文的轻客户端部署也可用于 CLI 调用和主动推送文件。

以下例子假设知识库和 SSH 服务在 Windows，Linux 运行轻客户端。两端对调时使用相同的步骤。在工作区根目录执行 `cargo build -p kb-agent-bridge --locked` 可构建独立轻客户端。Linux 需要 Rust 1.91+、C 编译器和基础链接工具。另提供仅包含桥及锁定依赖清单的源码包生成脚本，供没有三引擎工程的机器使用。[源码打包](../scripts/package-agent-bridge.py)

**主机。** 在上述本机 profile 中按用途开启 `allow_write`，加入 `"snapshot_sources": ["linux-logs"]`。若推送的代码还要进入 LanceDB、LadybugDB 和统一 SQL，加入 `"snapshot_index_root": "<SNAPSHOT_INDEX_ABSOLUTE_PATH>"`。先建立其父目录，使用专属的新目录或空目录，确保它在数据工作区及各登记原始来源之外。主机的 `kb_path` 需指向与工作区匹配、可在本机执行的 kb。图和向量使用该工作区已发布的 Embedding 配置。

```powershell
$stateDir = Join-Path $env:LOCALAPPDATA 'HeteroKB-Remote'
kb remote serve --state $stateDir --listen 127.0.0.1:8787
```

让服务保持运行，在第二个终端设置相同的状态目录与配置路径，再运行 `kb remote invite --state $stateDir --profile $profilePath`。输出给出主机 ID 和有效期五分钟的一次性邀请。通过受信任渠道将它们交给设备使用者。主机将邀请和设备令牌存为摘要。首次配对仅授予该 profile 的读取范围。

**客户端。** 先通过可信渠道核对 SSH 主机密钥并写入本机的 known_hosts。启动隧道，并在另一终端执行配对。例中远端 SSH 帐号和主机名需要替换。Windows 上独立客户端的文件名为 `kb-agent-bridge.exe`。已有完整安装时，以下应用命令也可用 `kb remote` 作为前缀。

```bash
ssh -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -N -L 127.0.0.1:8877:127.0.0.1:8787 user@kb-machine
```

```bash
mkdir -p ~/.config/heterokb
read -rs -p "One-time invitation: " kb_invite
printf '%s\n' "$kb_invite" | kb-agent-bridge pair --url http://127.0.0.1:8877 --host-id HOST_UUID --credential ~/.config/heterokb/research.device
unset kb_invite
kb-agent-bridge info --credential ~/.config/heterokb/research.device
printf '%s\n' '{"query":"优化器","limit":3}' | kb-agent-bridge call --credential ~/.config/heterokb/research.device --tool search_knowledge
```

配对输出含 `device_id`。Windows 的凭据文件由当前用户 DPAPI 加密；Linux 使用仅所有者可读写的凭据文件。已配对设备可在 Windows 桌面选择该凭据，也可将 MCP 服务的程序和参数改为 `kb-agent-bridge --remote <凭据文件绝对路径>`。完整安装的对应命令是 `kb mcp --remote <文件>`。这时宿主继续通过本机 stdio 交互。主机只接受回环 HTTP，跨机加密和主机认证由已核对密钥的 SSH 隧道提供。独立终止 TLS 的公网服务尚未交付。

**写入与撤权。** 主机所有者在已设置相同 `$stateDir` 的终端执行以下命令。设备仅保存笔记时只需第一行。来源推送还需该来源的专门授权。

```powershell
kb remote grant-write --state $stateDir --device DEVICE_UUID
kb remote grant-source --state $stateDir --device DEVICE_UUID --source-id linux-logs
```

例如 Linux 已授权目录为 `~/test-reports`，其中有 `result.log`。把 `[{"op":"put","path":"result.log"}]` 保存到单独的 `changes.json`，执行下列命令。客户端在授权目录里读取明确列出的文件，计算 SHA-256 并提交。下一批使用上次的来源版本。删除操作用 `{"op":"delete","path":"result.log"}`，仅更新知识库中的快照。

```bash
kb-agent-bridge push --credential ~/.config/heterokb/research.device --source-id linux-logs --root ~/test-reports --manifest changes.json --expected-revision 0 --key linux-run-1
```

批次支持 1–8 份 UTF-8 文本，合计至多 24 KiB。当前来源上限为 2,000 份有效文件、正文合计 8 MiB。收据 `revision` 表示一次来源变更；`verification=received_snapshot` 和接收时间描述本机持有的版本。启用原生发布时，知识库在受管缓存重建独立副本，再用原摄取流程发布，收据同时带 `index_status=indexed`、`native_source_id` 和可通过 SQL 读取的 `generation`。未启用时，`index_status=snapshot_only` 的内容可通过快照检索和证据工具读取。`pending_index` 表示快照已保存，原生索引仍待发布。此时再次提交原始批次，或在主机执行 `kb remote resume-index --state $stateDir --device DEVICE_UUID --job JOB_ID`。相同来源等待上一批完成再接收下一批。原生索引的文件定位指向主机生成的副本；源设备、原相对路径、摘要和来源版本通过快照引用查阅。

停止授权执行 `kb remote revoke --state $stateDir --device DEVICE_UUID`。现有会话下一次调用亦会被拒绝。结束 SSH 和主机服务即可关闭网络访问。

## 实际验收

| 路径 | 实测内容 |
|---|---|
| 手写 SQL、主 Agent SQL、内置 Agent | 同一合成查询从向量命中出发查入边，再匹配关系表。直接 CLI、MCP Catalog＋参数 SQL 和使用回环模型的内置 Agent 返回同一对象、版本与关系。修改原件后读取旧引用返回过期。配对的全库读连接也完成 SQL 和内置 Agent 查询，`MAX(path)` 返回主机侧转换后的来源定位。[脚本](../crates/agent-bridge/tests/workspace_queries.py) |
| 外部 MCP 的会话授权 | 在同一文件和已发布工作区保留 6 条群消息、2 条私聊。只授权群后，直接 SQL 和内置 Agent 均计得 6 条。原库的向量第一名来自私聊，限域 TOP 1 仍返回群内可读命中。参数化图能查到群内回复；原库经混合文件可达的 2 跳路径在限域图中消失。已知私聊对象 ID 的证据读取、写记录引用和共享附件均受到限制。修改 profile 后，已开启的 MCP 会话立即拒绝下一次调用，重新连接按新授权仅读取 2 条私聊。整源显式授权可读回 8 条。[端到端用例](../crates/agent-bridge/tests/conversation_scope.py) · [实测指标](measurements/v092-room-scope.json) |
| Codex CLI 0.166.0 | 真实 app-server 在临时配置中发现工具，重试发布取得同一作业。另用真实 `codex exec` 和回环 Responses 模型从自然语言启动一轮对话，保存报告、搜索、按引用回读原文。测试只在临时配置中预先批准写入这个合成库的工具，逐条核对模型收到的输出和最终 SQLite 正文。[宿主 API 用例](../crates/agent-bridge/tests/codex_host.py) · [自然语言用例](../crates/agent-bridge/tests/codex_model.py) |
| Claude Code 2.1.333 与 DeepSeek Harness 0.2.1-rc.3 | Claude Code 使用隔离的 MCP 配置，DeepSeek 使用随安装包的 headless profile 和独立补丁。两个真实宿主都与回环 Messages 模型交互，发现工具后保存报告、搜索并调用引用回读；独立查库核对发布的正文与版本。测试未使用任何个人模型密钥。[脚本](../crates/agent-bridge/tests/model_hosts.py) |
| 配对、范围、重试与故障恢复 | Windows 回环用例覆盖邀请单次使用、初始拒写、设备收据隔离、已连接会话的撤权、来源增改删与保留原件。令缓存与已登记原件重叠后，确认原件完整并取得待发布收据。修正路径并运行管理端恢复命令后取得原生代际，原请求重试仍返回同一收据，SQL 能查到推送的文本。[脚本](../crates/agent-bridge/tests/remote_host.py) |
| Windows 与 Ubuntu 24.04.5 | 两方向均核验 SSH 主机密钥。Ubuntu 推送日志到 Windows，Windows 推送 Python 源码到 Ubuntu。两端均核对原生发布代际、内容摘要、重复请求、参数 SQL 读回、路径保护及回环模型生成的查询，均拒绝读取目录之外的表。主机重启后，已配对设备仍能读取原作业，撤权后访问被拒。Windows Tauri WebView 也向 Ubuntu 原生主机发布记录、查询作业、推送文件并回读引用。此双机用例使用测试 Embedding。[双机脚本](../crates/agent-bridge/tests/two_systems.py) · [桌面用例](../apps/desktop/tests/first-library.cjs) |
| 两端使用真实 E5 的远程引文 | Windows 和 Ubuntu 分别从中文目录导入两页 PDF 和一条群消息。两个方向通过 SSH 配对后，以只读授权搜索两条合成原句，均获第一名。用返回的对象 ID 和版本回读，两端都命中《窑炉试验.pdf》第 2 页和《值班群.json》的 `synthetic-msg-208` 消息，原句一致。两端模型均为 384 维 multilingual-e5-small。该用例核验引用往返；检索质量另见检索基准。[原句、页码和版本回执](measurements/remote-e5-citations-v092.json) |

双机脚本的 `--report <文件>` 会记录两端制品 SHA-256、合成来源内容摘要、收据、代际和重启/撤权结果。本轮 Ubuntu 写入 Windows 后取得代际 2，Windows 写入 Ubuntu 后取得代际 3，两次远端自然语言查询都经回环模型执行。

同一脚本传入 `--windows-model <Windows E5目录>` 和 `--linux-model <Ubuntu E5目录>`，可复验真实 E5 的双向引文。四条回读的文件名、原句、定位和版本在报告的 `remote_citations` 中。

Windows 合成数据复验可以从以下命令开始。宿主与双机脚本另需传入各自的可执行文件和测试 SSH 配置。真实业务文档、线上模型质量、长时间并发负载没有计入以上结果。

```powershell
. ./scripts/enter-dev.ps1
cargo build -p kb-cli -p kb-agent-bridge --offline --locked
cargo test -p kb-agent-bridge --offline --locked
python -X utf8 crates/agent-bridge/tests/workspace_queries.py --kb target/debug/kb.exe
python -X utf8 crates/agent-bridge/tests/conversation_scope.py --kb target/debug/kb.exe --report .local/reports/v092-room-scope.json
python -X utf8 crates/agent-bridge/tests/remote_host.py --bridge target/debug/kb-agent-bridge.exe --kb target/debug/kb.exe
python -X utf8 crates/agent-bridge/tests/codex_host.py --bridge target/debug/kb-agent-bridge.exe
python -X utf8 crates/agent-bridge/tests/codex_model.py --bridge target/debug/kb-agent-bridge.exe
```

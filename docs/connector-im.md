# 托管 IM 实时摄取

接入 QQ 官方机器人或微信 ClawBot，请使用[专用适配包和安装说明](connector-qq-wechat.md)。以下内容适用于自行向 HKB 投递 IM v1 事件的独立发送端。

启用一个 `im.push` 实例后，HKB 在本机回环地址提供 [IM HTTP v1](im-push-api.md)。只有已登记的发送端能向指定账号和会话推送文本。收到成功应答即代表已持久化，消息可检索时间还取决于微批调度和索引发布进度。请使用平台授权的机器人、事件订阅或导出接口提供事件。

## 用合成消息试跑

以下 PowerShell 命令在仓库根目录运行，需要支持托管连接器的 `kb.exe`。先准备独立的测试工作区和私有状态目录。配置、发送队列和原始测试文件都放在索引输入目录之外。

```powershell
$demo = Join-Path $env:TEMP ("hkb-im-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $demo | Out-Null
$env:HETEROKB_IM_TOKEN = python -c "import secrets;print(secrets.token_hex(32))"
$kb = (Resolve-Path target/release/kb.exe).Path
$opts = @("--workspace", "$demo/kb", "--kb", $kb, "--home", "$demo/host", "--test-embedding")
@'
{
  "template": "im.push",
  "port": 8181,
  "queue_limit": 4096,
  "senders": [{
    "id": "release-bot",
    "token_env": "HETEROKB_IM_TOKEN",
    "source": {"platform": "qq", "tenant_id": "personal", "account_id": "qq-bot-1"},
    "conversations": [{"kind": "group", "id": "release-room"}]
  }]
}
'@ | Set-Content -LiteralPath "$demo/source.json" -Encoding ascii
python -B -m integrations.connectors @opts add release "$demo/source.json"
python -B -m integrations.connectors.im_outbox --state "$demo/sender" enqueue integrations/im/examples/qq-message.json
```

在同一终端继续，子进程继承令牌，无需打印或复制。等待收件及索引发布，再用 Ctrl+C 停止宿主。正式使用时把 `--test-embedding` 换成 `--model-dir` 和模型路径。每个发送端使用独立的随机令牌和发送队列。

```powershell
$job = Start-Job -ArgumentList $demo, (Get-Location).Path -ScriptBlock {
    param($dir, $repo)
    Set-Location -LiteralPath $repo
    python -B -m integrations.connectors.im_outbox --state "$dir/sender" send --watch
}
try {
    python -B -m integrations.connectors @opts serve
} finally {
    Stop-Job $job
    Receive-Job $job
    Remove-Job $job
}
python -B -m integrations.connectors @opts list
& $kb sql --data-dir "$demo/kb" --query "SELECT * FROM knowledge.messages"
```

接入实际机器人时，在处理授权回调的 Python 进程中调用 `integrations.connectors.im_outbox.enqueue(private_directory, event)`，成功返回后再向上游确认。发送进程通过 `send --watch` 检查队列并重试。手动补录可以逐条 `enqueue` 同一种事件。单次 `python -B -m integrations.connectors @opts run release` 仅尝试发布已接收的消息，HTTP 监听需要 `serve` 常驻。停止后未确认的发送记录留在磁盘中，重启两端即可续投。平台在回调服务离线时完全没有投递的消息，需要机器人用平台历史接口自行补齐。

## 队列与故障处理

| 现象 | 行为与操作 |
| --- | --- |
| 没有收到成功应答 | 用原消息 ID、修订号和原始内容重发。发送端网络失败后等待 1 至 60 秒再重试 |
| HTTP 401 或 403 | 检查双方令牌环境变量和会话授权。修正后重启对应服务。修改授权账号或会话范围需要新实例 |
| HTTP 400、409、413 或 415 | 发送队列隔离这条记录，后续事件仍可投递。核对格式、大小和修订冲突。输出 `blocked` 表示隔离记录数，`send --retry-blocked` 重新尝试。相同修订不能改写已接收正文，撤回不可恢复 |
| HTTP 503 | 待发布事件达到 `queue_limit` 或本地队列写入失败。发送端保留原事件重试。检查磁盘和索引失败原因。重复和过期事件即使满队列也可确认 |
| 发布中断 | `received` 和 `published` 分别代表持久接收及索引发布水位。索引失败不推进发布水位。重试可从私有收件箱恢复最新正文或撤回标记 |
| 版本冲突或乱序 | 按上游账号、会话、消息 ID 合并。低修订丢弃，相同修订异文拒绝，更高修订替换，已撤回消息保持墓碑 |

每个实例只用一个发布写入者。单次读取持久队列的一致快照，同一消息的多次编辑合并为最新修订。发布期间到达的新事件留给下一批。撤回后的正文在下一批成功发布后才从检索结果消失。故障期间若需要立即禁止旧内容访问，请同时停用已登记来源。

为保证单文件不超过 2 MiB，每段预留 15 个消息位置，编辑与撤回保持原始位置。引擎拒绝同一逻辑会话的多个重叠导出，后续分段使用 `segment:序号:原会话ID`，保留同一会话标题。跨段回复保留上游 ID，跨段图关系和整段会话展开仍受分段边界影响。工作区总对象数与文本容量仍受 HKB 上限约束。私有队列按最新消息状态保留，包括撤回墓碑，备份和移除时一并管理。禁止把状态目录、发送目录、凭据文件纳入共享资料。

## 回归

```powershell
$env:HKB_TEST_EXE = (Resolve-Path target/release/kb.exe).Path
python -B -m unittest -v integrations.connectors.test_stream
python -B -m unittest -v integrations.connectors.test_host_stream
python -B scripts/verify-work-im.py --connectors-only --exe $env:HKB_TEST_EXE
$env:HKB_STREAM_BATCHES = 20
python -B -m unittest -v integrations.connectors.test_stream.StreamTest.test_hkb
Remove-Item Env:HKB_STREAM_BATCHES
```

测试使用临时工作区、本机 HTTP 和合成事件。通过 SQL、搜索、证据回读验证编辑与撤回。可选负载测试每批 10 条，逐批验证发布后 SQL 可见性，分别报告发送到 HTTP 确认、准备到索引发布、HTTP 确认到 SQL 回读三个 P95。测试使用 `--embedding test`，不含额外的定时等待和真实模型耗时。

Windows 本机使用已有 Release 引擎，20 批、200 条合成消息的一次实测依次为 20.4、1484.2 和 1663.3 毫秒。生产延迟还受机器负载、发布队列和模型影响。新编译的 Debug 引擎另外通过了 `Host.serve` 自动发布、暂停后续投、进程重启、撤回和移除流程。

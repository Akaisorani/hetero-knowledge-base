# 查询时联邦 Wiki

在搜索时选中已授权的在线来源，HKB 同时查询本地索引和这些来源，按各自的命中顺序交替展示。相同来源内重复的对象 ID 只保留第一条。不同来源的结果和引用各自独立。在线检索不要求配置 LLM，也不要求后台调度服务运行。

## 添加与查询

示例在仓库根目录执行。使用已有的 HKB 工作区，按需修改路径。Wiki 地址是示例，替换为已获授权的实际地址。配置文件放在索引目录之外。

```powershell
$kb = (Resolve-Path target/debug/kb.exe).Path
$opts = @("--workspace", ".local/knowledge", "--kb", $kb)
$cfg = Join-Path $env:TEMP ("wiki-" + [guid]::NewGuid() + ".json")
@'
{
  "template": "wiki.mediawiki",
  "endpoint": "https://wiki.example.org/w/api.php",
  "scope": "0",
  "timeout_ms": 5000
}
'@ | Set-Content -LiteralPath $cfg -Encoding ascii
python -B -m integrations.connectors @opts preview $cfg
python -B -m integrations.connectors @opts add handbook $cfg
python -B -m integrations.connectors @opts search "发布流程" --source handbook --limit 10
```

`preview` 对在线来源只验证配置。添加后首次搜索才会发起请求。重复 `--source` 可并发查询多个来源，最多 16 个。使用 `--online-only` 跳过本地索引。检查返回的 `sources`，部分来源不可用时 `partial` 为真。用 `pause handbook` 暂停，`resume handbook` 恢复，`remove handbook` 移除。

## 三种在线接口

### MediaWiki

`wiki.mediawiki` 使用 [MediaWiki 搜索接口](https://www.mediawiki.org/wiki/API:Search) 取得命中和节选，通过[页面信息](https://www.mediawiki.org/wiki/API:Info)和[修订接口](https://www.mediawiki.org/wiki/API:Revisions)核对页面链接、命名空间与版本。填一个数字字符串作为 `scope`，默认主命名空间 `"0"`。搜索索引时间与实际修订不一致时，节选不绑定新修订。回读返回当前主槽的原文，可能包含 Wiki 标记。一次最多取 50 个页面。

### 约定的 REST 接口

```json
{
  "template": "wiki.rest",
  "endpoint": "https://wiki.example.org/api",
  "scope": "engineering",
  "token_env": "HKB_WIKI_ENGINEERING",
  "timeout_ms": 3000
}
```

服务实现以下两种请求。若设置了 `scope`，每条结果及回读对象均需带相同的 `scope`，由服务端同时执行身份与空间授权。

- `GET /api/search?q=<查询词>&limit=10&scope=engineering` 返回 JSON 数组，或在 `results` 或 `items` 字段中提供数组。每个对象使用稳定的 `id`、`title`、`url`、`excerpt` 及可选的 `revision`。ID 使用单个路径段，不支持斜杠、反斜杠和百分号。
- `GET /api/pages/<id>?scope=engineering` 返回单个对象，包含当前版本的 `id`、`title`、`url`、`text` 和可选的 `revision`。原文链接只保留同源的网页地址，回读始终通过绑定的 API。

### 只读 MCP

```json
{
  "template": "wiki.mcp",
  "endpoint": "https://wiki.example.org/mcp",
  "token_env": "HKB_WIKI_MCP",
  "search_tool": "search",
  "read_tool": "read",
  "timeout_ms": 10000
}
```

通过 [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) 建立本次请求的会话。支持 JSON 和 SSE 响应。只接受以下已选定的工具对，工具返回 `structuredContent` 或一个包含 JSON 的文本项。请在上游授权时也限制为只读。

| 搜索 / 回读 | 参数及返回 |
| --- | --- |
| `search` / `read`、`wiki_search` / `wiki_read`、`search_pages` / `get_page` | 搜索传 `query, limit`，回读传 `id`。已配置时两者都传 `scope`。响应与上述 REST 数据一致 |
| `search_knowledge` / `get_evidence` | [HKB 远程 MCP](streamable-http-mcp.md) 专用。按设备凭据约束访问范围，省略 `scope`。搜索走词法检索，回读传对象 ID 和文件版本，节选由服务端授权决定 |

## 引用与隐私

在线结果标有 `kind: online`、取证时间 `verified_at_utc` 和 `citation`。回读时传完整 `citation`，其中的 `binding` 绑定服务及范围配置。下例使用已有实例，查询后只输出回读状态。

```python
from integrations.connectors.host import Host
from integrations.connectors.publication import Engine
from pathlib import Path
import os

home = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "com.heterokb.desktop"
host = Host(Engine("target/debug/kb.exe", ".local/knowledge", home))
result = host.dispatch({"op": "search", "sources": ["handbook"], "query": "发布流程"})
for hit in result["evidence"]:
    if hit.get("kind") == "online":
        proof = host.dispatch({"op": "read", "citation": hit["citation"]})
        print(hit["title"], proof["status"])
```

| 回读状态 | 含义 |
| --- | --- |
| `current` | 回读的对象与修订均相符 |
| `changed` | 服务返回了其他修订，正文只能用于说明本次回读版本 |
| `current_only` | 缺少可核对的修订，只能查看当前页 |
| `source_changed`、`denied`、`missing` | 绑定变化、权限不足或页面失效，无法复核旧引用 |
| `timeout`、`oversized`、`tool_error` | 请求超时、响应超限或上游工具报错，未取得可用证据 |

每个来源默认限时 3 秒，可设 50 至 30000 毫秒，单次 HTTP 响应上限 2 MiB。命中节选最多 2048 个字符，回读最多返回 65536 个字符，截断时标记 `truncated`。服务地址使用 HTTPS，仅回环地址允许 HTTP，不跟随重定向。

私有来源可配置 `token_env`，引用宿主当前账号的专用环境变量，前缀为 `HKB_WIKI_` 或 `HKB_CONNECTOR_`。值只包含 Bearer 令牌本身，启动宿主前设置，不要写入配置或提示词。共享服务必须按用户隔离身份，直接调用 `federation.search` 和 `federation.read` 时可提供每次请求独立的 `tokens={实例名: 令牌}`，传入映射后不会回退使用环境变量。

在线适配器不建立本地正文索引、不保留查询历史、不把结果发给模型。查询词会发送给选中的来源，原文节选会返回调用方。命令行参数、控制台输出和上游服务可能另有留存策略，避免在查询中输入凭据。

## 回归

```powershell
$env:HKB_TEST_EXE = (Resolve-Path target/debug/kb.exe).Path
python -B -m unittest -v integrations.connectors.test_federation integrations.connectors.test_host_wiki
```

设置可执行文件后包含两条原生集成测试。一条连接回环 HKB MCP 并在回读前撤权，另一条使用临时索引、REST 服务和模型请求计数器，检查混合命中、撤权、临时库和宿主状态。其他 REST、MediaWiki、SSE 与超时测试使用合成服务。

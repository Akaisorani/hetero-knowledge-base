# 用自然语言添加网页和 JSON 数据源

在仓库根目录运行以下 PowerShell 命令。需要支持托管连接器的新版本 `kb.exe`。任务配置、宿主状态和知识库分开保存。示例使用占位域名，请换成已授权的真实入口。

```powershell
$demo = Join-Path $env:TEMP ("hkb-docs-" + [guid]::NewGuid())
New-Item -ItemType Directory -Path $demo | Out-Null
$kb = (Resolve-Path target/debug/kb.exe).Path
$opts = @("--workspace", "$demo/kb", "--kb", $kb, "--home", "$demo/host")
$description = "每 30 分钟同步 https://docs.example.org/guide/ 的正文"
$plan = python -B -m integrations.connectors @opts plan $description | ConvertFrom-Json
$plan.config | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath "$demo/source.json" -Encoding utf8
Get-Content -LiteralPath "$demo/source.json"
```

`plan` 默认调用 HKB 已配置的模型，输入为固定模板说明和这段需求。避免粘贴私密 URL、密钥、Cookie 或聊天正文。常见的凭据格式会被拒绝，无法保证识别所有敏感内容。命令参数也可能留在本机终端历史中。追加 `--local` 仅使用本机规则。模型不可用或输出校验失败时自动使用本机规则。查看 `planner` 了解实际路径。

生成计划不会向数据源发请求。网页和 JSON 模板由宿主执行固定的 GET 请求，模型不能增加自定义脚本、请求头、删除权限或扩大路径范围。明确提到 MediaWiki 且给出 `/api.php`，或 MCP 且给出 `/mcp`，可直接生成在线查询计划。确认适用的工具名、空间和身份后再启用。未知协议可用 `custom` 开发任务。

## 预览、同步和暂停

先保存并核对配置。下面的预览会在配置额度内访问数据源，返回最多三条截短的样本，暂不写索引。确认内容、范围和 ID 后再添加。新工作区首次索引可在 `$opts` 中传入 `--model-dir` 和本机 E5 目录。

```powershell
python -B -m integrations.connectors @opts preview "$demo/source.json"
python -B -m integrations.connectors @opts add manual "$demo/source.json"
python -B -m integrations.connectors @opts run manual
python -B -m integrations.connectors @opts list
python -B -m integrations.connectors @opts serve
```

`serve` 在前台调度，关闭后停止。一个工作区只运行一个调度器。另开终端传入同一组选项，使用 `pause manual` 暂停采集，`resume manual` 恢复并安排同步。暂停保留已发布索引。`rebuild manual` 从当前可读取内容完整重建，可能清除未再发现的旧内容。`remove manual` 移除登记和本地托管副本。

## 两种配置

### 静态网页

```json
{
  "template": "web",
  "url": "https://docs.example.org/guide/",
  "path_prefix": "/guide/",
  "every_minutes": 30,
  "page_limit": 20,
  "selector": "main",
  "exclude": ["nav", "footer", ".ads"]
}
```

从入口沿同源、同路径范围的链接遍历。路径按目录边界匹配，默认使用入口所在目录。`selector` 和 `exclude` 支持单一标签名、`.class` 或 `#id`。空选择器提取全部可见正文。导航栏不作为正文时仍可发现其中的链接。支持 UTF-8 HTML、纯文本和 Markdown，不执行页面脚本。页面按 URL 标识，使用 ETag 或 Last-Modified 进行条件请求，内容或标题变化后更新版本。导航中消失的页面保留旧版，无法访问的页面会中止本次发布。

### 分页 HTTP JSON

```json
{
  "template": "http_json",
  "url": "https://issues.example.org/api/pages",
  "every_minutes": 60,
  "page_limit": 50,
  "items": "data.rows",
  "id": "id",
  "title": "name",
  "text": "article.body",
  "revision": "version",
  "next": "data.next",
  "authoritative": false
}
```

字段路径用点分隔。根数组时填 `"items": ""`。下一页字段应为同源、范围内的完整 URL 或相对链接，末页可为 null、空字符串或省略。没有分页时填 `"next": ""`。重复 ID、循环翻页、页数超限、同修订正文冲突或中途请求失败均阻止整批提交。没有版本字段时根据内容计算修订。

只有当接口每轮都能提供**完整且一致的权威快照**，并且访问范围固定、分页不会截断时，才手动设置 `"authoritative": true`。此时从完整快照中消失的对象会被删除。默认保留未出现的对象。

两种模板都适合匿名可读取的来源，要求 HTTPS 或本机回环 HTTP。间隔 1 至 10080 分钟，每轮最多 200 页，最多读取 32 MiB。单页响应上限 2 MiB，单篇正文最多 1 MiB，最多保留 4096 个对象。需要登录、私有 SDK、持续订阅或自定义签名的来源可交给外部 Agent。

## 交给外部 Coding Agent

```powershell
python -B -m integrations.connectors @opts export "通过内部手册的专用 SDK 同步变更" "$demo/task" --capability pull
Get-Content -LiteralPath "$demo/task/TASK.md"
Get-Content -LiteralPath "$demo/task/connector-spec.json"
```

使用新目录，选择 `pull`、`push` 或 `search`。导出包包含任务、需求、协议示例和合成数据输入目录，无需 HKB 源码。CodeAgent 可直接打开任务目录并按 `TASK.md` 工作。若已安装并登录 Codex CLI 或 DSH，也可在审阅后任选一条命令启动相应的外部服务。

```powershell
python -B -m integrations.connectors @opts develop "$demo/task" --agent codex
python -B -m integrations.connectors @opts develop "$demo/task" --agent dsh
```

外部 Agent 使用自己的模型、账号、工具和权限，会接触任务目录内容，可能产生费用。调用前确认其本机配置，优先在隔离开发环境中运行。宿主只转交固定指令，清理继承的模型和连接器环境密钥。完成后返回退出码和根目录候选 ZIP 摘要。退出成功仍需审核源码、部署权限和独立测试结果。只有符合 [来源 SDK v1](plugin-platform-quickstart.md) 的原生拉取插件走插件安装和工作区授权。IM 发送端参见[托管实时摄取](connector-im.md)。在线来源按实际只读 API 或 MCP 接口注册。

## 隔离复测

```powershell
python -B -m unittest integrations.connectors.test_templates integrations.connectors.test_host_templates
python -B scripts/verify-connector-plan.py --kb target/debug/kb.exe
```

单元测试只用回环 HTTP 服务和模拟的外部进程。宿主测试需要编译后的 CLI，可用 `HKB_TEST_KB` 指定路径。模型测试使用临时配置与本机合成响应，验证三种模型协议、需求边界和模型改写 URL 被拒绝。以上复测不消耗真实外部 Agent 额度。

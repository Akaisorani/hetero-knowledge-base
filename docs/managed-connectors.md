# 托管连接器与增量摄取

v1.8.6 的桌面入口在「数据源 → 自动接入」。使用同一次构建的桌面、kb-link 和 kb 引擎。现有目录和聊天文件仍可从原入口导入。托管连接器使用独立的调度器，不受目录监控开关影响。

| 我要做什么 | 操作与运行方式 |
| --- | --- |
| 定时采集网页或分页 JSON | 输入网址、范围和频率，生成配置，检查参数和最多三条样本，命名并启用。[抓取模板](connector-templates.md) |
| 接入 QQ 或微信机器人 | [安装 IM 适配包](connector-qq-wechat.md)，绑定机器人和允许的会话后启用。QQ 使用签名回调，微信使用 iLink 长轮询。 |
| 接收授权的聊天事件 | 选择 IM 事件模板，配置发送端身份、令牌环境变量名与会话白名单。配套发送端支持离线续投。[IM 实例和队列](connector-im.md) |
| 查询时访问 Wiki | 选 REST、MediaWiki 或 MCP，核对地址和身份。到「知识检索」填写问题，展开「联邦检索」勾选站点并发起。普通检索不发送问题到 Wiki。[联邦查询](connector-wiki.md) |
| 需要专用代码 | 描述目标，展开「开发自定义连接器」，选择能力并导出任务。可交给 CodeAgent，也可显式启动本机 Codex 或 DSH。[开发任务说明](connector-agent-prompt.md) |
| 已有来源 SDK v1 插件 | 在插件市场安装，核对包摘要和权限后授权当前知识库，再通过已授权来源插件模板添加。见下文 |

## 工作区和运行方式

桌面进程托管当前工作区，退出或切换库后停止对应服务。需持续运行可选择常驻主机，使用相同工作区、同一份连接器状态和一个 `serve` 进程。避免桌面和常驻主机同时托管相同实例。网页及插件按分钟调度，IM 约每秒检查一次积压。不同实例可并行准备，索引发布串行执行。拉取失败会退避，最长五分钟后重试。

源码环境使用 Python 3.11 或更新版本。Windows 完整包可将 `python -B -m integrations.connectors` 换成运行目录下的 `link/kb-link.exe connector`，Linux 离线包使用 `kb-link connector`。全局参数在子命令之前。工作区首次建索引可加 `--model-dir` 和已安装的 E5 模型目录。仅隔离测试使用 `--test-embedding`。

下面的例子假设已在当前工作区授权 `demo.handbook`，插件实现的来源名为 `handbook`。配置文件位于索引范围外。首次试用更简单的方式是用[网页模板](connector-templates.md)。

```powershell
$kb = (Resolve-Path target/release/kb.exe).Path
$homeDir = Join-Path $env:LOCALAPPDATA 'com.heterokb.desktop'
$opts = @('--kb', $kb, '--home', $homeDir, '--workspace', (Join-Path $homeDir 'knowledge'))
$cfg = Join-Path $env:TEMP ("source-" + [guid]::NewGuid() + ".json")
'{"template":"plugin","plugin":"demo.handbook","source":"handbook","every_minutes":30}' |
  Set-Content -LiteralPath $cfg -Encoding utf8
python -B -m integrations.connectors @opts preview $cfg
python -B -m integrations.connectors @opts add manual $cfg
python -B -m integrations.connectors @opts run manual
python -B -m integrations.connectors @opts list
python -B -m integrations.connectors @opts serve
```

- `add` 登记实例。没有运行服务时使用 `run NAME` 手动发布。服务运行时新实例自动调度。实例名由 1 到 64 个字母、数字、下划线或连字符组成，支持中文，保留 local 和 tasks。
- `pause NAME` 保留已发布索引并停止后续采集，在线来源暂停后不可查询。使用 `resume NAME` 恢复。任务正在发布时可能报告忙，可待完成后操作。
- `rebuild NAME` 从当前来源重新生成完整清单。本轮找不到的旧内容可能被移除。更换账号、授权范围或模板时使用新实例。插件升级按新摘要重新授权，宿主重新枚举，回滚通过插件市场进行。
- `remove NAME` 移除该实例的索引、接收队列和本地副本，不对上游执行删除。请先停止发送并确认无积压。暂停和插件撤权都不会自动清理已经进入知识库的正文。
- `list` 查看最近成功时间、待重试错误、索引代际、IM 的已收与已发布位置。令牌只填环境变量名，需在启动进程前设置。

## 发布与恢复

[宿主](../integrations/connectors/host.py)按工作区路径区分状态，目录为 `HOME/connectors/<工作区摘要>/<实例名>`。将 HOME 放在普通采集目录之外。状态包含配置、上游定位、正文副本、IM 数据库及同步记录，应按私有资料保护。移动或备份工作区时单独保留这些状态。路径变化会产生新的绑定，不自动接管原实例。只将 input 子目录交给 HKB 扫描。桌面普通来源列表里可搜索托管来源，维护请回到连接器面板。

[发布器](../integrations/connectors/publication.py)用对象 ID 派生稳定文件名，逐批校验摘要。来源 v1 首次调用 enumerate，后续以已提交 snapshot 调用 changes。翻页游标不充当已发布位置。无法增量时重新枚举。只打开所需修订并复用未变内容。v1 一次清单最多 4096 个对象，每份文本最多 1 MiB。当前按文件重用解析结果，仍需扫描目录并按引擎规则发布整库代际。

新清单先写 pending.json，替换托管输入时保留上一批目录。引擎在[发布事务](../crates/core/src/store.rs)里持久化清单摘要，随后宿主提交本地清单和 IM 水位。进程中断后以下一轮读到的已发布摘要为准，补完本地提交或恢复旧目录。输入替换至索引切换之间，旧引文可能提示原件变化。索引仍以成功发布的代际为准。撤回在下一次成功发布后从检索中消失。

## 授权与边界

模型只在生成计划时接收描述，用户可选仅用本地规则。网页和 JSON 只提供匿名读取，原生插件按当前用户权限运行，预览也会执行已授权程序。外部 Agent 使用其自身账号和权限，宿主不自动安装或授权生成物。已入库的正文适用现有知识库的共享、回答和备份设置。在线 Wiki 结果只在联邦查询视图显示，未接入自动回答。每个实例绑定一个模板，同时需要离线和在线时分别添加。原始设想和后续扩展见[初始设计](connector-design.md)。

## 分阶段复测

编译引擎和示例插件后，在仓库根目录执行。测试使用临时库、合成输入、模拟模型与回环服务。模型验收检查三种实际请求协议。WebView2 验收使用单独的应用目录和测试向量，需先运行 `scripts/pack-link-helper.py` 并重新构建桌面。

```powershell
$env:HKB_TEST_EXE = (Resolve-Path target/release/kb.exe).Path
$env:HKB_TEST_KB = $env:HKB_TEST_EXE
python -B scripts/verify-connectors.py --kb $env:HKB_TEST_EXE --example target/release/kb-demo-virtual-source.exe
python -B scripts/verify-connector-plan.py --kb $env:HKB_TEST_EXE
python -B -m unittest discover -s integrations/connectors -t . -vf
python -B scripts/verify-work-im.py --connectors-only --exe $env:HKB_TEST_EXE
python -B scripts/verify-plugin-platform.py --kb $env:HKB_TEST_EXE --example target/release/kb-demo-virtual-source.exe
$env:KB_DESKTOP_EXE = (Resolve-Path target/desktop/debug/kb-desktop.exe).Path
node apps/desktop/tests/first-library.cjs --connectors
```

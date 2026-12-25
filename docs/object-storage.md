# S3 / OSS 分片发布与只读云端 MCP

个人版和小团队继续使用本地磁盘。只有需要将冷数据留在对象存储、按需启动查询节点时才需要此工具。Windows 用户可在「知识库管理 → 对象存储」配置连接。安装包包含连接组件，只有自行部署服务和开发测试需要准备 Python。

## Windows 桌面

使用 Linux 共享服务器时，在「知识库管理 → 云端知识库」关联本机库并开启[自动增量同步](cloud-server.md)。默认目录为 `hkb-libraries/<库名>-<工作区 UUID>/`，无需填写前缀和摘要。下文的桌面快照属于「对象存储 → 高级操作」，单独保存历史版本，不切换共享库。新连接按本机工作区名和路径标识分配独立目录，已保存的自定义前缀继续沿用。资源统计仅计入独立存储操作，不包括自动同步或服务器请求。

一个 Windows 用户保存一个当前连接。账号备注便于辨认，认证使用 AccessKey ID 和 Secret，不要填控制台密码。密钥通过标准输入交给随包组件，使用 Windows 通用凭据保存。切换桶、地域或端点时重新输入密钥。阿里云端点按地域生成，兼容 S3 使用 HTTPS 路径式端点。HTTP 仅供 127.0.0.1 模拟器。连接测试只验证前缀列举权限，不验证写权限。发布还需要读取和创建对象的权限。

资源统计按本机连接累计，包含 SDK 调用次数、成功上传与下载的对象正文和磁盘缓存。不包含 MCP、其他设备的请求、HTTP 头、网络重试和云厂商账单。云端容量按当前前缀列举，每次最多 10 页、10,000 项，超出时显示下限。不包括非当前版本、未完成分片和已删标记。切换凭据或前缀前可先清缓存。移除连接不会删除本地统计、缓存和远端对象。

桌面按工作区记录最近 50 个快照，支持可信摘要、关键词和混合检索、引用回读。启用混合检索后可选择「智能选片」，需要更完整的候选时可关闭它再次搜索。仅发布已确认的整个工作区。桌面切换不会改动 MCP 服务的当前指针。桌面每次操作启动一个短任务，常驻模型仅适用于服务进程。私有桶不是端到端加密方案，部署者自行配置传输、存储加密和访问策略。

## 适合什么场景

例如团队有一个独立的项目资料库，文档、设计图和录音长时间不变。发布机在本地完成索引，将索引和已索引原件发布到私有 S3 桶。查询机按指定快照取回索引，命中后再读取对应的原件。计算结束后可以释放临时磁盘或关闭机器。发布机的本地原件和索引不会被自动移除。

| 数据 | 放在哪里 |
| --- | --- |
| 原件、外置字幕 | 私有桶中的 8 MiB 内容分块。命中后按需取回，流式核验，不持久缓存原件 |
| 索引 | 默认 `tiered` 布局按原生分片分别打包目录库、关键词和向量。每组以 4 MiB 为单位压缩，校验块摘要和还原文件摘要 |
| 查询机 | 每批至多临时展开 8 片，读完释放。引用只展开目录库。关键词、向量各自按需加载，混合检索需要两类索引 |
| 本地缓存 | 可选，指定 `--index-cache` 后默认 512 MiB。索引块按最近访问时间淘汰，超限块直接使用，损坏块重新下载。缓存中可能有可读的原文节选 |
| 交接记录、写入、设备管理 | 留在团队主机。云端 MCP 只读且固定一个快照 |

普通目录和单文件来源合在一个基础分片。若希望把同一大目录拆开，在发布前用已有的 `large-source` 分批扫描。发布不会自动拆分原先的整库索引。发布按 SHA-256 固定版本，查询仍按分片内得分和对象 ID 合并，可能与单库统一排名不同。

### v3 分层清单和向量路由

- 根清单保存模型标识、分片摘要、代表向量和下层清单的内容哈希。服务首次校验后在内存保留一个根清单。词项与对象 ID 的布隆过滤器每 64 片一页，按需要读取。原件映射、索引文件和块地址按片存储，只取候选分片的详情。每片超过 512 份原件时再按摘要范围分页，回读只获取匹配范围。可选磁盘缓存同时存放这些不可变元数据页和索引块。每个清单对象压缩前后各限 64 MiB，单片或根仍有上限。
- 发布时逐片从 Lance 读取已有向量并按内容哈希去重，按哈希顺序取至多 1,024 个样本，选取相距较远的初始中心。经过 4 轮球面聚类，每片最多保存 4 个半精度中心。发布时会读取当前片的完整向量，抽样只限制聚类规模。增量更新复用未变分片的中心、详情和未变过滤页。
- 默认 `--probes 0`，向量及混合查询全搜。设为正数后按查询向量与每片最近代表向量的点积选片，混合检索再补入可能含有标识符的片。保护对象是长度至少 3 且含数字或下划线的 ASCII 词。过滤器可能多读分片。普通英文、中文关键词与引用定位仍走独立过滤路径。近似选片可能跳过相关文档，宜先在目标库校准。
- MCP 中同一项目默认使用一个按需启动的 Rust 查询进程，跨请求复用模型。每个新问题重新编码一次，跨批共享向量。每批重新打开只读索引和核验候选原件，不缓存回答。一次性 CLI 命令退出时释放模型。服务空闲 300 秒后释放进程，下次查询自动启动。`--idle-seconds 0` 可一直保留进程。
- 需要尽量完整的审计、交接和跨文档问答时优先使用默认全搜。选择近似模式后，检查 `approximate`、`shards_read` 与 `shards_total`。MCP 可用 `exhaustive=true` 重试全分片语义检索。此选项可能增加桶请求量。建议同时设置外部访问频率限制。

云端当前提供原生文件来源的关键词、向量、混合检索和按版本回读，暂不提供图扩展、SQL 或多主写入。每批最多 8 片，磁盘缓存额度不包括临时展开、模型、内存或并发查询。原件核验仍可能读取整个视频。根清单和热缓存不能代替服务端授权，撤销用户应从 MCP 令牌文件中移除对应摘要。

## 发布前检查

**以专用工作区为边界。** 工具不会读取桌面收藏项目的勾选范围。一个工作区里有私人来源、已移除资料的历史内容或多个权限范围时，请从准备共享的资料另外建立干净工作区。含停用来源、未完成扫描或待处理分片的工作区会拒绝发布。

发布会上传索引、原件、原始路径及索引中的历史内容，可能包含群聊、附件、推导事实和敏感信息。工具排除 `agent-records.sqlite3` 和 `.agent-domain-context.txt`，不上传管理端的设备令牌。不提供内容脱敏。原始工作区须完全可信，发布时请避免同时修改来源。云端 MCP 读者可以检索所绑定快照的全部来源。项目成员不应直接获得可读取其他项目的桶凭据。

## 操作

使用当前源码构建的 `kb`，Python 3.11 或更新版本和 `botocore`。部署机可以单独安装 `python -m pip install "botocore>=1.40,<2"`。使用部署环境的 AWS 凭据链和区域配置，命令行参数中不需要密钥。自托管服务应支持 S3 SigV4、条件创建、HEAD、GET 和 PUT。自定义端点使用 HTTPS，明文 HTTP 仅限回环测试。不要把凭据或包含凭据的 URL 写入脚本。

以下 PowerShell 示例中的桶名与目录均为占位内容。**执行 publish 会向指定桶实际上传资料。**

```powershell
$tool = 'integrations/s3/kb_s3.py'
$options = @('--kb', 'target/release/kb.exe', '--bucket', 'my-private-bucket', '--prefix', 'project-echo/v1')
# 自托管可追加 $options += @('--endpoint', 'https://s3.example.org')
$published = python $tool @options publish --data-dir 'D:\KB\echo' | ConvertFrom-Json
$published.snapshot
```

将返回的 64 位快照摘要通过可信渠道交给查询节点。也可在同一机器验证。

```powershell
$version = $published.snapshot
$r = python $tool @options search $version '重试' --top-k 3 | ConvertFrom-Json
$r.result.evidence
$hit = $r.result.evidence[0]
python $tool @options evidence $version $hit.object_id $hit.source.version
```

默认关键词查询。要运行混合检索，可在 `search` 后的参数中指定 `--mode hybrid`。v3 查询机可用全局参数 `--model-dir <目录>` 指定本机相同版本的 E5。省略时优先使用原路径。模型仍需通过固定哈希校验。可选缓存参数 `--index-cache <专用目录> --cache-mib 512` 放在子命令之前。缓存包含可读的索引数据，请放在与项目权限一致的位置。

### 更新快照和管理缓存

在发布机重新扫描变更，使用同一桶和前缀传入已核对的基线摘要。

```powershell
$next = python $tool @options publish --data-dir 'D:\KB\echo' --base $version | ConvertFrom-Json
$next | Select-Object snapshot, changed_shards, unchanged_shards, removed_shards, uploaded
python $tool @options --index-cache 'D:\KB-Cache\echo' --cache-mib 512 search $next.snapshot 'SHIP_821'
```

发布机仍需生成本地备份并校验原件。`--base` 省去不变分片的打包、远端逐块检查和上传，依赖基线数据完整。变更分片重新打包并复用内容相同的块。无变化时只读基线清单，返回原摘要。已移除的分片不会加入新清单。若旧块已遗失，应去掉 `--base` 重新发布并验证。v1、v2 的快照仍可查询。升级到 v3 时首次发布不传 `--base`，确认新版本可用后切换服务的快照摘要。继续发布 v2 时使用 `publish --layout compact` 和 v2 基线。不同布局不能混用基线。`publish --layout full` 仅用于普通来源的兼容和对照测试。

缓存按项目隔离。核验成功才复用，目录内只管理 `<SHA-256>.kb-block` 文件。使用同一目录和 `--cache-mib 0` 运行一次可清除受管理的块。先停止共享此目录的其他查询进程。移除服务凭据不会清理查询机缓存。

## 阿里云 OSS

通过 `--oss-region` 指定地域，工具自动使用 HTTPS 和虚拟托管域名。不要再传 `--endpoint`。同地域 ECS 可加 `--oss-internal`，默认使用公网。上传时使用 `x-oss-forbid-overwrite`，本次在北京地域普通桶中验证了重复创建被拒绝。参考[阿里云 S3 兼容说明](https://help.aliyun.com/zh/oss/developer-reference/compatibility-with-amazon-s3)和[PutObject](https://help.aliyun.com/zh/oss/developer-reference/putobject)。

Windows 已配置 `HeteroKB/Aliyun/OSS` 通用凭据时，可显式指定 `--oss-windows-credential`。需要安装 `pywin32`。凭据内容为 UTF-16LE 编码的 JSON，字段为 `access_key_id`、`access_key_secret`。不要把密钥放到命令行或项目配置。省略该开关时使用 botocore 的凭据链，需由部署者提供适用于 OSS 的凭据。

```powershell
$options = @('--kb', 'target/release/kb.exe', '--bucket', 'your-private-bucket',
             '--oss-region', 'cn-beijing', '--oss-windows-credential', '--prefix', 'example/v1')
python integrations/s3/kb_s3.py @options search $version '交接记录'
```

### 少量合成数据联测

`scripts/verify-oss-live.py` 在指定桶随机新建单独的测试前缀，会产生真实请求和少量流量。仅生成两篇合成文档，上传预算 8 MiB、最多 32 个对象。指定的临时目录路径会进入索引，请使用不含个人信息且可写的位置。脚本只删除自己成功写入的对象并逐个核对。测试凭据需要对测试路径拥有读取、创建和删除权限。网络中断、强制结束或删除被拒绝时，按输出的测试前缀核实是否有残留。此脚本不用于生产资料发布。

```powershell
python -B scripts/verify-oss-live.py --bucket your-private-bucket --oss-region cn-beijing --oss-windows-credential --model .local/models/multilingual-e5-small --scratch D:/
```

[实际验证结果](validation-v12.md#阿里云-oss-公网联测)

## 只读云端 MCP

一台计算节点运行 `integrations/s3/cloud_mcp.py` 和本地 `kb` 引擎。只需开放一个项目快照的读权限。计算节点持有私有桶访问权限，客户端仅持有 MCP 读令牌。每个项目单独使用服务端口、缓存目录和令牌文件。当前服务独立于桌面端的可写 MCP，不读取桌面设备授权。建议先在本机试用，然后在与桶同地域的计算节点部署。

在单独的 Python 环境中安装 `python -m pip install "mcp==1.30.0" "uvicorn==0.57.0" "botocore==1.44.23"`。使用 Windows 通用凭据时另装 `pywin32`。以下命令沿用上面的 `$options` 和 `$version`，请先确认它们属于同一个项目。使用当前用户的私有目录，令牌文件仅记录每台设备的 SHA-256 摘要，每行一个。以下示例只为第一台设备创建文件，若文件已经存在则停止。

```powershell
$dir = Join-Path $env:LOCALAPPDATA 'HeteroKB-Cloud\echo'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$readers = Join-Path $dir 'readers.sha256'
if (Test-Path -LiteralPath $readers) { throw '该项目已配置读者，避免覆盖' }
$env:HETEROKB_CLOUD_TOKEN = python -c 'import secrets;print(secrets.token_urlsafe(32))'
$hash = python -c "import os,hashlib;print(hashlib.sha256(os.environ['HETEROKB_CLOUD_TOKEN'].encode()).hexdigest())"
Set-Content -LiteralPath $readers -Value $hash -Encoding Ascii
```

将 `HETEROKB_CLOUD_TOKEN` 的值通过安全渠道交给对应客户端，存入客户端的凭据管理器。服务端无需保存明文。在服务端清除该变量后启动服务。关闭窗口或 Ctrl+C 停止服务。

```powershell
Remove-Item Env:HETEROKB_CLOUD_TOKEN
python integrations/s3/cloud_mcp.py @options --snapshot $version --tokens-file $readers --index-cache "$dir\cache" --cache-mib 512 --port 8798
```

- 客户端选择 Streamable HTTP，地址为 `http://127.0.0.1:8798/mcp`，认证方式为 Bearer。远程客户端可以先建立 SSH 隧道 `ssh -N -L 8798:127.0.0.1:8798 user@compute-host`，再使用同一地址。服务仅监听回环，拒绝带 Origin 的请求。对外部署还需自行配置受控入口、传输加密和限流。
- 用 Codex 时，在客户端环境中配置已签发的 `HETEROKB_CLOUD_TOKEN`，在 `config.toml` 添加下段配置。远端 Agent 无需安装 KB 客户端或配置桶密钥。

```toml
[mcp_servers.heterokb_cloud]
url = "http://127.0.0.1:8798/mcp"
bearer_token_env_var = "HETEROKB_CLOUD_TOKEN"
```

- `search_knowledge` 支持 `query`、`top_k`（1 到 10）和 `retrieval_mode`（默认 `lexical`，可选 `vector`、`hybrid`）。`get_evidence` 使用搜索结果中的 `snapshot`、`object_id`、`file_version`。仅返回文件名和引用定位信息，不返回来源绝对路径字段。原文及节选本身可能包含敏感信息。
- 为下一台设备生成新的随机令牌，将新摘要追加一行。撤销时删掉该设备对应的摘要行，下一个 HTTP 请求重新检查，已返回的内容无法收回。令牌文件最大 64 KiB。最多接受两个并发操作，同一常驻进程的搜索串行执行，可同时回读引用。忙时客户端可稍后重试。
- 发布后先用新摘要核验典型查询和引用，再改 `--snapshot` 并重启服务。回退时指定旧摘要并重启。旧引用只在对应版本回读。也可使用下方本地版本指针，默认不开放公网端口。

## 一致性和故障处理

- 清单最后发布。发布中断时可以重试，存在且长度和哈希元数据匹配的对象会复用。不会覆盖旧快照。哈希相同的块可供多个版本共享。
- 查询使用已校验的指定清单，验证索引块和还原后的文件。命中时查询进程只请求摘要，父进程从对象存储取回对应数据块并检查内容，Rust 引擎流式计算整份原件的 SHA-256。同一次读取中复用同一摘要的核验结果。
- `current` 表示与**指定快照**一致。引用需要同时保留快照摘要、对象 ID 和版本。新资料应重新索引并发布新快照。不会把旧快照自动解释成最新决策。
- 删除本机设备或清理私人数据不会删除云端快照。清理云端前需要核对仍被保留的清单，不要按块的创建时间直接删除共享块。只在明确维护窗口按下方流程回收。

## 验证

`scripts/verify-s3-snapshot.py` 使用回环 HTTP 的 Moto S3 模拟器和隔离测试凭据。用合成资料建库后，移开发布机的原件及工作区，验证二次发布复用、独立检索、回读、缓存损坏、原件缺失、同长度篡改、错误版本和清单损坏。开发依赖为 `moto[s3]` 和 `flask-cors`。不访问真实云桶，也不代表任何云厂商的带宽或费用测试。

### 分片对照和 MCP 联测

先安装测试依赖 `python -m pip install "moto[s3]" flask-cors` 和上面的服务依赖。以下命令仅访问回环模拟器，使用合成数据。

```powershell
python -B scripts/verify-cloud-shards.py --kb target/release/kb.exe
python -B scripts/verify-cloud-compute.py --kb target/release/kb.exe --model .local/models/multilingual-e5-small --scratch D:/
```

上述第二条用 v1 与 v2 做对照，回环模式额外测试 v3 MCP 的近似与完整检索。仅当需要真实联测时，给第二条命令增加 `--live-oss --bucket your-private-bucket --oss-region cn-beijing`。这会读取已保存的 Windows OSS 凭据并在随机测试前缀写入。测试限制 256 次 SDK 操作，上传和下载的对象正文分别限制 8 MiB。清理时逐项删除本次创建的对象、检查已删除并列举该前缀核对为空。网络异常时根据打印的前缀复核残留。请使用无个人信息的临时路径。查看[实测对比与限制](validation-v12.md#分片存算分离与云端-mcp)。

### 本地性能回归

安装上述开发依赖和 `numpy`、`psutil`。在仓库根目录运行，每次指定全新的输出文件。命令没有真实云桶配置入口。

```powershell
python -B scripts/verify-cloud-resident.py --report .local/resident-trial.json
python -B scripts/stress-cloud-million.py --report .local/million-trial.json
```

第一项需要本地 E5 和 Release 版引擎，使用回环 Moto S3。第二项用临时磁盘对象模拟器写入约 1.6 GB 的合成数据，比较路由和全扫。请预留至少 3 GB 可用空间。两组测试的计量范围见[实测说明](validation-v12.md#常驻查询与百万文件模拟)。

## 自适应查询与不停机切换

服务增加 `--adaptive` 后，默认从分片数的平方根向上取整开始探测，至少两片。`--probes N` 可改变起点。保留与最佳代表向量得分差不超过 0.035 的分片。对比较、汇总、多标识符和跨来源问题优先全搜。首轮不足以填满请求数量或缺少点名标识符时，继续读未搜索的分片。混合检索对最多 6 个明确标识符保护逐项命中，缺失时追加关键词查证。取决于分词、语言和数据分布，不能保证完整。默认不开启，自适应模式会增加补搜请求。

以下命令沿用上文 `$options` 和 `$readers`，请使用有访问控制的本机文件夹。激活命令会下载并核验根清单、过滤页和分片详情，可能产生多个请求。切换前应先试查新版本。指针只允许从同一个项目的私有前缀选择快照，保护指针文件和父目录的写权限。

```powershell
$pin = Join-Path $dir 'current.sha256'
python integrations/s3/cloud_admin.py @options --snapshot-file $pin activate $version
python integrations/s3/cloud_mcp.py @options --snapshot-file $pin --tokens-file $readers --index-cache "$dir\cache" --adaptive
```

在另一个终端对同一个指针用新摘要执行 `activate`。每个在途调用仍使用其进入时的快照，下一次请求使用新版本。切换后针对旧摘要的新回读会被拒绝，须重新检索或在独立的旧版服务核验。回退用相同命令指定旧摘要。

## 版本保留与空间回收

默认保留所有快照。仅在专属、只含 v3 的前缀里使用 `cloud_admin.py`，混有其他格式或未识别路径会拒绝回收。以下命令只生成预览，列举前缀、检查元数据和可达性，可能产生大量请求。

```powershell
python integrations/s3/cloud_admin.py @options --snapshot-file $pin collect --retire $obsolete
```

先确认所有其他消费者都不再依赖待退役摘要。停止全部写入、发布和读取进程，重新预览，核对版本及预计回收对象。确需删除时在原命令追加 `--exclusive-offline --confirm-plan <本次计划摘要>`。该开关是操作者声明，不会锁住其他发布机。拒绝删除活动版本和变更后的计划。先移除明确退役的根，保留所有其余根可达的块。其他孤立对象至少保留 24 小时，之后可省略 `--retire` 单独回收。开启桶版本管理时仍可能保留旧版本。桌面仅清本地缓存，不提供一键删除桶数据。

## 构建 Windows 连接组件

在仓库根目录准备 Python 3.13 x64 隔离环境，安装 `pywin32==312 pyinstaller==6.22.3 h5py==3.15.1 numpy==2.3.5 wasmtime==51.0.0 cryptography==51.0.1`，运行 `python scripts/pack-cloud-helper.py`，再运行桌面打包脚本。桌面 OSS/S3 使用随包的 Rust kb-center 签名、收发并校验不可覆盖的对象，独立部署脚本仍使用 AWS 凭据链。存储适配器、[本地大文件清单工具](metadata-catalog.md)和许可信息从 `target/cloud-helper` 写入两个 Windows 安装包。运行 `scripts/verify-storage-desktop.py` 需要测试环境的 botocore、Moto、Playwright 和仓库根目录，默认启动 Release 桌面并使用隔离的本地模拟桶。

运行 `python -B scripts/verify-cloud-resident.py --soak --report .local/soak.json` 复测真实 E5 的自适应选片、点名多证据、并发查询、快照切换和本地回收。此测试仅访问回环模拟服务。

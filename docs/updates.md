# HKB 应用更新

[下载稳定版](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) · [Linux 安装](linux-deployment.md) · [Android 安装](../apps/android/README.md)

## 首次升级

| 安装方式 | 操作 |
| --- | --- |
| Windows 独立版 | 1.5.0 之前的版本先用当前在线或离线安装包覆盖一次。在「通用设置 → 应用更新」可切换更新源、手动检查，或勾选「检测到更新后自动下载」（默认关闭）。开启后，检查到新版本就会在后台下载并验证安装包，点击「安装并重启」才会安装。下载和验证不打断任务。若验证后仍有任务阻止安装，界面会列出这些任务。等任务结束后再点安装即可。 |
| Microsoft Store | 商店向当前设备提供更新后，使用应用内「通过商店更新」或打开商店更新。商店与 GitHub 发布进度可能不同。 |
| Linux 完整包 | 首次按 `uname -m` 选择 x86_64 或 aarch64 包，在独立目录解压，执行 `./kb update --check` 查看，再用 `./kb update` 下载、验证并切换。 |
| Linux 连接包 | 在只含 kb-link 和 dsh-heterokb.tgz 的独立目录运行 `./kb-link update`。 |
| Android | 0.7.2 及以前版本需手动覆盖安装一次。打开「设置 → 应用更新」，或在连接页检查。在系统安装页确认。 |

独立版默认先联系 sas207，连接或验证失败时再尝试 GitHub。桌面在启动及运行期间每六小时检查，提醒可稍后再看。Android 启动或回到前台时检查并缓存六小时。Linux 在交互运行时或服务日志中提醒。手动指定源可用 `./kb update --source github` 或 `--source sas207`。检查更新无需登录知识库。Windows 应用内更新下载在线安装包，完全离线环境请从其他机器获取离线包及校验表。

Windows 安装中止后，若桌面程序已更新而更新组件仍为旧版，检查更新时可选择「修复安装并重启」。只有更新组件验签通过、目标版本不低于桌面且高于旧组件时，才会提供修复。若旧版一直提示检查失败或组件缺失，请关闭 HKB 和使用它的 Agent 宿主，再用最新的[独立安装包](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest)覆盖原目录。遇到文件占用提示请先释放占用，再点「重试」，不要选择「忽略」。

Linux 更新需要程序和父目录可写，并且文件系统支持 renameat2 交换目录。请把知识库、配置、原件和工作目录放在安装目录外。先停止长时间运行的服务，升级成功后按输出保留旧目录并重新启动服务。回退时先停服务，将新目录改名，再把备份恢复到原路径。发现额外文件、符号链接、校验失败或权限不足时会停止安装。请检查原因，保留自己的文件。

远端库显示对方报告的 HKB 版本和协议号。当前支持协议 1。软件版本不同但协议相同仍可使用。出现协议不兼容时，更新较旧一端并重新核对版本。旧主机可能未报告版本。网络故障或服务器身份变化需要分别排查，切勿为恢复连接而忽略身份变化。

## 通过已连接的 Windows 电脑更新 Linux 中心

从 1.8.5 起，中心无法访问更新源时，可以由能访问更新源的 Windows 独立版中转。两端默认关闭。首次需手动升级两端，Linux 使用对应架构的完整包。先按上面的要求分开存放程序和数据，保留旧安装目录。

1. 在 Linux 上用运行中心的账号执行 `./kb-link update --peers auto`。若 `serve` 设置了 `--home`，所有中转命令也应指定相同的目录。保持 `./kb-link serve` 运行。
2. 用 Windows 桌面加入中心的共享库。打开「通用设置 → 应用更新」，选择能访问的更新源，例如 GitHub，勾选「帮助已连接的 Linux 知识库中心获取 HKB 更新」。这个选项独立于桌面的自动下载。无需共享本机资料或开放写入。
3. 点「立即中转检查」，在 Linux 用 `./kb-link update --peers status` 查看策略、收到的版本和进度。桌面保持运行时会定期重查，正常检查间隔六小时。断线后按中心记录的字节位置续传，网关回退线路会限速。

| Linux 参数 | 作用 |
| --- | --- |
| `--peers check` | 只接收签名清单 |
| `--peers download` | 下载并校验，在本机等待安装 |
| `--peers install` | 停服后安装已下载的包，完成后手动启动服务 |
| `--peers auto` | 下载完成后自动停服、验证、切换并按原参数重新启动，连接会短暂中断 |
| `--peers off` | 停止接收并取消尚未启动的自动安装 |

Windows 和 Linux 分别使用内置公钥校验发布清单，并核对目标架构、大小和 SHA-256。中心仅安装比当前版本新的官方签名版本。对端不能指定命令、安装目录或自动安装策略。安装前会验证暂存目录中的校验表和两个程序的版本。失败时查看 `status`，排除目录、权限或空间问题后重新执行 `--peers auto`。成功后 `backup` 指向上一个程序目录，确认稳定后可自行清理。

## Windows 独立版和 Linux 的代理排查

以下行为适用于 1.6.1 起的 `kb-link`。旧版 1.6.0 直接连接更新源，不会读取代理。商店版由 Microsoft Store 处理。

- 每次请求和 GitHub 跳转都先判断 `NO_PROXY`，再依次读取 `HTTPS_PROXY`、`HTTP_PROXY`、`ALL_PROXY`。变量名也支持小写。未指定时，Windows 读取当前用户的手动代理及例外列表，无需设置 WinHTTP。未配置代理或命中例外时直连。
- 支持以 `http://proxy.example:8080` 或 `proxy.example:8080` 指定 HTTP CONNECT 代理，隧道内仍使用 HTTPS。暂不执行 PAC/WPAD，不处理代理登录、SOCKS 或到代理本身的 TLS。代理失败时不会自动绕过它直连。自动模式可换源，每个目标按自身的代理规则访问。
- TCP 连接、CONNECT 和 TLS 握手的套接字超时为 8 秒，清单读取超时 8 秒，安装包读取超时 30 秒。按阻塞操作计时，DNS、多个地址、重定向和换源会增加总耗时。

在包含新版 `kb-link.exe` 的目录运行以下命令。只检查签名清单，不会安装。Linux 使用 `./kb-link`。诊断写入标准错误，`--json` 的标准输出仍只包含结果。桌面更新失败时也会显示失败阶段。

```powershell
.\kb-link.exe update --check --verbose --source sas207
.\kb-link.exe update --check --verbose --source github
```

清单验证成功后，如需确认代理允许大文件和安装程序下载，运行 `.\kb-link.exe update --verify-download --verbose --source github`。该命令会下载稳定版完整安装包，即使当前版本已是最新。它验证清单签名、文件长度和 SHA-256，输出 `Verified` 后即可确认成功。文件保存在临时目录，校验结束后清理，不执行安装或切换版本。指定 `--source sas207` 可单独验证主源，省略 `--source` 则测试自动换源。

Windows 可单独运行[诊断脚本](../scripts/diagnose-updates.ps1)。在脚本目录执行 `./diagnose-updates.ps1`，可加 `-Proxy http://proxy.example:8080` 指定此次测试的代理，或加 `-KbLink .\kb-link.exe` 对比修复版客户端。脚本用系统 curl 检查百度、GitHub 和 HKB，分别对 GitHub 和 HKB 加测 TLS 1.3。当前目录生成 `hkb-update-*.txt`，记录 UTC 时间、系统和工具版本、代理来源、状态码和耗时，不含代理地址、账号、响应头和下载链接参数。curl 的 `connect` 是代理响应码，`tcp`、`tls`、`total` 为自请求开始的累计秒数，未完成的阶段可能显示 0。GitHub 首跳 302 属正常结果。判断 HKB 可用性以客户端验签结果为准。

| 观察结果 | 核对内容 |
| --- | --- |
| `via=windows`、`via=https_proxy`、`via=direct` | 分别表示使用 Windows 手动代理、环境变量代理、无代理直连。出现 `no_proxy` 或 `windows-bypass` 表示命中了例外。 |
| `TCP DNS`、`TCP timeout` | 使用代理时先检查代理域名解析和端口，直连时检查目标地址。 |
| `CONNECT HTTP-407` 或 `CONNECT HTTP-403` | 前者需要代理认证，后者检查代理访问策略。 |
| `CONNECT-200/TLS timeout` | 代理已接受隧道，客户端未完成 TLS 握手。记录时间，请网络管理员核对代理上游连接、TLS 检查策略和服务端同一时段的握手记录。 |
| `SPKI` 或 `certificate-…` | 前者检查 sas207 是否换钥或代理是否替换证书。后者检查 GitHub 证书链、域名和系统信任。不要关闭验证。 |
| `manifest verification`、`SizeMismatch`、`SHA256Mismatch` | 检查签名清单、下载完整性及代理缓存。失败文件不会作为已验证安装包使用。 |

sas207 清单为 `https://hkb.akaisora.tech/desktop/updates.json`，安装包路径为 `/desktop/<签名清单中的 sha256>`。服务要求 TLS 1.3，使用自签证书。客户端在发送 GET 前核对固定公钥，普通浏览器或 curl 可能报告不受信任。需要企业代理允许到 `hkb.akaisora.tech:443` 的端到端 TLS 隧道。根路径、主域名及知识库中继端口均不能用于验证此服务。

GitHub 备用清单为 `https://github.com/Akaisorani/hetero-knowledge-base/releases/latest/download/updates.json`，安装包取自同仓库的 `releases/download/v<版本>/<文件名>`。允许的 HTTPS 目标仅为 `github.com`、`release-assets.githubusercontent.com` 和 `objects.githubusercontent.com` 的 443 端口。若公司允许 GitHub 且该源检查通过，可在「通用设置 → 应用更新」选 GitHub，避免等待首选源超时。

## Windows 独立版代理复测 · 2026-12-24

- 修复版 `kb-link.exe update --verify-download --source github --verbose` 在企业网络读取 Windows 手动代理，经 TLS 1.2 下载 v1.6.0 在线包，耗时 203.96 秒。签名清单、218735943 字节及 SHA-256 均通过，与 sas207 直连结果一致。30 秒为读取超时，非整包时限。该命令不执行安装。
- 同一企业网络下 sas207 返回 CONNECT 200 后 TLS 握手超时。服务仅支持 TLS 1.3，尚无代理侧或服务端握手记录可确认原因。本机模拟该超时，自动模式在 8.05 秒后换到 GitHub，整包校验和临时目录清理通过。
- 已发布的 v1.6.0 未包含本次修复。旧版若无法联网更新，需用新版独立安装包覆盖。

## 发布维护

从[01 构建与复测](tasks/integration.md#构建与复测)准备版本、引擎和连接组件，Linux 工作流与 Windows 本机构建同时启动。使用同一个新发布目录 OUT，按产物就绪顺序执行。默认不上传，不需要额外再跑一次预检。

| 时机 | 命令与行为 |
| --- | --- |
| 仅排查源码 | `python -B scripts/release-candidate.py` 检查版本、连接、存储、手机更新、桌面及本机四来源联邦，首个失败即停。需要当前 Release CLI、Node 和 Playwright。 |
| 两端连接工具就绪 | 运行 `python -B scripts/pack-codeagent.py --out OUT` 生成 `codeagent-heterokb.zip`，再用 `python -B scripts/verify-codeagent.py --package OUT/codeagent-heterokb.zip --kb target/release/kb.exe` 验证。最终校验会将包内的 Windows 和 Linux 连接程序与各自的独立 Agent 比对。扩展 ID 和 AgentCenter 包名均为 `heterokb`，与 ZIP 文件名分开校验。 |
| Windows 组件就绪 | `python -B scripts/release-candidate.py --windows OUT --draft ID` 包含预检。离线包先构建、解包、核验模型及运行时，随后上传与在线包构建重叠。两次打包共用锁。7z 不在 PATH 时加 `--seven-zip 路径`。本地构建省略 `--draft ID`。 |
| Linux 每个架构验收通过 | `python -B scripts/release-candidate.py --linux OUT --arch ARCH --draft ID` 可在另一终端提前传完整包。同步执行下方 sas207 暂存与各端升级测试。 |
| 两路结束且签名和校验表已备齐 | `python -B scripts/release-candidate.py --check OUT --draft ID` 校验十二个文件、桌面签名与 APK 大小和哈希，并发补传缺件，核对草稿全量。省略 `--draft ID` 仅本地校验。 |
| 发布稳定版 | `python -B scripts/publish-updates.py OUT --release ID` 复核本地文件、远端标签与附件，发布为 GitHub Latest，切换 sas207，再从两个客户端入口读回同一份签名清单。两处都验证通过才算发布完成。 |

ID 是当前版本 GitHub Release 的数字编号，两步使用同一 ID。需 requests 和发布环境的 GH_TOKEN 或 GITHUB_TOKEN。构建期间保持草稿，缺包时重跑 `--check OUT --draft ID` 即可跳过相同文件。发布前完成包级回归、APK 签名核对和发布说明复核，将当前 HEAD 的版本标签推送到 GitHub。仅上传安装包不会让旧客户端发现更新。

若发布中断，保留原目录和标签，重跑 `--release ID` 会复核已公开的附件，跳过已完成的切换。自动模式优先使用 sas207，只要该源返回有效清单，就不会继续查询 GitHub。任一来源仍返回旧清单时，发布命令会报错。

1. Windows、Linux 与连接工具共享稳定版号。同步 Cargo、桌面配置、连接工具及云端信息接口的版本。只有破坏兼容性的通信改动才需要调整协议版本，届时一起更新主机、桌面、Linux 与手机的支持范围。
2. [Linux 引擎工作流](../.github/workflows/linux-engine.yml) 为 x86_64、aarch64 各生成一份引擎。ARM64 在 AlmaLinux 8 编译并附带 OpenSSL 3，普通更新包必须同时在 glibc 2.28 和 Ubuntu 24.04 解包验收。按架构运行[完整包工作流](../.github/workflows/linux-bundle.yml)，填引擎运行 ID 和架构。它核对引擎来源，提取固定版本的同一 E5 模型，并在原生运行器验收解包结果与升级切换。下载对应的 `linux-ARCH-bundle` 工件并校验摘要，将包放在 OUT。也可在目标机器按 [Linux 部署](linux-deployment.md) 本机构建。分步组装时，`stage-linux-runtime.py`、`stage-linux-link.py`、`assemble-linux.py` 均传相同的 `--arch ARCH`，为每个架构使用独立空目录。清单保留旧键 `linux` 对应 x86_64，`linux-aarch64` 对应 ARM64，轻量连接包共用 `client`。
3. 发布目录 OUT 需要同版 Windows 在线安装程序、Linux x86_64 和 aarch64 完整包、heterokb-agent-linux.tar.gz。发布账户执行 `python -B scripts/publish-updates.py OUT` 签名并回验 updates.json。脚本使用 Windows 当前账户 DPAPI 保护的本机签名密钥。私钥不得进入仓库、更新服务器、客户端或 GitHub。保留可恢复的发布账户及密钥备份。换签需先安排现有版本可验证的过渡发布。
4. 可提前用 `--stage linux --stage linux-aarch64` 等仅暂存文件。正式发布使用上表的 `--release ID`，`--publish` 仅维护 sas207。服务只分发 /desktop/updates.json 和清单引用的 /desktop/文件哈希，客户端验证 Ed25519 清单、平台文件名、版本、长度和 SHA-256。sas207 还需匹配已固定的 TLS 公钥。任一来源的安装文件必须与签名清单完全相同。
5. 按[手机发布流程](../apps/android/updates/README.md)独立提高 versionCode 并沿用原有 APK 签名。GitHub 最新稳定 Release 保留 updates.json、上述四个安装文件、android.json、heterokb-android.apk 和 SHA256SUMS.txt。单独发布某一端时也要保留其他端的有效更新入口。Windows 离线包、DSH 和 [CodeAgent CAC](../integrations/codeagent/README.md) 随附。商店 MSIX 单独在 Partner Center 发布。
6. 分别检查两个来源。Linux 用 `./kb update --check --source github` 和 `--source sas207`。Windows 在通用设置选择两个来源，手机在应用更新页切换。为修复错误发布，请提高版号重新发版，客户端不自动降级。
7. 每次发布后用 `ssh sas207 'df -h /; du -sh /opt/heterokb-updates/releases'` 复查空间。桌面和 Android 的 `--publish` 在发布锁内核对原清单、校验新文件、切换清单，再删除上一清单中已被替换的安装包。保留共用文件、暂停清单引用的 APK 和其他暂存包。`--stage` 不清理。若提示清理失败，核对当前清单和待发布任务后单独处理遗留文件。

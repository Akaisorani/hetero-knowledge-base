# Hetero KB 的 Microsoft Store 发布与升级验收

Hetero Knowledge Base 已通过认证，可在 Microsoft Store 搜索，发布者为 Han Yue。微软负责 Store MSIX 的正式签名与分发。下文保留打包、提交和两版 Store 包的升级验收流程。 [公开商店页](https://apps.microsoft.com/detail/9NRRD306XKD9)

| 项目 | 正式值 |
| --- | --- |
| Package/Identity/Name | `HanYue.HeteroKnowledgeBase` |
| Package/Properties/PublisherDisplayName | Han Yue |
| Package Family Name | `HanYue.HeteroKnowledgeBase_ctmbg9xa1n9sm` |
| Store ID | `9NRRD306XKD9` |
| Microsoft Store 深层链接 | `ms-windows-store://pdp/?productid=9NRRD306XKD9` |
| Web Store URL | [Hetero Knowledge Base](https://apps.microsoft.com/detail/9NRRD306XKD9) |

## 1. 预留应用并取得正式包身份

1. 用你的 Microsoft 账号登录 [Microsoft Store 开发者入口](https://storedeveloper.microsoft.com/)，完成 Partner Center 的开发者注册与身份验证。
2. 创建 Windows 应用产品并预留 Hetero Knowledge Base 的名称。打开该产品左侧的 **Product management → Product identity**。
3. 复制三项完整原值，分别为 `Package/Identity/Name`、`Package/Identity/Publisher` 和 `Package/Properties/PublisherDisplayName`。另外记录 Store ID、Package Family Name（PFN）和商店链接，后两项用于验收和排查，不写到清单的 Identity 字段。后续更新沿用这三个身份字段和清单里已有的应用 ID `HeteroKB`。 [微软的产品身份说明](https://learn.microsoft.com/en-us/windows/apps/publish/view-app-identity-details)

## 2. 打包和本地预检

从 Partner Center 复制包身份，在本地创建 `.local/microsoft-store-identity.json`，填写 `identityName`、`publisher` 和 `publisherDisplayName`。从项目根目录运行以下命令可生成 x64 候选包。`-Offline` 适用于已经准备好依赖的开发机。包版本来自桌面配置的三段版本号，脚本追加第四段 `0`。每次提交升级都提高版本，提交前核对 CLI、桥接程序和桌面配置的版本一致。

```powershell
$version = (Get-Content -Raw '.\apps\desktop\tauri.conf.json' | ConvertFrom-Json).version
$package = ".local/releases/heterokb-store-x64-$version.msix"
.\scripts\build-desktop.ps1 -Release -Offline
.\scripts\build-store-msix.ps1 -IdentityFile '.local/microsoft-store-identity.json' `
  -DesktopDirectory 'target/desktop/release' -Output $package
Get-FileHash -LiteralPath $package -Algorithm SHA256
```

- 采用独立测试身份做侧载时，可用 `-IdentityName`、`-Publisher`、`-PublisherDisplayName` 指定测试身份，并另选输出路径。`build-store-msix.ps1` 默认读取 `target/desktop/debug`，正式候选包使用上面指定的 Release 目录。
- 用 SDK 的 `MakeAppx unpack` 解到一个新目录，逐项核对 `AppxManifest.xml` 的身份、版本、目标架构以及入口 `kb-desktop.exe`。检查 `runtime` 包含 CLI、桥接程序、DLL 和 DSH 插件包。Store 包使用按需下载 E5 的小包布局，第一次建立语义索引时走应用内下载。
- 在干净 Windows 虚拟机先检查普通用户启动、WebView2、目录选择、E5 下载、检索和引用，并运行 Windows App Certification Kit，保存报告。若要在提交前侧载，用独立测试身份和匹配清单 Publisher 的测试证书签名，只在测试 VM 信任公钥证书。用另一份包做正式提交。开发验证包不能作为 Store 升级链的第一版。 [MSIX 签名和侧载](https://learn.microsoft.com/en-us/windows/msix/package/sign-msix-package-guide) · [Store 提交检查](https://learn.microsoft.com/en-us/windows/apps/publish/store-readiness-checklist) · [MSIX 版本与制品要求](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/app-package-requirements?pivots=store-installer-msix)

在装有 Windows App Certification Kit 的测试 VM 中，登录桌面后打开管理员 PowerShell。将 `$msix` 指向测试包的完整路径，再保存报告。解包后运行 CLI 的冒烟测试可验证运行库和检索，但 WACK 与 Store 安装分别记录结果。 [Microsoft WACK 命令行说明](https://learn.microsoft.com/en-us/windows/uwp/debug-test-perf/windows-app-certification-kit)

```powershell
$kit = Join-Path ${env:ProgramFiles(x86)} 'Windows Kits/10/App Certification Kit/appcert.exe'
$report = Join-Path $env:TEMP 'heterokb-wack.xml'
& $kit reset
& $kit test -appxpackagepath $msix -reportoutputpath $report
```

## 3. 首次提交和 Store 签名

1. 在产品下创建首次提交。填写定价、市场、属性、年龄分级、商店标题和描述、支持联系方式、截图和隐私政策 URL。隐私政策应说明本地资料处理、可配置的远程 Agent 或模型调用和用户授权流程。发布含自动回答的版本前，核对已公开的隐私政策是否说明配置模型并启用自然语言查询后，桌面文本检索会默认将问题、相关原文节选、领域知识及匹配的任务方法发送给配置的模型，以及如何在「知识检索 → 回答设置」按工作区关闭。桌面包的 `runFullTrust` 用于本地索引、读取用户选择的文件和启动本机引擎。在审核说明里写清首次导入、按需下载以及不用外部 Agent 也能体验的主流程。
2. 将生成的正式身份 x64 `.msix` 上传到 **Packages**。选择 **Private audience**，添加测试 Microsoft 账号组，在提交设置里核对发布时机，然后送审。请向测试者提供私有受众的认证链接。只设为不可搜索仍可能允许链接访问。
3. 审核通过并发布给私有受众后，微软会重签包。用测试组账号登录 VM 的 Microsoft Store，通过专用链接安装。首次正式 Store 签名在这一环节验证。用户通过 Store 安装，无需导入测试证书。 [上传 MSIX](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/upload-app-packages) · [私有受众](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/visibility-options) · [Store 重签](https://learn.microsoft.com/en-us/windows/apps/publish/get-started)

## 4. 用同一个产品走真实升级

在装好 Store 版 A 的 VM 中，用合成资料建立索引并记录应用版本、PFN、工作区路径、E5 缓存、索引代际和引用的对象 ID、文件版本及位置。写入一条派生记忆，配好插件并实际跑一次查询。让同一受众获得更高版本 B。可在同一受众下启动更新提交，已有稳定版时可为测试组用 Package flight。B 与 A 使用相同包身份和架构，并提高前三段的版本。

在 B 放行前给已装 A 的测试 VM 创建检查点，或准备两台都装有 A 的测试机。一轮打开 Microsoft Store 设置中的应用自动更新，等待商店自行升级，期间不点「获取更新」。另一轮从 A 的检查点恢复，关闭自动更新，再到 Store 的「库」或「下载」选择「获取更新」。商店分发和自动检查存在延迟，记录 B 获准发布和实际升级的时间。

### 复用合成数据验收

从项目根目录运行下列步骤。在 A、B 两个阶段使用同一 Windows 用户和验收目录。

1. 在 Store 版 A 准备合成项目。脚本只向新目录写入，在其中建立含三个聊天群和七类开发任务的索引。

   ```powershell
   $testRoot = Join-Path $env:USERPROFILE 'HeteroKB-StoreAcceptance'
   .\scripts\verify-store-upgrade.ps1 -Phase Prepare -Root $testRoot
   ```

2. 在 Hetero KB 打开 `$testRoot\workspace`。在 DSH 和 ChatGPT 各发起一次查询，例如“查询 demo-R81 的原文，列出消息或文件引用，并按引用读回”。保存宿主输出和工具是否可用的截图，然后记录升级前状态。

   ```powershell
   .\scripts\verify-store-upgrade.ps1 -Phase Record -Root $testRoot
   ```

3. 通过 Store 更新到 B，启动一次 Hetero KB，让它刷新本地插件配置。首次从旧的绝对路径迁移时，关闭再打开 DSH。若 ChatGPT 仍使用旧的本地插件副本，在插件设置中更新或重新导入当前应用提供的插件包，然后开新会话复测。再从两个宿主回读 A 的旧引用并确认原权限。

4. 执行脚本验证版本、E5 缓存、已发布索引、来源哈希、旧对象引用和工作区连接。此时先保留原索引代际。脚本通过后再跑增量扫描和跨会话上下文编译。

   ```powershell
   .\scripts\verify-store-upgrade.ps1 -Phase Verify -Root $testRoot -RequireStoreUpgrade
   ```

新的 Store 清单通过 Windows 的应用执行别名提供固定入口。DSH 的连接配置指向 `%LOCALAPPDATA%\Microsoft\WindowsApps\heterokb-kb.exe`，ChatGPT 的新插件配置指向同目录的 `kb-agent-bridge.exe`。两个文件由 Windows 注册。若应用显示别名不可用，在 Windows 的「应用执行别名」设置核查。固定入口的注册、B 首启后的迁移，以及后续 B 到 C 是否无需重装插件，都作为实机验收项。 [Windows 应用执行别名](https://learn.microsoft.com/en-us/windows/apps/desktop/modernize/desktop-to-uwp-extensions)

| 验收项 | 通过条件 |
| --- | --- |
| Store 更新 | 普通用户在 Store 自动更新或手动「获取更新」后，应用从 A 升到 B。PFN 相同，版本提高，旧包没有先卸载。分别记录手动和自动更新结果。 |
| 工作区与未完成任务 | 应用可启动，不重新要求配置已有工作区；已发布资料、派生记忆、扫描状态和旧引用可读取。再扫一次合成来源，确认能正常发布。 |
| E5 与索引 | 更新前后使用同一已校验模型和现有索引。可暂时禁用测试 VM 的模型下载网络，确认已有工作区仍能完成语义检索。 |
| 插件桥接 | MSIX 的安装目录可能含不同的版本号。重启宿主会话后从 DSH 和 ChatGPT 各验证一次实际工具调用与原文回读。把任何指向旧 WindowsApps 路径的注册视为升级验收失败，修复后用更高版本复验。 |
| 来自 NSIS 的用户 | 另开一条迁移测试。用 NSIS 先备份合成工作区，再安装 Store 版并核对导入、路径访问、引用和插件。根据实测提供迁移入口。 |
| 故障处理 | 保留更新前的可读工作区备份，记录 Store 安装和应用故障。发布修复时提交更高版本的包，再验证原工作区；公开前完成验收。 |

可以用普通用户的 PowerShell 记录 Store 包身份与版本。

```powershell
Get-AppxPackage -Name 'Partner Center 的 Identity Name' |
  Select-Object Name, Version, PackageFamilyName, SignatureKind, InstallLocation
```

至少保留 A 和 B 的包哈希、提交记录、Windows 版本、Store 包信息和测试截图。通过后转为公开受众或分批发布。商店版继续由 Store 更新。GitHub 独立安装版的更新配置另行验收。 [开始更新提交](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/publish-update-to-your-app-on-store) · [测试组更新](https://learn.microsoft.com/en-us/windows/apps/publish/package-flights) · [Store 交付与应用内更新接口](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/package-updates-from-store)

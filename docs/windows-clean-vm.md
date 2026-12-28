# 在干净 Windows 虚拟机验收安装和升级

目标是在 Windows 11 x64 客机内，用普通用户账户离线验收应用。宿主机负责准备介质和保存验收结果。测试用工作区、文档和设备身份均为合成数据。

## 准备虚拟化和微软镜像

Windows 11 客机选第 2 代虚拟机，开启 Secure Boot 和虚拟 TPM 2.0。分配 4 个虚拟处理器、8 GB 内存和 96 GB 动态磁盘。当前开发主机已启用 Hyper-V，管理虚拟机需要由具备权限的宿主用户操作。[Windows 11 客机要求](https://learn.microsoft.com/en-us/windows/whats-new/windows-11-requirements) · [启用 Hyper-V](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/install-hyper-v)

1. 在管理员 PowerShell 启用 Hyper-V。系统要求重启时，先保存宿主机的工作，再自行重启。

   ```powershell
   Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V -All -NoRestart
   ```

2. 使用微软评估中心的 **Windows 11 Enterprise x64 ISO**。可选择简体中文或英语。需要时按微软页面完成登记、安装和激活。核对微软发布的、对应版本及语言的 SHA-256，保留发布来源和计算出的值。[微软官方下载](https://www.microsoft.com/en-us/evalcenter/download-windows-11-enterprise)

   当前英文评估镜像已完整下载，大小为 8,225,329,152 字节。实测 SHA-256 为 `BC3F24086EBADC94489066B5AD78089E2CF5C3491E90E790BB81A2B199C10E38`，与微软发布的 Windows 11 26H2 x64 EN-US 对应值一致。镜像在项目 `.local/clean-windows/Windows11-Enterprise-Evaluation-x64-en-US.iso`。[微软发布的 SHA-256](https://support.microsoft.com/en-us/servicing/os/windows/docs/2026/09/verify-the-authenticity-of-a-windows-11-enterprise-evaluation-iso-file)

   ```powershell
   $iso = '.local/clean-windows/Windows11-Enterprise-Evaluation-x64-en-US.iso'
   Get-FileHash -LiteralPath $iso -Algorithm SHA256
   ```

3. 在 Hyper-V 管理器单击「新建 → 虚拟机」。选择「第 2 代」，按上述规格创建动态 VHDX，ISO 作为安装介质。虚拟机设置的「安全」里使用 **Microsoft Windows** Secure Boot 模板并启用 TPM。系统首次设置需要联网时，可以先接默认交换机。[第 2 代虚拟机与 Secure Boot](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/plan/Should-I-create-a-generation-1-or-2-virtual-machine-in-Hyper-V)

4. 连接虚拟机，在客机内从 ISO 启动并完成 Windows 安装和首次设置。安装目标只选择虚拟机的新磁盘。进入桌面后记下 `winver` 版本，创建普通测试用户，例如 `TestUser`，并确认测试账户属于「用户」组。关闭虚拟机并创建 `Clean-Windows` 检查点。

## 虚拟 DVD 启动失败

如果启动摘要先报 `SCSI DVD ... The boot loader failed`，保持虚拟机连接窗口打开，点击 `Restart now`，让键盘焦点留在客机。在 `Press any key to boot from CD or DVD` 出现时立即按空格。若仍失败，在 Hyper-V 管理器的虚拟机设置中确认 SCSI DVD 指向上述完整 `.iso`，固件启动顺序将 DVD 放在第一位，「安全」使用 **Microsoft Windows** 模板。安装首次重启后让虚拟硬盘启动即可。[Hyper-V 第 2 代虚拟机说明](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/plan/should-i-create-a-generation-1-or-2-virtual-machine-in-hyper-v)

## 离线验收

测试虚拟机可用 PowerShell Direct，从宿主连接时不需要虚拟机网络或 WinRM。先启动虚拟机，确认 所选账号是已有用户配置文件的普通用户，并为客机创建干净检查点。之后在 Hyper-V 设置中断开该虚拟机的交换机。在**宿主机**用已取得 Hyper-V 管理权限的账户打开 Windows PowerShell 5.1，从项目根目录运行下列命令，并在本机凭据窗口输入虚拟机账号。入口检查离线状态，传入并校验三个安装包，在客机用普通用户执行 CLI 验收，并从客机取回 `clean-windows-result.json`。GUI 打开和交互仍在 VMConnect 中另行验证。[PowerShell Direct 前提](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/powershell-direct#requirements)

```powershell
.\scripts\verify-clean-windows.ps1 -VMName 'HeteroKB-Test' -GuestUser 'TestUser'
```

默认从桌面配置读取候选版本，从 1.8.3 升级。脚本按版本查找 `.local/github-release-v版本`，缺包时再查 `.local/releases`。指定 `-PackageDirectory` 时，两个候选包都从该目录取。宿主先运行 `.\scripts\verify-clean-windows.ps1 -CheckPackages`，按各自目录的 `SHA256SUMS.txt` 检查三个包，不连接虚拟机。历史组合可指定 `-Candidate 0.9.8 -UpgradeFrom 0.9.6`。脚本为 UTF-8 BOM，兼容 Windows PowerShell 5.1。

### 验证安装程序自动重启桌面

从干净检查点开始，使用断网的普通测试账户。PowerShell Direct 不运行交互式桌面，宿主只传包和校验文件。

```powershell
.\scripts\verify-clean-windows.ps1 -VMName 'HeteroKB-Test' -GuestUser 'TestUser' -StageOnly
```

在 VMConnect 登录同一账户，打开 Windows PowerShell，切到上一步打印的目录，执行打印的 `-Guest -VerifyRestart` 命令。不要手动打开应用。脚本新装离线包并测试卸载保留库，再安装旧版、建库，以桌面更新采用的 `/P /UPDATE /R` 执行在线包。它检查新进程的启动时间、会话、安装路径、版本、窗口响应和正常关闭，再检查旧模型迁移、索引代际、旧引文及原件。将该目录的 `clean-windows-result.json` 带回宿主，检查 `installer_restart_verified` 和各次升级的 `restarted_pid`。非交互验收不计重启。两种模式都没有触发旧版应用内的下载与退出，也不覆盖 Store。

2026-12-03 已在隔离测试虚拟机上通过普通用户离线新装、卸载保留测试工作区和 V0.9.6 → V0.9.8 升级。另验证了中文语义检索、PDF 第 2 页、聊天消息 ID，以及重启后原页引用。客机实际版本为 Windows 11 26H2 Build 26300.9974。随后以普通测试账户登录，完成桌面端示例来源索引、证据检索和 SQL 查询。[客机验收记录](measurements/clean-windows-v098.json)

管理员可在 Hyper-V 设置的「集成服务」启用「来宾服务」，再使用 `Copy-VMFile -FileSource Host` 将**测试安装包和合成资料**复制进客机；也可在虚拟机断网前用增强会话复制所选测试文件。验证包的 SHA-256 后，断开虚拟网卡并登录普通测试账户。记录系统是否已预装 WebView2。安装包包含 WebView2 的离线安装程序。

| 从检查点开始的用例 | 通过条件 |
|---|---|
| 新装当前候选包 | 普通用户可以完成安装并打开桌面，窗口版本符合预期。导入合成 Markdown、两页 PDF 和测试群聊，索引后按页或消息回读，记下索引及读取结果。 |
| 从 V0.9.6 升级 | 先安装 V0.9.6，导入同一套合成资料，记录工作区路径、引用 ID、版本和原件哈希。关闭应用，断网后原位安装在线候选包（需已有 WebView2）。验证旧 E5 可复用，检查索引代际、引用和原件哈希。 |
| 卸载后重装 | 卸载应用，核对工作区与原件仍在、原件哈希一致。重装后打开原工作区，再次读取同一引用。 |

记录客机版本、普通用户身份、离线状态、安装包 SHA-256、WebView2 状态和通过项。上述用例在客机内实测通过后，再更新 V1.0 验收状态。使用 `Clean-Windows` 检查点分别复验新装和升级。

# HKB 应用更新

[下载稳定版](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) · [Linux 安装](linux-deployment.md) · [Android 安装](../apps/android/README.md)

## 首次升级

| 安装方式 | 操作 |
| --- | --- |
| Windows 独立版 | 1.5.0 之前的版本先用当前在线或离线安装包覆盖一次。1.5.0 起，「通用设置 → 应用更新」可关闭自动检查、切换更新源或手动检查。点「下载、安装并重启」前保存工作。 |
| Microsoft Store | 商店向当前设备提供更新后，使用应用内「通过商店更新」或打开商店更新。商店与 GitHub 发布进度可能不同。 |
| Linux 完整包 | 独立目录解压一次，执行 `./kb update --check` 查看，再用 `./kb update` 下载、验证并切换。 |
| Linux 连接包 | 在只含 kb-link 和 dsh-heterokb.tgz 的独立目录运行 `./kb-link update`。 |
| Android | 0.7.2 及以前版本需手动覆盖安装一次。打开「设置 → 应用更新」，或在连接页检查。在系统安装页确认。 |

独立版默认先联系 sas207，连接或验证失败时再尝试 GitHub。桌面在启动及运行期间每六小时检查，提醒可稍后再看。Android 启动或回到前台时检查并缓存六小时。Linux 在交互运行时或服务日志中提醒。手动指定源可用 `./kb update --source github` 或 `--source sas207`。检查更新无需登录知识库。Windows 应用内更新下载在线安装包，完全离线环境请从其他机器获取离线包及校验表。

Linux 更新需要程序和父目录可写，并且文件系统支持 renameat2 交换目录。请把知识库、配置、原件和工作目录放在安装目录外。先停止长时间运行的服务，升级成功后按输出保留旧目录并重新启动服务。回退时先停服务，将新目录改名，再把备份恢复到原路径。发现额外文件、符号链接、校验失败或权限不足时会停止安装。请检查原因，保留自己的文件。

远端库显示对方报告的 HKB 版本和协议号。当前支持协议 1。软件版本不同但协议相同仍可使用。出现协议不兼容时，更新较旧一端并重新核对版本。旧主机可能未报告版本。网络故障或服务器身份变化需要分别排查，切勿为恢复连接而忽略身份变化。

## 发布维护

1. Windows、Linux 与连接工具共享稳定版号。同步 Cargo、桌面配置、连接工具及云端信息接口的版本。只有破坏兼容性的通信改动才需要调整协议版本，届时一起更新主机、桌面、Linux 与手机的支持范围。
2. [Linux 引擎工作流](../.github/workflows/linux-engine.yml) 产出 engine.tar.gz。校验 Actions 工件与提交后，运行 `scripts/stage-linux-runtime.py --out STAGE/bin --cache CACHE` 和 `scripts/pack-link-linux.py`，再用 `python scripts/assemble-linux.py engine.tar.gz STAGE MODEL OUT/heterokb-linux-x86_64-1.6.0.tar.gz`。STAGE 必须是新建的目录。也可在 Linux 直接运行 [package-linux.sh](../scripts/package-linux.sh)。只压缩目录内容，顶层应直接包含 kb 和 SHA256SUMS。在 Linux 解包，运行 `python3 scripts/verify-linux-package.py BUNDLE`。
3. 发布目录 OUT 需要同版 Windows 在线安装程序、Linux 完整包、heterokb-agent-linux.tar.gz。发布账户执行 `python -B scripts/publish-updates.py OUT` 签名并回验 updates.json。脚本使用 Windows 当前账户 DPAPI 保护的本机签名密钥。私钥不得进入仓库、更新服务器、客户端或 GitHub。保留可恢复的发布账户及密钥备份。换签需先安排现有版本可验证的过渡发布。
4. 复核哈希后加 `--publish` 上传到 sas207。可提前用 `--stage linux` 等仅上传文件。服务只分发 /desktop/updates.json 和清单引用的 /desktop/文件哈希，客户端验证 Ed25519 清单、平台文件名、版本、长度和 SHA-256。sas207 还需匹配已固定的 TLS 公钥。任一来源的安装文件必须与签名清单完全相同。
5. 按[手机发布流程](../apps/android/updates/README.md)独立提高 versionCode 并沿用原有 APK 签名。GitHub 最新稳定 Release 保留 updates.json、上述三个安装文件、android.json、heterokb-android.apk 和 SHA256SUMS.txt。单独发布某一端时也要保留其他端的有效更新入口。Windows 离线包与独立插件另附。商店 MSIX 单独在 Partner Center 发布。
6. 分别检查两个来源。Linux 用 `./kb update --check --source github` 和 `--source sas207`。Windows 在通用设置选择两个来源，手机在应用更新页切换。为修复错误发布，请提高版号重新发版，客户端不自动降级。

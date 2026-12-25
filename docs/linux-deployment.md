# Linux 无桌面知识库

[GitHub Release](https://github.com/Akaisorani/hetero-knowledge-base/releases/latest) 的完整包适用于 Ubuntu 24.04 的 x86_64 和 aarch64（ARM64），构建环境为 glibc 2.39，依赖系统 OpenSSL 3、C++ 标准库。完整包内置 Python 3.12 和联邦依赖。只有轻量 Agent 包依赖系统 Python 3 和 python3-cryptography。完整包包含 CLI、Agent 桥、连接工具、LadybugDB、PDFium、ONNX Runtime 和多语言 E5。

先运行 `uname -m` 和 `getconf GNU_LIBC_VERSION`。如果结果是 `aarch64` 和 `glibc 2.28`，请下载 v1.8.2 的 [ARM64 兼容包](https://github.com/Akaisorani/hetero-knowledge-base/releases/download/v1.8.2/heterokb-linux-aarch64-glibc228-1.8.2.tar.gz)和[独立校验文件](https://github.com/Akaisorani/hetero-knowledge-base/releases/download/v1.8.2/heterokb-linux-aarch64-glibc228-1.8.2.tar.gz.sha256)。该包在 AlmaLinux 8 的 ARM64 环境验证，依赖系统 libstdc++，自带 OpenSSL 3.5.10。无需升级系统 glibc。v1.8.2 更新器仅按 CPU 选包，兼容包用户后续请手动选择对应 glibc 版本。

以下首次安装示例适用于上面的三种环境。在下载目录执行，目标目录应尚不存在。

~~~sh
(
set -e
case "$(uname -m) $(getconf GNU_LIBC_VERSION)" in
  "aarch64 glibc 2.28") arch=aarch64-glibc228 ;;
  "aarch64 glibc 2.39") arch=aarch64 ;;
  "x86_64 glibc 2.39") arch=x86_64 ;;
  *) echo "请先核对系统架构和运行库兼容性" >&2; exit 1 ;;
esac
pkg="heterokb-linux-$arch-1.8.2.tar.gz"
if [ "$arch" = aarch64-glibc228 ]; then sha256sum -c "$pkg.sha256"; fi
mkdir "$HOME/heterokb"
tar xzf "$pkg" -C "$HOME/heterokb"
cd "$HOME/heterokb"
sha256sum -c SHA256SUMS --quiet
./kb --version
if [ "$arch" != aarch64-glibc228 ]; then ./kb update --check; fi
./kb ingest --root "$HOME/project-docs" --data-dir "$HOME/kb-data" --model-dir "$PWD/model"
./kb search "最近如何调整重试策略" --data-dir "$HOME/kb-data" --top-k 3
)
~~~

程序、授权来源和工作区应放在不同目录。首次登记的模型位置会保存到工作区。只需访问远端时可选择 heterokb-agent-linux.tar.gz，解压到独立目录，运行 ./kb-link。参见[更新与回退](updates.md)和[跨设备使用指南](remote-link.md)。下文旧版服务配置示例需按实际路径调整。

## 随主机启动

要让无桌面主机在重启后自动恢复服务，可由系统管理员安装下面的 systemd 单元。将 `kbowner`、发布目录和状态目录换为实际账户和绝对路径；该账户需要读取已授权原件并写入自己的工作区与设备状态。将单元保存为 `/etc/systemd/system/heterokb.service` 后执行 `systemctl daemon-reload` 和 `systemctl enable --now heterokb.service`。停止自启动并关闭服务使用 `systemctl disable --now heterokb.service`。设备仍通过 SSH 隧道和知识库邀请配对。

```ini
[Unit]
Description=Hetero Knowledge Base
After=network.target

[Service]
User=kbowner
WorkingDirectory=/home/kbowner
ExecStart=/home/kbowner/heterokb-1.8.2/kb remote serve --state /home/kbowner/kb-devices --listen 127.0.0.1:8787
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## 从源码构建及复验

开发机使用 Rust 1.91.0、C/C++ 编译器、CMake、OpenSSL 开发包、protobuf 编译器和 Python 3.12 和 pip。构建锁定在 Cargo.lock；原生归档下载后校验 SHA-256。缓存齐备后可设置 `KB_OFFLINE=1` 和 `KB_DOWNLOAD_CACHE` 离线打包。模型可复用 Windows 包中的模型文件。

```sh
export KB_MODEL_DIR="$HOME/models/multilingual-e5-small"
sh scripts/package-linux.sh "$PWD/.local/heterokb-1.8.2"
python3 scripts/verify-linux-package.py "$PWD/.local/heterokb-1.8.2"
```

打包目标须为新目录。发布前先用真实 CLI 创建工作区并核对来源表；验收脚本再使用 E5 和合成文本、聊天、代码及 PDF 检查三引擎和恢复。其他架构和发行版需要独立验收。[Ubuntu 实测](measurements/linux-v095.json)

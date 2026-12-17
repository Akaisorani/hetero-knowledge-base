# Linux 无桌面知识库

开发版 Linux 服务包集成了 kb-link。共享、发放加入码、独立插件安装与多库选择见[跨设备使用指南](remote-link.md)。下面的 0.9.x 命令仅供维护旧部署时参考。



Ubuntu 24.04.5 x86-64、glibc 2.39 已通过端到端验收。运行端需要系统 OpenSSL 3 和 C++ 标准库。完整包包含查询 CLI、轻量 Agent 桥、LadybugDB、PDFium、ONNX Runtime 和固定版多语言 E5。顶层 `kb` 启动器负责加载随包原生库。如手头没有 Linux 压缩包，可以按下文从源码打包。

```sh
tar xzf heterokb-linux-x86_64-0.9.5.tar.gz
cd heterokb-0.9.5
sha256sum -c SHA256SUMS --quiet
./kb --version
./kb ingest --root "$HOME/project-docs" --data-dir "$HOME/kb-data" --model-dir "$PWD/model"
./kb search "最近如何调整重试策略" --data-dir "$HOME/kb-data" --top-k 3
```

首条摄取命令使用用户已授权的资料目录。来源与工作区应位于不同的目录树中。首次登记的模型位置会保存到工作区。只需从 Linux 访问其他主机的设备可解压较小的 `heterokb-client-linux-x86_64-0.9.5.tar.gz`，直接运行其中的 `kb-agent-bridge`。该二进制不需要模型文件。主机监听回环地址，跨机使用经身份校验的 SSH 通道和单次邀请配对，再由主机授权来源范围和写操作。[实际注册、配对和撤销步骤](validation-agent-integrations.md)

## 随主机启动

要让无桌面主机在重启后自动恢复服务，可由系统管理员安装下面的 systemd 单元。将 `kbowner`、发布目录和状态目录换为实际账户和绝对路径；该账户需要读取已授权原件并写入自己的工作区与设备状态。将单元保存为 `/etc/systemd/system/heterokb.service` 后执行 `systemctl daemon-reload` 和 `systemctl enable --now heterokb.service`。停止自启动并关闭服务使用 `systemctl disable --now heterokb.service`。设备仍通过 SSH 隧道和知识库邀请配对。

```ini
[Unit]
Description=Hetero Knowledge Base
After=network.target

[Service]
User=kbowner
WorkingDirectory=/home/kbowner
ExecStart=/home/kbowner/heterokb-0.9.5/kb remote serve --state /home/kbowner/kb-devices --listen 127.0.0.1:8787
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## 从源码构建及复验

开发机使用 Rust 1.91.0、C/C++ 编译器、CMake、OpenSSL 开发包、protobuf 编译器和 Python 3.11 或更高版本。构建锁定在 Cargo.lock；原生归档下载后校验 SHA-256。缓存齐备后可设置 `KB_OFFLINE=1` 和 `KB_DOWNLOAD_CACHE` 离线打包。模型可复用 Windows 包中的模型文件。

```sh
export KB_MODEL_DIR="$HOME/models/multilingual-e5-small"
sh scripts/package-linux.sh "$PWD/.local/heterokb-0.9.5"
python3 scripts/verify-linux-package.py "$PWD/.local/heterokb-0.9.5"
```

打包目标须为新目录。发布前先用真实 CLI 创建工作区并核对来源表；验收脚本再使用 E5 和合成文本、聊天、代码及 PDF 检查三引擎和恢复。其他架构和发行版需要独立验收。[Ubuntu 实测](measurements/linux-v095.json)

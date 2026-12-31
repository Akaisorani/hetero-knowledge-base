# 跨设备使用知识库 · v1.8.2

Windows 和 Linux 完整包内置[单中心混合联邦](federation.md)。资料所在机器加入中心时可以主动提供本机共享库，默认同步、禁止中心写入。下文介绍仅访问远程库的用法。

要让另一台电脑访问资料，先在保存资料的电脑上共享，再在使用资料的电脑上加入。Agent 可以直接用独立连接包，也可以沿用桌面版的知识库列表。主机与客户端可以是同一台电脑。

## Windows 上共享

1. 打开「知识库管理」。每行显示名称和存储位置。点「新建知识库」，填写名称并选择磁盘上的父目录。确认预览的完整路径后点「创建并打开」。同名文件夹不会被覆盖，已有库请用「打开已有知识库」。原始文件夹在「数据源」里添加。
2. 在「跨设备连接 → 共享本机知识库」勾选一到多个本机知识库。默认只读，需要时勾选允许写入共享记忆。
3. 点「共享并生成加入码」，确认范围，将整段邀请私下发给信任的人。保持应用运行。关闭应用会停止本机共享，再打开会恢复已登记的共享。

服务器 ID 为 12 位数字，加入码为 16 位大写字母和数字，每四位一组。可以带空格或连字符输入。新生成的加入码长期有效，重启服务后仍可重复使用。旧版限时码仍按原期限失效，升级后请重新生成一次。持码人可以申请这台服务器上**全部已共享知识库**的访问权。重新生成会让旧码失效，已加入的设备继续可用。访问授权按用户名折叠，展开后可撤销具体授权，或停止某个知识库的共享。一个设备加入几个库就有几份授权，包含个人知识库在内的授权需分别撤销。撤销设备不会使身份密钥失效。

## Windows 上加入

1. 在「跨设备连接 → 加入服务器」把整段邀请粘贴到服务器 ID 输入框，也可以分别填入 ID 和加入码。
2. 查看可加入的知识库，勾选想加入的共享知识库，填写用户名。首次加入请把只显示一次的身份密钥存进密码管理器。使用另一台设备时填同一个用户名，展开「使用已有身份」，输入密钥。请勿把身份密钥交给同事或发给 Agent。
3. 在「知识检索 → 设置检索范围」勾选要查询的本机库和远端库。选择只影响桌面检索。各插件在自己的设置里单独选择。联合检索会把检索词发给所选服务器，只在客户端合并结果。点「核对原文」回到同一个库和版本。使用综合回答时，选中库的命中节选会发送到已配置的模型。无法访问的库会单独提示。

共享的是整个本机知识库。检索范围不能限制对方能看到的原始资料。请把私人文件放在未共享的本机知识库。客户端不能二次共享远端库，也不能在服务器上创建共享库。同一服务器上的同一身份自动关联同一份个人知识库，用于保存私人记忆。其他普通成员无权读取。能管理服务器文件的系统管理员仍然能读取落盘数据。

## 给 Agent 使用

桌面版「Agent 接入」用于安装和管理本机授权。检索范围与记忆开关在各宿主内设置。安装插件后可直接说「打开知识库插件设置」。各宿主分别保存选择。本机浏览器为通用备用入口。设置页只监听本机回环地址，闲置 15 分钟后失效。请勿复制设置页地址给他人。

- dsh-heterokb 1.3.5 在「设置 → 知识库」中直接加入服务器和配置检索。通过本机默认地址使用，外部地址访问 DSH 时不可调用本机管理接口。
- 支持 OpenAI MCP 扩展的 Codex／ChatGPT 宿主可提供全局侧栏、会话侧栏与插件设置。Claude 支持交互连接器的宿主可调用 knowledge_settings 打开会话面板。未提供对应界面的宿主使用浏览器或会话工具。
- CLI 可直接说「查看知识库设置，只检索已授权的项目库，使用混合检索，打开记忆检索」。Agent 使用 read_settings 获取已授权的选项，通过 configure_retrieval 修改，再读取核对。首次加入服务器、增加授权或重新开启本人明确禁止的权限需在本机操作。宿主可能要求确认修改。默认开启记忆检索和个人记忆保存，保留已有选择。

1. 默认选中可用的当前本机库。桌面版已经连接的服务器会显示在列表中，无需再次加入。首次使用继承已启用的桌面远端库。保存后按该宿主勾选的范围检索。
2. 需要新增远端库时点「加入服务器」，粘贴邀请，查看并勾选共享库，创建用户名或使用已有身份。请自己在设置窗口中输入加入码、身份密钥，勿发给 Agent。插件单独加入时，其他宿主默认不会检索这些新库。
3. 可选混合或关键词检索，并分别设置是否检索记忆、是否允许保存个人记忆。返回条数根据问题和命中内容自动调整。点「保存设置」。项目自动沉淀另由桌面端「Agent 接入 → 宿主自动沉淀」按目录授权。ChatGPT 本机插件不使用这个多库设置页。
4. 旧版 dsh-heterokb 0.9.10 有三种互斥的连接入口和一项记忆组件。若旧版提示「请在运行 DSH 的本机打开设置」，这是 1.2.2 对桌面转发的误判。升级时先在 DSH 移除旧版 dsh-heterokb，再添加 1.3.5 的 tgz 文件并重启会话。新版只有一个组件。使用独立 Windows 插件包时，无需安装桌面版。

- 没有桌面版时，优先从[项目发布页](https://github.com/Akaisorani/hetero-knowledge-base/releases)选择 v1.8.2 或更新版本。Windows 需完整解压 heterokb-agent-windows-x64.zip，双击 kb-link.exe 进行交互式加入。Linux 解压 heterokb-agent-linux.tar.gz，保留 kb-link 和配套 DSH 包在同一个目录。放在固定目录，移动后需重新注册。
- Linux 轻量包使用系统 /usr/bin/python3 3.8+ 和 cryptography，默认使用加密中继。完整 Linux 节点和 Windows 连接包内置 kb-transport，支持 WebRTC 直连。无需安装 HeteroKB 引擎或模型。Agent 可帮忙解压、安装和设置范围。加入码和密钥在你自己的终端输入，勿写入对话或命令历史。

在解压目录运行下列命令。Windows 使用 .\kb-link.exe 代替 ./kb-link。按实际宿主选择一条 install 命令，DSH 的 profile 需与平时启动的一致。已有同名连接时请先核对路径。

```sh
./kb-link configure --agent codex --terminal
./kb-link install --agent codex
./kb-link install --agent claude
./kb-link install --agent dsh --profile headless
```

将 configure 和 install 的宿主参数保持一致。Linux 无图形环境可直接在终端逐项回答，数字序号用逗号分隔。有浏览器时去掉 --terminal。经 SSH 操作时也可用 --no-browser，在另一终端通过 ssh -L 端口:127.0.0.1:端口 主机名 转发输出中的临时端口，然后在自己的浏览器打开完整地址。重启 Agent，询问「列出当前启用的知识库，查找项目交付日期并核对原文」。工具调用保留 library、object_id 和 file_version。保存个人记忆时，默认使用本机当前库，无本机库且只有一个个人库时用它。可明确指定自己的个人库。共享记忆需要共享原文和确认。

## Linux 上共享

在同地域 OSS 配合 Linux 云主机时，可使用[云端部署与本机管理](cloud-server.md)。管理员在桌面「知识库管理 → 云端知识库」创建工作区，关联本机库后自动增量同步。成员按邀请加入一次，同库更新后沿用原授权。下文的完整引擎方案继续用于 Linux 本地原件。

使用 [Linux 完整包](linux-deployment.md)，已包含 Python 和服务依赖。以下命令在包目录运行，使用同一个非 root 系统用户。用 kb ingest 将数据源加入指定目录，定时重复该命令可增量维护。

```sh
./kb ingest --root ~/repo --data-dir ~/kb/engineering --model-dir ./model
./kb-link create --name 工程文档 --directory ~/kb/engineering
./kb-link catalog
./kb-link share --id "替换为上一步返回的本机库ID"
./kb-link serve
```

多库重复登记和共享。省略 create 的 --directory 可创建空库，share 加 --write 允许写入。长期运行可用 systemd 管理 serve 进程。另开终端运行 `./kb-link invite` 获取服务器 ID 与加入码。用 devices 查看授权，revoke --id 撤销单项设备授权，unshare --id 停止共享。客户端使用与 Windows 相同的加入流程。

桌面连续访问同一服务器时会复用会话。版本探测独立运行，空闲约 40 秒后自动释放连接。服务端的 `INFO host Direct ready` 表示直连成功，`INFO session closed Direct` 表示会话正常结束，服务仍在运行。若看到 `WARN session disconnected`，请结合客户端操作是否成功判断。写入时遇到断线，先核对结果再决定是否重试。

Linux 上如需让多个短命令共享连接，可在单独的终端运行 `./kb-link pool`。同一用户、同一配置目录的客户端会通过本机 Unix 套接字复用只读请求的连接。使用自定义目录时，给两端指定相同的 `--home`。按 Ctrl+C 可停止，未启动时客户端照常直连。每次请求仍使用自己的授权，写操作不经连接池。更新程序后请重启连接池。

Linux 终端中的 `invite`、`devices`、`storage` 等命令读取缓存的版本提示，过期后后台刷新，后续命令可显示新版本。要立即联网检查可运行 `./kb-link update --check`。

## 网络与隐私

- 默认网关为 hkb.akaisora.tech:38763。主机保持出站控制连接，支持多个客户端。程序自动生成主机密钥和证书，网关只将短 ID 解析到完整路由。客户端校验证书公钥、完整路由及由加入码生成的校验值后才提交加入码。短 ID 冲突时拒绝解析。请通过可信渠道核对邀请。不要复制或删除服务器的 server-identity 目录。
- 网关可见连接 IP、服务器 ID、时序和流量，转发端到端加密数据。两端支持时尝试 WebRTC 直连，当前默认没有外部 STUN 服务，跨网可能走中继。中继只适合轻量检索，设有连接与流量上限。
- 默认开启局域网备用入口，端口 38763 可改。网关不可用时，邀请会附上可检测到的本机地址。对方必须能路由到这个地址且防火墙放行。无可用地址时不会生成误导性的邀请。自建网关可在网络设置中填写，Linux 使用 --gateway 主机:端口。
- Windows 连接凭据由当前系统用户的 DPAPI 保护，Linux 凭据文件权限为 0600。不要将凭据目录上传到仓库。服务端文件需单独备份。插件通过本机标准输入输出调用工具，不要求用户开放公网 MCP 端口。

## 从源码生成离线插件包

在包含本次改动的 GitHub 版本或离线源码目录中执行。使用 Linux 客户端无需编译 Rust。Linux 运行 `python3 scripts/pack-link-linux.py` 生成 `target/link-linux/heterokb-agent-linux.tar.gz`。Windows 先运行 cargo build --release --locked -p kb-transport，再在隔离环境安装 `integrations/link/requirements.txt` 中的依赖及 PyInstaller，运行 `python scripts/pack-link-helper.py`，分发整个 `target/link-helper/kb-link` 目录。请保留其内部文件的相对位置。Online 和 Offline 都随包提供 Rust 联邦引擎。连接程序与独立版共用，托管中心时由同版 kb 处理向量、模型和图谱，kb-center 负责授权校验、同步接收、笔记和中心冷存储。源码测试先分别运行 cargo build --release -p kb-cli -p kb-agent-bridge 和 cargo build --release -p kb-center -p kb-transport。

管理员可将以下配置保存为用户级 systemd 服务，替换两个路径。登录后启动服务，注销后需要持续运行时，按服务器策略配置用户服务生命周期。

```ini
[Unit]
Description=Hetero KB sharing
After=network-online.target

[Service]
WorkingDirectory=/home/example/heterokb
ExecStart=/home/example/heterokb/kb-link serve
Restart=always
RestartSec=5
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=default.target
```

[查看本次实机验收记录和未覆盖范围](validation-remote-link.md)

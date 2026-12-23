# 06B　跨设备连接、身份与共享

[协作索引](../workstreams.md) · [桌面主卡](desktop.md) · [云端部署与本机管理](../cloud-server.md) · **下一步在隔离环境验证大分片、低磁盘与授权状态备份恢复**。两地真实 NAT 按用户要求暂缓。日常回归优先本机临时网关。

## 01 联调 · 2026-12-23

v1.5.0 的 /v1/info 新增 app_version，桌面和云端均报告 api_version 1。versions 操作按主机合并探测，独立客户端 catalog 的远端条目附 remote 状态。不同软件版本可兼容。复测 integrations/link/test_updates.py 和桌面 --links，三条远端库分别显示 HKB 版本。06B 调整协议前请同步 01、06、08，保留旧主机未报告版本的回归样例。

## 当前实现与设计

- [网络服务](../../integrations/link/network.py)、[加入流程](../../integrations/link/join.py) 和 [网关](../../integrations/link/gateway.py) 分离。主机保持出站可达，支持多客户端。默认协调地址、局域网备用入口与网络边界见[连接说明](../remote-link.md)。直连与中继取决于双方能力和网络条件。
- 普通主机在本地创建和选择共享库，OSS 云主机另支持远端管理员操作。普通客户端通过服务器 ID 和长期加入码选择已共享库。新用户名在该服务端唯一，多端复用必须验证身份密钥。每个身份关联个人库。普通客户端不创建共享库，不转共享已加入的远端库。
- 加入码用于加入，恢复密钥用于证明身份，设备授权控制实际访问。更新加入码不会自动撤销已加入设备。撤销单项授权也不会销毁身份。桌面端 [links.js](../../apps/desktop/ui/links.js) 与 [Rust 调用层](../../apps/desktop/src/links.rs) 需要准确展示这些区别。
- 联合检索在使用端合并，必须保留库、来源和版本。对外共享以库为单位，单次检索勾选不能替代服务端授权。个人库隔离普通成员，服务器文件管理员仍有本地访问能力。

## 依赖与交付

[插件](plugins.md) 消费已授权库列表和连接程序。与其共用 [hub.py](../../integrations/link/hub.py)，先协商配置字段和同时写入顺序。[05](memory.md) 负责个人与公共记忆的存储边界。[03](retrieval.md) 负责结果及原文校验。共享新接口要同步 [Agent 桥](../../crates/agent-bridge/src/transport.rs) 的只读和可写路径。

## 已知问题与待办

1. 用 A1、A2、B 三个客户端准备公共标记和两份不同的私人标记。加入后轮换加入码、撤销某设备的一项授权、停用一库和重启主机，核对可见库、旧会话、已取得的证据 ID 与记忆写入。
2. 复测删除、迁移、改名后遗留共享及离线库部分失败。确认一个客户端直连后，另一个仍能加入。对同名本地、跨库和远端证据核对归属。统计降级原因、耗时、传输量和资源占用。
3. 历史测试包含模拟多设备和公网中继，不能外推到两地 NAT、长期公网负载或当前网关在线状态。运行中的用户服务器与线上配置不属于这次文档整理范围。

## 验收标准与证据

- A1 和 A2 同身份能读取自己的私有标记。B 即使知道用户名也无法读取。公共写入需显式授权，个人写入不能出现在公共搜索、图谱、统计或模型上下文中。
- 新码有效、旧码拒绝新加入，已有设备按授权继续访问。撤权后连旧引用都应拒绝。网关不可达时说明可路由性，不把不可达局域网地址报成跨网成功。
- 本轮连接目录 11 项本机测试通过，已包含 06A 子集。覆盖网关、地址、授权和设置策略。没有部署网关，没有重跑多端完整加入。

```powershell
python -B -m unittest discover -s integrations/link -p 'test_*.py'
```

进阶验证可按[历史验收](../validation-remote-link.md)使用独立的测试网关与合成库。`python integrations/link/verify_auto.py --runtime target/release --gateway $testGateway` 需要先准备可用的测试地址与运行时。不要把邀请、恢复密钥或连接日志写入任务卡。

## 2026-12-21　北京云主机选型

- 接手基线为 `main` / `fb70c49`，工作区干净。本次只更新 06B 卡，无接口或权限变更，未购买、部署或访问真实桶。
- 个人低并发、CPU 运行 E5、使用外部大模型，建议从阿里云华北 2（北京）x86-64、2 vCPU、4 GiB、50 GiB SSD、Ubuntu 24.04 LTS 试起。重建索引与检索错峰。多库并行、大表或多媒体导入时再评估 8 GiB。系统盘须容纳系统、运行时、热库原件、索引、个人记忆、设备状态和临时文件。小机上运行预先构建的[完整 Linux 包](../../scripts/package-linux.sh)，v1.4.0 发布的 Linux Agent 压缩包仅含客户端。
- [加入码共享](../remote-link.md)经 `kb-link serve` 使用主机本地工作区。仅配置 OSS 或只部署网关，电脑关机后无法继续共享电脑上的库。需在云主机准备可读原件并建库，单独备份工作区与授权状态。[OSS 快照](../object-storage.md)可独立提供只读检索，不能直接当作可写共享库。云主机的 OSS 工具需显式传入 `--oss-region cn-beijing --oss-internal`。[同地域轻量主机支持内网访问](https://help.aliyun.com/zh/simple-application-server/use-cases/implement-service-interconnection-over-the-internal-endpoint-of-an-oss-resource)，[流量和请求分别计费](https://help.aliyun.com/zh/oss/traffic-fees/)。
- 本机 `target/release/kb.exe --version` 为 1.3.0，本次改用解包的 Windows v1.4.0 离线 runtime。按 [verify_auto.py](../../integrations/link/verify_auto.py) 建回环网关，服务使用 `--no-lan`，限制两个逻辑处理器、禁用 GPU。分别导入 100 份短 Markdown 和 16 份较长合成 Markdown，每库两个独立客户端，单次两轮、双路并发两轮，直接请求 `search_knowledge`（hybrid、graph、Top-5），12/12 返回目标标记。每 25 ms 对服务进程树求和，空闲 RSS 约 75 MiB，查询峰值 962 MiB，私有提交量峰值 1287 MiB，独立导入峰值 RSS 855 MiB。不含网关、客户端与系统，未限制内存，不能据此推算云端延迟或大库容量。
- 本机复测用 `python -B .local/06b-ecs-sizing.py` 和 `python -B .local/06b-ecs-sizing-long.py`（临时脚本未入库）。上文连接单测 11/11 通过。下一步在北京 Linux 试机上验证完整包、重启自动恢复、原电脑关机后异机加入及原文回读，再测增量导入与查询重叠时的内存和磁盘峰值。原有三客户端撤权测试仍待完成。

## 2026-12-21　北京云主机部署与中继迁移

- 基线仍为 `main` / `fb70c49`，接手时已有本卡的选型记录。新增 [OSS 云服务](../../integrations/link/cloud_host.py)、[查询与记忆存储](../../integrations/link/cloud_store.py)、[部署脚本](../../scripts/deploy-cloud.py)、[本机管理窗口](../../scripts/cloud-manager.pyw)、`kb-link admin` 和 systemd 单元。沿用原生客户端加入和 MCP 调用格式，云端独立实现轻量后端，不改变本地 Rust 引擎的工作区模式。
- 默认协调地址已改为 `hkb.akaisora.tech:38763`，新客户端只迁移原默认入口，保留自定义网关和原路由。新中继通过公网三客户端测试后，已在核对原主机密钥的旧主机停用并禁用旧服务。旧安装包需手动指定新网关。云端主机和中继均已启用自启动。无公网管理 HTTP 端口。
- 新增 `POST /v1/admin`，仅持有独立管理凭据且经完整路由校验的管理工具调用。普通加入码、设备令牌和恢复密钥不能管理。换快照或停用撤销对应库授权，旧引用拒绝。删除保留归档。个人与共享记忆加密写入 OSS、回读成功后提交本地索引，失败不确认写入。共享记忆须核对当前快照原文，个人库由服务端绑定身份。涉及 06/06A 的网关和连接包、02 的 v2/v3 发布、03 的快照引用及 05 的云端记忆边界。01 后续合包需要重建客户端。
- 实机验证用合成资料和三份隔离客户端目录。Windows v1.4.0 离线引擎发布两份 Markdown 到北京 OSS，Ubuntu 24.04 通过内网读取。公网关键词、真实 E5 混合检索、原件核验、重复写、清缓存后两类记忆回读、同身份跨设备、另一身份拒绝、运行中轮换与撤权、删除后旧引用拒绝、服务重启和 Windows 新连接包均通过。清理 10 个测试对象和测试身份后仅保留空的共享只读库。实机 systemd 服务峰值约 1.2 GiB，空闲释放后约 71 MiB，不代表高并发或大库上界。只重启了服务，未重启整机。
- 本机 `python -B -m unittest discover -s integrations/link -p 'test_*.py'` 为 18/18，云存储测试需 botocore。`python -B scripts/cloud-manager.pyw --check` 验证本机已授权的管理通道。打包用 `python -B scripts/pack-link-linux.py`。三客户端复测将前文 verify_auto 的 runtime 指向实际 v1.4.0 运行时。真实云端复测需专用测试主机或隔离状态目录，禁止对用户库轮换、撤权或清理。测试步骤见[云端说明](../cloud-server.md)。
- 失败样例为 tokenizers 1.0.0 移除 no_padding，已固定 0.22.2。仍需测大库长查询超时、状态一致性恢复、机器重启和两地 NAT。服务只读已发布的文档快照，记忆可写；暂不实现本机全量图查询、SQL、旧记忆迁移或双向同步。服务配置中的模型不会自动接收知识库内容。

## 2026-12-21　桌面云端管理、增量同步和记忆归档

- 本轮接手 `main` / `fb70c49` 上一节未提交改动。入口为「知识库管理 → 云端知识库」。[桌面控制器](../../apps/desktop/ui/cloud-server.js) 通过现有 object_storage 的 cloud_admin 操作调用[同步组件](../../integrations/s3/cloud_sync.py)。复用管理员配置、Windows 凭据和 v3 发布机制。首次确认整库后保存受保护的本机关联，按索引代次和分片状态检查，未变时不请求 OSS。自动目录以云端库名和工作区 UUID 区分，独立快照继续在高级操作中管理。
- 管理接口 list 增加 storage，limits 设置本地记忆和缓存上限。advance 仅接受同目录、基线匹配的 v3 版本或已成功的重试，同库更新保留成员授权。停用或旧 configure 切换绑定仍撤权。旧文档引用和基于旧版的共享记忆不跨版本读取。与上节不同，新记忆在[本机加密队列](../../integrations/link/cloud_tiers.py)和索引中一起提交，超限或低空间时合并归档，校验后再切换引用。保留旧 OSS 记录读取。详见[运行说明](../cloud-server.md)。
- 本机复测 `python -B -m unittest discover -s integrations/link -p 'test_*.py'` 21/21，`python -B -m unittest discover -s integrations/s3 -p 'test_*.py'` 4/4。需 botocore 和 cryptography。失败样例覆盖另一个发布机抢先切换、提交后回执丢失、归档回读损坏和低磁盘。重建 `scripts/pack-cloud-helper.py` 后重编桌面，需配套 1.4.0 引擎、E5 和新版连接组件。指定 KB_DESKTOP_EXE 和 Playwright 的 NODE_PATH 后运行 `python -B scripts/verify-storage-desktop.py`，模拟桶 WebView 回归通过。
- 在 sas207 独立临时状态目录通过真实中继和北京 OSS 验证。隔离 Windows 用户目录内从桌面建中文名库并关联，仅导入合成文档。更新文件并完成本机索引后未点击发布，同一成员混合检索命中第 2 版，旧引用拒绝，个人记忆保留。另加文件再次验证增量推进及空闲检查。3 条个人和 1 条共享记忆先产生 0 个归档对象，将上限调至 0 后合为 1 个，清缓存后均可回读。桌面暂停、恢复、修改上限并刷新验证通过。已删除 21 个测试快照及块对象、1 个归档对象和临时服务。
- 正式服务已备份代码和 SQLite，使用 deploy-cloud.py --update 升级，原 1 个空工作区和身份保留，0 设备授权、0 记忆。中继与服务均在线且开机启用。未发布用户本机资料，未替换已安装程序。下一步在隔离环境测大分片发布期间并发扫描、磁盘压力与整机恢复。当前仍需发布机开着桌面完成同步，单个变化分片需本机备份及原件校验，未归档数据依赖服务器备份。

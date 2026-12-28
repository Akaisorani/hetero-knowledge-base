# 06B　跨设备连接、身份与共享

[协作索引](../workstreams.md) · [桌面主卡](desktop.md) · [云端部署与本机管理](../cloud-server.md) · 已复测低盘暂停、断点续传和主机授权库恢复。**下一步用受限卷复测真实写满、并发扫描和整机恢复**。两地真实 NAT 按用户要求暂缓。日常回归优先本机临时网关。

## 中心存储

v1.8.0 见[配置与迁移](../center-storage.md)。v1.8.1 的 storage --admin-user 绑定已有账号，设备撤权独立生效，密钥留在服务端。test_center_storage.py 覆盖回读失败保留热数据、撤回竞态、跨块回读和历史恢复。verify_federation.py 增加管理隔离和 MCP 原件分块。保留 1.7 老库空闲页复用与撤回后 OSS 密文回收限制。

## 联邦引擎

Online、Offline、Linux 节点内置 Rust 联邦引擎。kb 负责 Lance、E5、SigLIP 和 LadybugDB，kb-center 负责设备授权校验、同步接收、笔记和中心 OSS 块。kb-transport 负责 WebRTC、网关心跳重连和回环转发，kb-link 负责身份签名、加密中继和业务调度。独立 Agent 不含检索引擎。先构建同版 kb、kb-center、kb-transport 再测。CPU 运行库固定 1.32.0，旧 1.22 能通过 E5 但无法执行 NaFlex 的 8 位算子。verify_federation.py 覆盖多节点和撤权，verify_replica_engines.py 覆盖模型，scripts/verify-replica-partitions.py 用开发环境的 Python Lance 交叉检查旧格式和分片复用。

来源端关闭共享后立即重开，维护循环可能没看到禁用，旧连接也未收到 EOF。按 offer_session 替换旧任务，避免等待旧连接超时。用 test_link.py 的 test_fast_reenable_replaces_waiting_offer 和 verify_federation.py 复测撤回与恢复。sas207 用 1.8.0 Linux 包和隔离回环网关验证通过。升级后核对 /v1/info 的 app_version 与 engine_version，旧试运行节点曾分别为 1.8.0 和 1.7.1。

桌面短连接退出时曾因标准输入 EOF 跳过 WebRTC 关闭，耗尽 16 个会话名额，三库检索等待 74 秒。传输端先关闭连接再返回错误。verify_federation.py 增加同一主机连续 18 次桌面版本探测，另跑 first-library.cjs --links，保持 32 秒时限。

## 版本探测

v1.5.0 的 `/v1/info` 新增 `app_version`，桌面和云端均报告 `api_version` 1。versions 操作按主机合并探测，独立客户端 catalog 的远端条目附 remote 状态。不同软件版本可兼容。复测 integrations/link/test_updates.py 和桌面 --links，三条远端库分别显示 HKB 版本。06B 调整协议前请同步 01、06、08，保留旧主机未报告版本的回归样例。

## 当前实现与设计

- HKB v1.7.0 内置 [单中心混合联邦](../federation.md)沿用共享设备授权，新增 kb-link center、provide、publication 和 add_contribution。来源只提供本机共享库，中心不能自动写回。复测见 integrations/link/verify_federation.py、test_federated_index.py 和 apps/desktop/tests/linked-search.cjs。保留空团队库首次纠错、来源撤权、禁用分片、传输失败与过期引用反例。sas207 原生包四来源验收及 51 项单测通过，保留联邦只读重连、空闲中继阻塞退出和 Windows 管道阻塞 NumPy 初始化的反例。scripts/evaluate-federated-recall.py 测得联邦 FTS5 找齐证据 24/42，副本和原生混合均为 34/42。完整包复测用 integrations/link/verify_replica_engines.py、scripts/verify-replica-partitions.py 和 scripts/stress-federation.py。sas207 百万文件首轮 1697.50 秒，增量仅传 2000 个，256 MiB 从 96 MiB 续传通过。实测范围和限制见联邦文档。后续优化新版本全库清单核对。

- [网络服务](../../integrations/link/network.py)、[加入流程](../../integrations/link/join.py) 和 [网关](../../integrations/link/gateway.py) 分离。主机保持出站可达，支持多客户端。默认协调地址、局域网备用入口与网络边界见[连接说明](../remote-link.md)。直连与中继取决于双方能力和网络条件。
- 普通主机在本地创建和选择共享库，OSS 云主机另支持远端管理员操作。普通客户端通过服务器 ID 和长期加入码选择已共享库。新用户名在该服务端唯一，多端复用必须验证身份密钥。每个身份关联个人库。普通客户端不创建共享库，不转共享已加入的远端库。
- 加入码用于加入，恢复密钥用于证明身份，设备授权控制实际访问。更新加入码不会自动撤销已加入设备。撤销单项授权也不会销毁身份。桌面端 [links.js](../../apps/desktop/ui/links.js) 与 [Rust 调用层](../../apps/desktop/src/links.rs) 需要准确展示这些区别。
- 联合检索在使用端合并，必须保留库、来源和版本。对外共享以库为单位，单次检索勾选不能替代服务端授权。个人库隔离普通成员，服务器文件管理员仍有本地访问能力。

## 依赖与交付

[插件](plugins.md) 消费已授权库列表和连接程序。与其共用 [hub.py](../../integrations/link/hub.py)，先协商配置字段和同时写入顺序。[05](memory.md) 负责个人与公共记忆的存储边界。[03](retrieval.md) 负责结果及原文校验。共享新接口要同步 [Agent 桥](../../crates/agent-bridge/src/transport.rs) 的只读和可写路径。

## 云端管理与增量同步

- 协调地址 `hkb.akaisora.tech:38763`，只迁移原默认入口，保留自定义网关和路由。只部署网关或 OSS 不能代替可写主机。[云服务](../../integrations/link/cloud_host.py) 的 `POST /v1/admin` 只接受独立管理员凭据及完整路由校验。加入码、设备令牌和恢复密钥均无管理权。
- [桌面管理](../../apps/desktop/ui/cloud-server.js) 经 object_storage 的 cloud_admin 调用[同步组件](../../integrations/s3/cloud_sync.py)。首次确认整库后按代次与分片检查，未变不访问 OSS。发布机需运行桌面。`advance` 仅接受同目录、基线匹配的 v3 版本或已成功的重试。同库推进保留成员授权，停用或 configure 换绑撤权。旧引用和依赖旧版的共享记忆不得跨版读取。
- `list` 返回 storage，`limits` 控制本地记忆与缓存。新记忆随索引提交至[本机加密队列](../../integrations/link/cloud_tiers.py)，超限或低空间合并归档，校验后切换引用。兼容旧 OSS 记录。未归档数据依赖服务器备份。

## 已知问题与待办

1. 用 A1、A2、B 三个客户端准备公共标记和两份不同的私人标记。加入后轮换加入码、撤销某设备的一项授权、停用一库和重启主机，核对可见库、旧会话、已取得的证据 ID 与记忆写入。
2. 复测删除、迁移、改名后遗留共享及离线库部分失败。确认一个客户端直连后，另一个仍能加入。对同名本地、跨库和远端证据核对归属。统计降级原因、耗时、传输量和资源占用。
3. 历史测试包含模拟多设备和公网中继，不能外推到两地 NAT、长期公网负载或当前网关在线状态。

## 验收标准与证据

- A1 和 A2 同身份能读取自己的私有标记。B 即使知道用户名也无法读取。公共写入需显式授权，个人写入不能出现在公共搜索、图谱、统计或模型上下文中。
- 新码有效、旧码拒绝新加入，已有设备按授权继续访问。撤权后连旧引用都应拒绝。网关不可达时说明可路由性，不把不可达局域网地址报成跨网成功。
- v1.5.0 在 Windows 连接单测 33 通过、1 项 Linux 专测跳过，存储 4 通过。Linux 单独跑 test_updates 6 项通过。以合成数据验证过同库更新、旧引用拒绝、个人记忆保留及归档后清缓存回读，不代表当前公网状态。
- 联邦接收在请求清单前与各写事务前检查剩余空间，少于 16 MiB 加两个块时暂停，保留未提交进度。test_federated_index.py 用 8 MiB 合成原件模拟第 3 块后及提交时低盘，重开后从断点继续，提交前旧版可查。预检无法保证事务期间空间充足。
- test_cloud_host.py 用 SQLite 在线备份恢复临时 host.db，同一临时密钥下核对撤权、邀请码轮换、未归档队列回读和重试不重复写入。未覆盖恢复过期备份后重放撤权、对象存储和整机恢复。Windows 上云主机 19、联邦分片 4、中心存储 4 项通过。桌面需重建云端组件并设置 KB_DESKTOP_EXE、NODE_PATH。

```powershell
python -m pip install -r integrations/link/requirements-cloud.txt  # 含云服务测试依赖
python -B -m unittest discover -s integrations/link -p 'test_*.py'
python -B -m unittest discover -s integrations/s3 -p 'test_*.py'
python -B scripts/verify-storage-desktop.py
```

进阶验证可按[历史验收](../validation-remote-link.md)使用独立的测试网关与合成库。`python integrations/link/verify_auto.py --runtime target/release --gateway $testGateway` 需要先准备可用的测试地址与运行时。不要把邀请、恢复密钥或连接日志写入任务卡。

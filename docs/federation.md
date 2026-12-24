# 06B · 单中心混合联邦

## 开发与验收计划

1. **双向加入**。完整节点 B 加入 A 时可选择向 A 提供已共享的本机库。只使用已有的设备授权和加密连接。C 只加入 A 即可发现 B，禁用的库、个人库、已撤销的授权不得成为转发来源。
2. **中心副本**。A 的本机磁盘保存已启用的已索引原件与可检索索引。首次全量，后续按变化传输，校验后原子发布。断线可续，传输失败不得覆盖上一版。关闭同步清理中心副本，停止共享移除目录项。
3. **增量补查**。中心查询未变化部分，在线来源补齐新增、修改，删除不再命中。离线展示已提交版本和状态。按库、对象和版本回读，拒绝过期引用。
4. **跨库贡献**。默认向本人个人库保存，显式选择可写的中心本地库才对成员开放。联邦来源默认只读。引用、补充、纠正、验证、冲突和替代都保留作者、原引用和版本，不替换原结论。
5. **增强检索**。独立比较全文、向量和混合召回，验证图谱跨库路径与视听定位。分别实测百万文件的传输吞吐和真实引擎的检索质量。

验收使用隔离的临时网关、来源、中心和两个成员。仅索引隔离的测试输入，预期和运行状态放在源目录外。覆盖新旧客户端、权限反例、离线、重连和检索回归。

## 建立中心 A

[联邦组件 1.0.0](https://github.com/Akaisorani/hetero-knowledge-base/releases/tag/federation-v1.0.0) 配合 [HKB v1.6.1 完整包](https://github.com/Akaisorani/hetero-knowledge-base/releases/tag/v1.6.1) 使用。A、资料提供方 B 和查询端都需更新 `kb-link`。A、B 使用完整引擎包，Agent 所在电脑只需连接包。Linux 完整节点需要 Python 3.11+、带 FTS5 和 JSON 的 SQLite、cryptography 和 aiohttp。使用同一非 root 系统账号。默认数据目录为 `~/.local/share/com.heterokb.desktop`，可给该节点的每条命令传相同的 `--home /srv/hkb` 指向大磁盘。

### 增强引擎安装

查询端仍可使用轻量连接包。要使用向量、图谱及画面检索，A 使用增强连接程序。建议 B 也使用增强程序，以便从本机已发布的 Lance 数据集直接导出向量，支持暂停同步时在线检索。已启用的库默认同步，来源端写入仍须单独开启。

- 从 GitHub 下载对应平台的压缩包并核对 SHA256SUMS。退出 HKB 和后台共享进程，把 v1.6.1 完整安装目录复制到独立位置。仅在副本中安装组件，保留原安装目录。组件包不含完整引擎和模型，也不会改变主程序的版本号或自动更新渠道。
- Windows 使用独立版。把 ZIP 中的 kb-desktop.exe 放在副本根目录，用 ZIP 里的 runtime/link 完整替换副本中的同名目录，从副本启动。旧连接程序的依赖请勿混用。Linux 将联邦压缩包解到完整包副本根目录，安装下述依赖后从副本启动 kb-link。保留数据和身份目录的备份，避免新旧实例同时使用同一目录。
- 从源码打包时，在仓库根目录运行 `python scripts/pack-link-linux.py`，构建下述 Windows 增强连接程序，并按 Windows 构建说明在 target/desktop 下构建当前桌面 release。最后运行 `python scripts/pack-federation.py` 生成两个平台的压缩包和校验清单。
- Linux 使用 Python 3.12 和完整引擎目录。用同一 Python 版本准备依赖，可以在构建机使用 pip download 准备离线安装包。运行包只在旁边有 kb 和 bin/kb 时才加载同目录的 federation-packages。依赖目录、引擎和模型应由节点管理员管理。
- Windows 用独立环境安装 integrations/link/requirements.txt、requirements-federation.txt 和 PyInstaller，运行 `python scripts/pack-link-helper.py --engines`。增强程序在 target/link-engines/kb-link 下，整个目录一起使用。用 `--runtime` 指向包含 kb.exe、桥接程序和运行库的完整引擎目录。原有轻量包构建命令不变。
- 中心只加载本机固定版本模型并校验 SHA-256。设置 HKB_E5_MODEL 为多语 E5 small 模型目录，HKB_VISION_MODEL 为固定尺寸 SigLIP 2 目录，HKB_NAFLEX_MODEL 为可选的 NaFlex INT8 目录。未指定时依次查找运行时目录内的 model、siglip2-ba1f3b0 和 siglip2-naflex-int8。中心只需对应文本编码器。B 建立视觉索引还需要图像编码器。Windows 原包 ONNX Runtime 1.22 不支持 NaFlex INT8 所需的算子，实测在独立引擎目录使用 1.32 CPU 版本通过。固定尺寸模型可在原运行时建索引。

Linux 完整包目录安装示例，基础网络依赖若已在系统 Python 安装，可省略命令中最后两个包名。

```sh
/usr/bin/python3 -m pip install --target ./federation-packages -r requirements-federation.txt aiohttp cryptography
export HKB_E5_MODEL="$PWD/model"
```

### 启动

在 A 的完整包目录执行下列命令。第一条只运行一次，创建可写的本地团队库。已有可写共享库时直接启动服务。

```sh
./kb-link center --name Team
./kb-link serve
```

在另一终端执行 `./kb-link invite`，通过可信渠道发送邀请。常驻服务、网关选择和授权撤销见[连接说明](remote-link.md)。备份本地库、联邦副本及身份数据。服务器管理员能读取落盘数据。公共网关中继有流量和会话上限，大批量同步宜使用局域网、可直连的网络或自建网关。

## 从 B 向 A 提供资料

Windows 在「跨设备连接」共享本机库，加入 A 时勾选向中心提供共享库。已加入的设备可在连接列表启用双向连接。此选择涵盖本机当前及以后主动共享的库，所有加入该中心共享库的成员都能看到这些联邦库。旧连接和只使用 Agent 的设备不会自动上传。不要把私人文件放进共享库。

Linux 在资料所在机器建立或登记本机库，然后加入 A。代码项目可定时重复第一条命令更新索引。Git 工作区与普通目录使用相同的流程。将示例 ID 替换为上一步返回的实际值。

```sh
./kb ingest --root ~/repo --data-dir ~/kb/project --model-dir ./model
./kb-link create --name Project --directory ~/kb/project
./kb-link share --id 本机库ID
./kb-link join
./kb-link serve
```

加入时选择 A 的 Team 并在本机确认提供共享库。B 主动连向 A，A 无需 B 的加入码。已加入时可用 `./kb-link catalog` 查看 A 的非个人共享库连接 ID，再执行 `./kb-link provide --id 连接ID`。撤回时加 `--withdraw`。连接 ID 与 B 的本机库 ID 含义不同。

| B 的整库策略 | 命令 | 行为 |
|---|---|---|
| 默认或恢复同步 | `./kb-link publication --id 本机库ID --sync on` | 增量传送索引对象和原件，来源只读 |
| 暂停同步 | `./kb-link publication --id 本机库ID --sync paused` | 保留已提交副本，在线查来源当前版 |
| 仅在线 | `./kb-link publication --id 本机库ID --sync off` | 清理中心副本，离线时不可查。首次共享可给 share 加 --sync off |
| 明确开放写入 | `./kb-link publication --id 本机库ID --sync on --write` | 仅允许显式向来源库添加关联记忆。去掉 --write 再执行即收回 |
| 停止共享 | `./kb-link unshare --id 本机库ID` | 移除目录项并清理副本，保留来源原件 |

策略作用于此库连接的所有中心，生效需要 B 与 A 通信。A 不可达时不能假定旧副本已撤回，恢复连接并核对目录。撤回不删除其他成员已保存的笔记和下载内容。普通 share 的 --write 管理直接加入 B 的成员。中心反向写入开关独立，默认关闭。

## Agent 与关联记忆

在使用 Agent 的机器上通过 `./kb-link configure --agent codex --terminal` 加入 A，选择 Team 和本人个人库，再执行 `./kb-link install --agent codex`。Claude 使用 claude。成员无需加入 B。用 list_libraries 核对状态和上次同步时间。search_knowledge 返回 library、object_id、file_version，get_evidence 据此核对原文。

桌面在联邦命中旁选择「添加关联记忆」。Agent 使用 add_contribution，target 为联邦库 ID，并传入原文 object_id、file_version、title、text、relation 和可重试的 UUID request_id。关系可选 cite、supplement、correct、verify、conflict、supersede。默认保存到同一中心的本人个人库。只有明确共享时才给出可写库的 library 和 shared=true。来源即使开启写入也不会自动成为目标。

同时检索原文和贡献库时，即使纠错不重复检索词，也能按原文版本找到它。旧版标注不自动应用到新版。不同观点并列保留，由阅读者或 Agent 核对依据。共享标注不会改写原件或提交 Git 修改。

## 数据和兼容边界

- 拓扑为单中心，只转发本机共享库，检索证据可以沿图谱跨库多跳。已有 OSS 云服务、原生 Rust HTTP 直连和旧连接包继续用原有协议。升级前已加入的客户端需用已有身份重新加入，才能取得联邦能力。
- A 校验已有设备授权，按中心、成员、来源服务器和本机库构造稳定 ID。目录和副本位于数据目录的 federation 下。原件按块保存在 SQLite 中，回读返回索引中的原文片段和位置。连接端从 A 各库取候选并合并排序。
- B 导出已启用目录、文件和已发布分片的当前索引对象，按文件摘要传送变更。不复制凭据、个人记忆表或任意来源数据库。A 建立 FTS5，按文件版本保存 384 维 E5 向量、图关系及证据、768 维 SigLIP 2 向量和媒体定位。中心不打开远端提供的数据库、脚本或模型。
- 首次请求对应检索模式时在 A 本地构建 Lance 或 LadybugDB 缓存，冷启动耗时与库大小有关。缺少兼容文本向量时，用中心 E5 对正文补算。模型空间独立，按文件摘要分区复用 Lance 数据。分区达到 2048 条向量后建 IVF_FLAT，较小分区及带增量过滤的请求使用精确余弦搜索。图谱按发布版本重建。关闭同步或撤回时清除副本及派生缓存。
- Agent 的 search_knowledge 支持 lexical、vector、hybrid、vision 和 multimodal。默认混合使用倒数排名融合。纯向量或画面通道不可用时报告该库不可用，混合文本请求可带告警降到关键词检索。首次同步中断只提供已校验数据的全文检索。guided、prepared、contextual 在副本侧共用混合候选和图谱扩展，不含本机特有的规划器。
- 图扩展默认在混合文本检索开启，可传 graph=false 关闭。一次最多选择同一中心的 16 个已同步或离线联邦副本，最多 3 跳。跨库通过相同的工单号或带下划线的代码标识符建立 SHARED_IDENTIFIER 线索，不能视为事实证明。原生边保留关系、提取方式、置信度及证据。retrieval.path 每步含库、对象、版本，可用 get_evidence 回读。中心本地纠错与个人笔记仍走原文版本关联，不加入共享图谱。
- 来源端先完成文档扫描及 vision-index 或语音转写。画面检索复用相应视觉向量，字幕和转写走文本检索，引用包含时间戳或区间。中心不重新运行语音识别，也不向 Agent 自动发送媒体原件。
- 传输按 384 KiB 分块，校验数据块、原件和索引载荷。每库完整提交后切换，断线按已校验偏移续传。首次同步中断可查已完整校验的文件。清单未收齐或暂停时在线查询 B，清单齐全后 B 只补查变化文件，A 排除被删除及旧版文件。来源离线回退到已提交版本。文件变动要先完成扫描，原件不匹配时不会发布新副本。
- 关联记忆按库和个人身份分区保存在贡献节点的 federation/contributions.sqlite。它们通过新版连接端检索，与原生记忆存储分别维护。显式写在来源端的关联记忆需要来源在线。

## 复测

在仓库根目录使用 Python 3.11+ 运行。默认引擎目录为 target/release，可用 HKB_RUNTIME 指定其他目录。HKB_LINK 指向待测连接包时，验收会实际启动包中的服务和 MCP。

```sh
python -B -m unittest discover -s integrations/link -p 'test_*.py' -f
python -B integrations/link/verify_federation.py
node apps/desktop/tests/linked-search.cjs
```

桌面测试需要 Playwright 和本机浏览器。新建中心、来源、客户端和网关全部使用临时目录。跨网带宽、大目录首次解析、满盘恢复需在目标环境单独评测。

### 2026-12-24 Windows 与 sas207 原生 Linux 验收

Windows 源码版与 sas207 的 Linux 连接包均通过一个中心、四个来源、两名成员的联合检索和单库撤回。源端开关、离线回读、重启恢复、个人隔离、共享纠错和过期引用拒绝均通过。Windows 单测 44 项通过，Linux 目录交换 1 项跳过。桌面检索和三种宿主设置页已通过浏览器回归。

sas207 使用 Ubuntu 24.04.2 x86_64、Python 3.12.3、1.6.1 正式版 Linux 引擎和本次开发版 kb-link。核对发布包摘要和内部清单后，只在临时副本中替换连接程序。系统 Python 缺少 aiohttp，在独立挂载命名空间内复用已有虚拟环境的依赖。所有测试进程以非特权账号运行在仅有回环网络的命名空间内，未使用生产服务或真实资料。连接模块单测 49/49 通过，Windows 48 项通过，跳过 Linux 目录交换。首轮空闲 TLS 中继读阻塞导致中心退出超过 12 秒。取消接收时主动关闭套接字的双向通信后，保持原超时复测通过。反例见 test_link.py 中的 test_cancel_idle_relay_releases_worker。

### 增强引擎验收

两个平台上的打包服务均通过实际 MCP 测试，包含跨三台来源电脑的两跳查询、去掉中间库后路径失效、私有令牌不能用来遍历共享图谱、撤回共享清掉缓存。Windows 托管服务用 PeekNamedPipe 监听父进程。阻塞读取同一管道会令 NumPy 加载卡住，回归测试保留 50 秒的 RPC 超时。

用独立环境准备上述依赖和 Pillow，指定 HKB_E5_MODEL、HKB_VISION_MODEL、KB_FFMPEG_PATH 和 KB_FFPROBE_PATH。Windows 的可选测试再设置 HKB_NAFLEX_MODEL、KB_WHISPER_CLI、KB_WHISPER_MODEL、HKB_TEST_WAV，最后一个变量指向已有的测试语音。

```sh
python -B integrations/link/verify_replica_engines.py
python -B scripts/verify-replica-partitions.py
python -B scripts/stress-federation.py --files 1000000 --change 1000 --mib 256 --report target/stress.json
```

- Windows 与 sas207 验证了已发布的 E5 向量和原生边、删除与同步时过滤、两跳跨库路径、重启与旧版本拒绝。SigLIP 2 固定尺寸模型对三张无文字合成图均首位命中。另验证无声视频画面及 1000–3000 ms 字幕回读。Windows 额外通过 NaFlex INT8 独立向量空间和已有测试 WAV 的 Whisper 转写时间范围回读。
- 独立的索引规模测试包含 12,000 条确定性生成的向量和 11,999 条图边。实测 IVF_FLAT 与精确搜索并存，删除一个对象后复用 15/16 个分区，并验证三跳路径。该测试检查几何近邻和索引维护，语义检索质量使用下方的真实模型题集。

### sas207 百万文件和断点续传

使用隔离的 ext4 磁盘镜像，实际创建 100 万个独立的小文本文件，均含一个可检索片段。首次试跑发现频繁开关 SQLite 写连接开销很高。改用单库串行写连接、4096 项清单分页、每批最多 512 个文件后，复用原有输入，从空中心重新计时，报告中的 seed_s 为 null。进程以低优先级运行，同期有其他隔离验收任务。各阶段时间均为秒。

| 轮次 | 文件载荷数 | 文件包字节数 | 清单 | 传输与校验 | 发布 | 合计 |
|---|---:|---:|---:|---:|---:|---:|
| 首次全量 | 1,000,000 | 450,001,954 | 180.20 | 1374.44 | 142.86 | 1697.50 |
| 改 1,000、新增 1,000、删 1,000 | 2,000 | 900,004 | 217.52 | 5.70 | 52.69 | 275.91 |
| 强制新版本，内容不变 | 0 | 0 | 200.22 | 0.50 | 25.19 | 225.92 |

- 验收逐项核对增删改和旧引用清除。另用一个 256 MiB 随机二进制文件，在 96 MiB 处重新打开接收索引，按持久化偏移续传，最终校验和发布通过。这一轮从开始传块到发布共 48.64 秒。
- 测试直接生成来源清单和片段，用同一进程中独立的来源与中心索引执行实际序列化、读文件、校验、原件存储、FTS5 和发布。包字节数不含清单和网络封装。未计 Rust 首次解析、百万份语义向量或跨机网络带宽。真实 TLS 连接、向量、图谱、视听各有独立测试。
- 版本相同的常规轮询会直接跳过同步。新版本仍需核对整库清单，增量轮清单约占总耗时 79%。大库进一步优化的重点是按分区记录变更，减少清单遍历。

### 向量检索的影响

复用 retrieval-v07 的 12 份双页英文 PDF 和 12 个代码文件，只有输入目录参与索引。排除 6 道无答案题，按前 5 个不同 PDF 页或代码文件是否包含一组完整证据计分。每路取前 20 个候选，关闭图扩展。下表衡量证据覆盖，不衡量最终回答的准确率。

| 题型 | 已提交联邦副本 FTS5 | 原生关键词 | 原生 E5 + Lance | 原生混合 | 副本混合 |
|---|---:|---:|---:|---:|---:|
| 中文问英文文档 | 0/12 | 0/12 | 8/12 | 8/12 | 8/12 |
| 英文问英文文档 | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 |
| 精确函数名 | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 |
| 同时找齐规则和代码 | 0/6 | 0/6 | 2/6 | 2/6 | 2/6 |
| 总计 | 24/42 | 24/42 | 34/42 | 34/42 | 34/42 |

Windows 与 Linux 的逐题达标结果相同，候选次序有差异。21 道留出题中，FTS5 达标 12 道，原生混合达标 17 道。副本混合直接使用中心自己的 FTS5 和 Lance 候选。副本纯向量与混合两路均达标 34/42，留出题均为 17/21。样本有意包含跨语言问题，不能据此推算团队日常查询的总体损失。

```sh
python -B scripts/evaluate-federated-recall.py --exe /path/to/kb --model /path/to/model --report target/federated-recall.json
```

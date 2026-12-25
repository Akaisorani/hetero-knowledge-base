# CPU 索引与 Windows 借用 Linux 算力

本页针对 v1.8.2 之后的开发版。发行版 v1.8.2 尚不包含这些命令及并行策略。更换程序前保留原有工作区备份。以下例子使用独立输入目录、模型目录和工作区，索引目录不能放在输入里面。

## 本机多核

普通导入和大目录分片都走新的文件读取与解析流程。目录筛选、文件身份对照、预算检查、错误顺序和发布由一个协调者负责。读取阶段并发计算文件摘要，解析阶段按输入大小限制并发。单文件超过 2 MiB、PDF、媒体等仍依次解析。压缩 Office 同时最多两份。图、关键词、向量及发布共享原先的代际规则。失败后不切换到不完整代际。

| 环境变量 | 自动选择 | 调优方式 |
| --- | --- | --- |
| `KB_SCAN_THREADS` | 取进程可用并行度，最多 128，桌面还受资源档位约束 | 正整数可压低扫描和推理预算，1 可做串行对照 |
| `KB_E5_WORKERS` | 按待编码条数、字节数、内存及 CPU 选择会话数 | 正整数覆盖自动会话目标，仍受 CPU、条数和内存限额约束；1 保留单会话 |
| `KB_ONNX_DEVICE` | 桌面按设备选择，Linux 使用 CPU | 对照测试用 `cpu`，不改桌面已保存设备 |
| `KB_E5_BATCH_SIZE` | 按序列长度和张量预算选择 | 每次推理行数，与并行会话数不同。通常不需要设置 |

E5 在去重和复用旧向量后再决定并行度。少于 192 条或总计不到 128 KiB 默认单会话。在不超过 16 个逻辑处理器的预算下，自动最多两会话。更大机器根据每 32 条和 32 KiB 估算，最多 32 会话。各会话使用独立 ONNX 模型共享只读分词器。CPU 每会话最多 4 线程，桌面节能 1、均衡 2。只有 CPU 索引走多会话，GPU、单次检索及记忆编码保留单会话。单次管理式扫描可跨分片复用会话。

96 核、128 核在大批量且内存充足时，按每会话 4 线程计算，上限分别为 24、32 个会话。每新增一个会话要求读到至少约 3 GiB 的可用内存余量，按可用量除以 3 GiB 取整。Linux 检查 MemAvailable 和可读的标准 cgroup 内存限额。无法读取可用内存时只自动保留一个会话。这是启动预算，不能替代操作系统的资源隔离。实际吞吐会受内存带宽、磁盘、模型加载和 NUMA 布局影响。没有在 96/128 核 ARM 机器上测得加速比。

在 Windows 将 Linux 内存探测和会话预算函数独立编译，只将输入文件路径重定向到合成的 proc、cgroup 目录。2048 条、2 MiB 输入下，可用 128 GiB 时模拟 96/128 核分别取 24/32 会话。v2 父组剩 15 GiB 时两者均取 6，子组剩 1 GiB 时均取 1。v1 剩 27 GiB 时均取 10，损坏的用量值返回未知。未覆盖 Linux 内核真实挂载和调度。

桌面启动的任务继续执行 Windows Job 限制。节能使用 1 个扫描线程，均衡约 30% 且不超过 8 个，性能约 55%，最低 1 个。前台操作仍可触发原有让路策略。桌面日常使用无需启用 SSH。

### Linux 服务器试跑

先准备同一版本的原生引擎及对应运行库。在空测试库用合成数据对比，可用核数超过 96 时再把 128 加进阶梯。每轮记录失败数、检索正确性、峰值和前台响应。先跑轻量扫描，再测真实 E5。不要把压测写到业务库。

~~~sh
nproc
uname -m
python3 scripts/benchmark-cpu-scan.py --exe "$HOME/heterokb/kb" \
  --threads 1 4 8 16 32 64 96 128 --size 512 --lines 192 --repeats 3 --output scan.json
python3 scripts/benchmark-cpu-e5.py --before "$HOME/old/kb" --exe "$HOME/heterokb/kb" \
  --model "$HOME/heterokb/model" --workers 1 2 4 8 16 24 32 \
  --size 1024 --repeats 3 --output e5.json
~~~

E5 基准需要 Python 3.11+、psutil、旧版和候选的可运行程序。真机上先减少档位和样本数做冒烟。扫描脚本中大于可用 CPU 的设置会被截断。Linux 包工作流的可选 `enterprise_checks` 运行合成扫描、普通和分片的企业证据检查，并保留报告。托管 ARM runner 的核数与生产服务器可能不同。

## 远端 E5

`kb ingest-ssh` 每次显式指定可信的 SSH 配置和主机别名。Windows 本机读取、筛选、解析、确定版本、复用向量和发布索引。仅待编码的文本片段送往远端执行 `kb e5-worker`。本地查询仍使用本地模型。当前入口限单次 CLI 目录导入，不接管图形界面的后台扫描、聊天文件导入、OCR 和分片任务。

**远端能看到片段的明文，短文档可能整篇进入一个片段。** 原件路径、凭据和库配置不作为协议字段发送，正文自身包含的信息仍可见。只选择企业批准处理这批资料的主机和受控 SSH 配置。远端程序有能力保留数据或伪造符合形状的向量，协议校验不能证明其诚实。此功能不自动借用已连接的共享设备，也不向远端授予库读写权限。

1. Linux 安装本开发版完整包。让非交互 SSH 会话能执行 `kb e5-worker`，使用发行目录下的启动脚本，打包脚本会指定同包的 `model`。直接运行二进制时用 `KB_E5_WORKER_MODEL` 指定绝对模型目录。也可以把 SSH 专用密钥限制到固定的启动命令。不要在标准输出打印欢迎语。
2. Windows 使用系统 OpenSSH。预先验证并登记主机公钥，准备无需交互的授权方式。配置文件应只由可信管理员或本人维护，客户端启用严格主机校验并禁用转发。示例主机和绝对路径需替换为实际值。

~~~sshconfig
Host kb-arm
    HostName compute.example.invalid
    User kbworker
    IdentityFile ~/.ssh/kbworker
    IdentitiesOnly yes
~~~

~~~powershell
$kb = (Resolve-Path target/release/kb.exe).Path
$config = (Resolve-Path "$HOME/.ssh/config").Path
$model = (Resolve-Path .local/models/multilingual-e5-small).Path
& $kb ingest-ssh $config kb-arm --root D:\kb-input --data-dir D:\kb-work --extensions md,txt,docx --model-dir $model
& $kb search "采购验收规则" --data-dir D:\kb-work --retrieval-mode hybrid
~~~

两端都需要固定的 E5 资产。建立连接时先检查协议和模型标识，之后每批最多 512 条、1 MiB 原文。回包校验请求摘要、条数、384 维、有限值和单位范数。连接超时 15 秒，单次等候上限 180 秒。如果这一代还需要编码其他来源，整次远端写入会被拒绝。先在本机对其他来源补齐索引。断网、响应错误或模型不匹配时不发布新代际，重试用相同命令，或显式改用本机 `kb ingest`。原件已经变化时旧引用仍须按版本检查。

查看工作区 `generations/gN/vector-build.json` 的 `backend`、`workers`、`encoded`、`reused`、`model_open_ms`、`encode_ms` 和 `write_ms`。`ssh-e5` 表示本次走远端，等待传输和远端计算都在用时内。没有待编码记录时不会连接。跨网的有效收益取决于文本量、网络延迟和服务器速度，小批增量可能更适合本机。

## Windows 复测记录

- [文件扫描原始数据](measurements/cpu-scan.json) 在 Windows x64、16 逻辑核上，512 份合成资料、4999 个对象，预读输入后轮换顺序建空库。三轮中位数，扫描从 1296 降到 217 ms，发现至发布完成从 3188 降到 2183 ms，进程峰值工作集约从 155 到 165 MiB。使用测试向量。优化后发布仍约需 1934 ms。
- `python -B scripts/verify-ssh-index.py $kb $model` 使用 Paramiko 临时回环服务、独立临时密钥、系统 SSH 和真实 CPU 模型。临时服务只接收固定命令，不对外监听。检验过滤、错误模型、断开、重试和代际保留。此项不代表真实跨网吞吐。
- [真实 E5 原始数据](measurements/cpu-e5-parallel.json) 使用同一台 Ryzen 7 8845H 的 16 个逻辑处理器，进程内只启用 CPU。384 份合成 Markdown，92,913 个有效词元。基线与候选三（后续仅调整编号检索和检查器）交替各建三次空库，候选自动启用两个会话。中位数如下。

| 项目 | v1.8.2 基线 | 本轮候选 |
| --- | ---: | ---: |
| CLI 全过程，含启动、解析和发布 | 15.420 s | 12.612 s |
| 模型打开 | 1.212 s | 1.909 s |
| 编码 | 12.696 s | 8.947 s |
| 向量写入 | 17 ms | 19 ms |
| 每 50 ms 采样的进程峰值工作集 | 769 MiB | 1530 MiB |

同题纯向量检索前五个文件及顺序相同。完整建库耗时缩短 18.2%，编码耗时缩短 29.5%，本次样本的内存开销约翻倍。内存不足或任务较小时可设置 `KB_E5_WORKERS=1` 保留文件并行。两组测试负载、向量模型和测量范围不同，不叠加百分比。尚未覆盖真实业务目录、长时间运行、跨机网络、GPU 回归和 96/128 核 ARM。

~~~powershell
python -B scripts/benchmark-cpu-scan.py --before $old --exe $kb --size 512 --lines 192 --threads 1 0 --repeats 3 --output .local/scan.json
python -B scripts/benchmark-cpu-e5.py --before $old --exe $kb --model $model --size 384 --repeats 3 --output .local/cpu-e5.json
~~~

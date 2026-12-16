# 本地解析的资源边界与自定义格式

在 Windows 开发版「数据源 → 添加目录」使用「自动分析未知格式」或「仅索引元数据」。扫描结果展示受控读写量、只读映射文件数、主动限速等待和 Windows 记录的进程组峰值提交量。这里的限制覆盖生成清单和摘录的步骤。后续文本嵌入、普通文档、OCR、影音解析、查询和快照另行运行，部分任务共享桌面 CPU 调度。

## 均衡模式单个任务的默认资源预算

完整的三档参数、前台让行与检索进程的自动回收见[桌面资源调度](desktop-priority.md)。

| 对象 | 默认值 | 到达边界后的行为 |
| --- | --- | --- |
| Windows 桌面解析任务 | 进程组共 512 MiB 提交量、15% CPU、最多 4 个进程、600 秒 | 系统对 CPU 节流，超限分配或启动失败。超时或关闭桌面会终止任务组。无法建立限制时停止启动 |
| 本地读写 | 每秒 8 MiB、256 次受控操作、2,048 个目录项 | 按单调时钟主动等待，允许约 32 毫秒短突发。枚举逐项处理，深度最多 96 |
| 未知格式 | 每文件前 64 KiB，每轮 16 MiB | 大文件仅保留完整记录。预算耗尽的新文件先登记属性，复扫时重试 |
| HDF5 结构 | 每文件最多 1 MiB、2,048 次读取调用，每轮最多申请读取 64 MiB | 使用只读接口直接填入调用方缓冲区，无法解析时只记文件属性 |
| 来源清单 | 10,000 条，每条 32 KiB，正文总计 32 MiB，状态清单 8 MiB | 达到容量上限时停止生成并提示缩小目录。按格式汇总的文件可共用一条 |
| 本地 Wasm 扩展 | 模块最多 32 KiB，单实例线性内存 128 KiB，每次 20 万 fuel | 超限、陷阱、校验失败或没有可用片段时降级为元数据，下次重试 |

桌面在发送来源路径前为进程绑定 [Windows 作业内存限制](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_extended_limit_information)和 [CPU 配额](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_cpu_rate_control_information)，并把常用计算线程池设为单线程。组件另向系统请求[后台资源调度](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-setpriorityclass)。命令行直接运行 Python 或组件不会建立桌面的作业限制。

受控读写包括样本、结构读取、扩展、缓存、卡片与状态清单等显式读写，文件替换也计次数。目录项单独计数。系统缓存、分页、文件属性、系统预读、启动库加载与文件系统内部操作会影响实际磁盘负载。机械盘、网络共享或高延迟设备仍可能出现等待。不同实例不会共享同一份速率预算。

## 只读与隔离

- 原件使用只读句柄，检查文件标识及大小，按属性版本检测变化。Windows 对达到 64 KiB 的通用样本优先使用[只读映射](https://docs.python.org/3/library/mmap.html)，映射失败、小文件和其他平台走限长读取。打开大文件无需复制整个文件，解码、摘录会分配有界内存。Wasm 运行前从样本直接复制一次到隔离内存。
- [内置 Agent 的生成程序](format-discovery.md)继续走受限表达式解释器。用户可另外部署固定哈希的 [Wasmtime](https://docs.wasmtime.dev/security.html) 模块。每次调用新建实例，仅提供样本。拒绝全部导入，不提供 WASI、网络、路径、环境、文件句柄或系统命令。运行时的 fuel 约束执行，编译仍受模块尺寸、桌面进程组限制和超时约束。
- 宿主从原样本取出通过校验的字节区间，模块不能直接提供索引正文。摘录内容仍可能不相关、敏感或带有误导性文字。只索引可信来源，按项目管理分享权限。
- 受信任的桌面组件、HDF5 原生库和模型规划器仍以用户身份运行。Windows 作业控制资源与生命周期，不提供完整文件系统隔离。插件只处理内存样本。组件需要写入独立清单目录，启用模型时可请求配置的服务。

## 演示一个自定义二进制文件

[示例模块](../examples/parsers/label.wat)识别开头四字节 KBL1，按后两字节的小端长度提取 UTF-8 标签。下面的示例需要安装 wasmtime==51.0.0，在仓库根目录用 Python 执行。示例只在新建临时目录中创建独立注册表和合成文件。

```python
import hashlib, json, pathlib, tempfile, wasmtime

base = pathlib.Path(tempfile.mkdtemp())
plugins, source = base / "parsers", base / "input"
plugins.mkdir()
source.mkdir()
raw = wasmtime.wat2wasm(pathlib.Path("examples/parsers/label.wat").read_text())
sha = hashlib.sha256(raw).hexdigest()
(plugins / (sha + ".wasm")).write_bytes(raw)
(plugins / "registry.json").write_text(json.dumps({"kblabel": sha}))
(source / "example.kblabel").write_bytes(b"KBL1\x05\x00ORBIT\xff")
print(base)
```

将 BASE 替换为输出的目录。运行以下命令，检查返回的 directory 中是否有「字节 [6,11) · ORBIT」。

```powershell
python integrations/s3/metadata_catalog.py --discover --root "BASE/input" --output "BASE/output" --parser-dir "BASE/parsers"
```

桌面使用应用数据目录内的 parsers 子目录，与 catalogs 同级。仅在明确需要时放入模块文件并合并 registry.json 条目，键为小写扩展名，值为 64 位小写 SHA-256，最多 32 项。每个模块按摘要命名。不从数据源自动安装。原生格式、受保护的文件和专有结构读取器仍优先。更改或移除注册项后复扫，旧的摘录会重新生成。应用信任本机维护的注册表，哈希用于校验内容，不能证明发布者身份。

模块导出两页的 memory 和 parse(i32) -> i32。输入在偏移 0，参数为有效字节数。返回 1 至 64 个区间，偏移 65536 开始存放小端 u32 起点与 u32 字节数。区间按字节递增、互不重叠，每段 1 至 512 字节，可打印 UTF-8。含位置的输出最多 8 KiB。

## 复测

用已打包的桌面运行时和装有 psutil、wasmtime 的测试环境执行 `python -B scripts/verify-parser-resources.py`。使用支持稀疏文件的临时目录。测试先验证小空洞的实际分配量，再扩展逻辑大小。另在 apps/desktop 下运行 `cargo test --release parser_job_limits` 验证系统配额。桌面端到端测试见[格式发现](format-discovery.md)。

[本地测量记录](measurements/parser-resources.json)使用独立启动的打包组件，记录工作集峰值、采样 CPU 时间、耗时和受控读写。前台探针为另一个进程计算 1 MiB 内存数据的 SHA-256，用于观察干扰，无法替代真实 GUI 响应或磁盘压力测量。桌面显示的进程组提交量与单进程工作集口径不同。

本轮合成数据包括 160 个 64 KiB 的未知文本文件、512 个只登记属性的同类文件。空闲与扫描阶段均在两次探针之间等待 20 毫秒。

| 阶段 | 组件用时，含启动 | 原文采样 | 复用记录 | 组件峰值工作集 | 前台探针 P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 空闲 | — | — | — | — | 0.819 ms |
| 首扫 | 4.078 秒 | 10 MiB | 0 | 48.25 MiB | 0.828 ms |
| 无变更复扫 | 0.952 秒 | 0 | 161 | 48.18 MiB | 0.811 ms |
| 改动一个文件 | 0.958 秒 | 16 字节 | 160 | 48.29 MiB | 0.809 ms |

复扫仍需枚举并校验卡片，受控读写量约 726 KiB。独立限速测试分别请求半秒的字节、操作和目录项配额，耗时 469、468、468 毫秒，符合短突发设计。以上只覆盖一次本机运行。

二进制测试含一个逻辑 1 TiB、实际分配不足 1 MiB 的稀疏文件，验证只读映射、首尾抽样及文件标识、大小与修改时间。两个合法模块的原文区间均正确，模块改写内部副本也无法篡改摘录。死循环、越界、陷阱、摘要不符、扩容、导入和初始内存超限均未产出正文。撤掉注册表并复扫后旧摘录消失。

运行桌面测试时将 KB_WASM_PYTHON 指向装有 wasmtime 的 Python 可执行文件，即可在独立应用目录编译示例并核验桌面扫描、检索和引用回读。本轮桌面示例的进程组峰值提交量显示为 37 MiB，合成文件逐字节保持一致。

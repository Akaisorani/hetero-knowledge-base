# Android 0.6.0 语音基线

2026-12-22 · Android 15 API 35 x86_64 模拟器 · Ryzen 7 8845H · RTX 4060 Laptop 8 GB · sas207。[机器可读结果](tests/baseline-06.json)记录安装包散列、样本分母和各项编辑数。结果只适用于本次测试，不作为全场或商用服务的精度承诺。所有错误率越低越好。

## 会议回归

英语精转、GPU 疑难段复核、DeepSeek 校对，无手填词表，不开远场和快问快答。17 段来自 6 份原声，沿用 0.5 的近似人工参考稿和术语，反复试验过的开发样本。分段 WER 沿用 [meeting_score.py](tests/meeting_score.py)。0.5 引自上轮存档。两版均为端到端方案，模型、校对、触发和候选选择都有影响。

| 录音 | 参考词 | 0.5 错词 | 0.6 手机初稿 | 0.6 最终错词 | 最终 WER | 术语命中变化 |
|---|---:|---:|---:|---:|---:|---:|
| VLDB 圆桌 | 325 | 43 | 48 | 40 | 12.3% | 22 → 23 / 25 |
| VLDB 三场报告 | 148 | 31 | 36 | 21 | 14.2% | 8 → 11 / 15 |
| VLDB 重混响报告 | 85 | 34 | 36 | 15 | 17.6% | 9 → 15 / 17 |
| ICDE 报告 | 152 | 19 | 22 | 19 | 12.5% | 15 → 15 / 19 |
| 全部 | 710 | 127 | 142 | 95 | 13.4% | 54 → 64 / 76 |

26 个窗口中 17 个触发并全部返回 GPU 结果，共 232.928 秒音频，PCM 约 7.45 MB，另有 Base64 和协议开销。模拟器任务计时合计 111.901 秒，不含选文件和预加载 GPU。变更 12 个窗口。前一轮为 100 处编辑，16 个复核窗口。新增字母数字混写触发后，Ruby on Rails 在第三场恢复。远场的 LSM tree、SST files 已出现，但仍存在漏词、重复词、数字与缩写混淆。校对模型可能随时间变化。

同一批手机切出的窗口全部送到本机 GPU 单独解码，不调用校对。无提示 123 处编辑，滚动领域术语 100 处，加 WPE 后 98 处。WPE 改善了最差报告，圆桌和三场报告各多错一个词，保持可选。把上一句原文追加进提示使圆桌从 54 处升到 95 处，未采用。普通话不自动整段换成 GPU 候选。

## 外部语料对照

固定 [AMI 单麦及头戴](https://huggingface.co/datasets/edinburghcstr/ami)、[LibriSpeech test-other](https://www.openslr.org/12/) 和 [FLEURS 普通话](https://huggingface.co/datasets/google/fleurs) 的 test 数据。每组保留 1 到 23 秒的录音，按带固定前缀的 ID 哈希排序选取 128 条。AMI 使用第一个测试分片的同一批发言，IHM 和 SDM 逐句配对。测试分片和哈希见 [speech_benchmark.py](tests/speech_benchmark.py)。不含人工热词、参考文本提示和 DeepSeek。三个解码器均在电脑上跑。手机列使用同一 ONNX 模型和预加重，CPU 列使用服务器同款模型，GPU 批量 8。没有把电脑用时当成手机或小服务器的延迟。

| 语料 | 分母 | 手机模型 | Qwen3 0.6B INT8 | Qwen3 1.7B BF16 |
|---|---:|---:|---:|---:|
| AMI 远场 WER | 1187 词 | 40.10% | 43.30% | 39.26% |
| AMI 头戴 WER | 1187 词 | 14.49% | 16.51% | 12.97% |
| LibriSpeech WER | 2272 词 | 4.01% | 6.16% | 3.96% |
| FLEURS CER | 4908 字符 | 7.27% | 7.29% | 7.40% |

合计 3162.79 秒声音，含近讲与远场成对计时。逐条算编辑距离再汇总。NFKC、大小写折叠、去撇号，英文保留字母数字词，中文计字母数字字符，未做数字展开和繁简转换。小样本和自定义归一化不能直接与官方全量排行榜相比。通用语料中 GPU 和手机模型在部分组仅相差几处编辑，不能据此断言胜负。

再取 AMI 远场、FLEURS 各自排序第 129 至 152 条录音，未用于调参。ID 不重叠，有重复用语和同场次讲话人。每组前后与相邻样本间加两秒静音，模拟器导入整份文件。直接串联全稿计分，漏段也计错。英语精转和五语自动均开 GPU 与文字校对。英语 24 条共 266 词，初稿 99 处、最终 95 处，37.22% → 35.71%，22 个窗口中 18 个复核。普通话 24 条共 797 字符，61 → 57 处，7.65% → 7.15%，38 个窗口中 2 个复核。每组只少 4 处编辑，提升有限。重启工作站并关闭文字校对，英语复测仍为 95 处，不能将本组改善归功于文字校对。

## 讲话人分离

使用 [AMI SDM 连续录音及时间标注](https://huggingface.co/datasets/diarizers-community/ami)，首个 test 分片每场固定 60 至 240 秒，合计 18 分钟。标准英语精转对比「多人快问快答」，不联网。按 [meeting_der.py](tests/meeting_der.py) 对全场匿名编号做一次最优一对一映射，不排除重叠，不给边界宽限，时间步长 1 毫秒。未分配统一作为一个匿名组。DER 为漏检、误报和认错人时长合计除以标注讲话总时长。

| 场次 | 标准 DER | 快问快答 DER |
|---|---:|---:|
| ES2004b | 32.78% | 23.34% |
| IS1009a | 44.08% | 18.71% |
| TS3003a | 23.94% | 25.32% |
| EN2002b | 49.30% | 49.78% |
| ES2004c | 28.75% | 24.84% |
| TS3003b | 14.84% | 27.16% |
| 按讲话时长加权 | 31.8% | 28.6% |

前四场用于观察误差与调整。最后两场额外验证，合计 21.0% → 26.1%，出现退化。六场误报 14.2% → 5.8%，漏检 9.6% → 13.5%，认错人 7.9% → 9.2%。因此保留标准默认，快问快答仅在停顿较多、希望减少整段空白时选用。EN2002b 有大量重叠，单个时间点只能给一个编号，无法还原同时发言的每个人。分组编号不能当作真实身份。

## 复测

先按 [Android 构建](README.md) 和 [GPU 部署](cloud/README.md) 准备模型。主机评测脚本使用 Python 3.13、numpy、soundfile、scipy、pyarrow、sherpa-onnx 2.0.4。用独立临时目录，清单中的模型根目录下放五语模型和 tokens.txt、Parakeet INT8 解压目录、quality 下的 0.6B 解压目录。公开语料按各自许可使用，不随安装包分发。

~~~powershell
$root = (Resolve-Path .).Path
$tests = "$root/apps/android/tests"
$models = "$root/.local/asr08"
$bench = "$tests/speech_benchmark.py"
Set-Location "$models/gpu"
python -B $bench prepare
python -B $bench phone $models
python -B $bench cpu $models
./run/Scripts/python.exe -B $bench gpu qwen
python -B $bench score phone cpu gpu
curl.exe -fLsS -o diar.pq https://huggingface.co/datasets/diarizers-community/ami/resolve/8cdaae2eaf968f3b000b6eb1204ab9b8db006ed0/sdm/test-00000-of-00003.parquet
python -B "$tests/meeting_der.py" prepare diar.pq inputs
~~~

模拟器只推送 inputs 中的 WAV，参考留主机。用独立测试包，文件须在系统选择器首屏。输出使用新文件名。登录前运行分离测试，去掉 --dialogue 可测标准模式。

~~~powershell
adb push inputs/ES2004b.wav /sdcard/Download/
python -B "$tests/meetings.py" ES2004b.wav --conference --dialogue --output turns-new.json
python -B "$tests/meeting_der.py" ES2004b.turns turns-new.json
~~~

以下命令会发送公开测试音频并产生文字校对费用。仅在已接入隔离服务器且获授权的测试包使用。普通话将 mobile-en 换为 mobile-zh 并去掉 --conference。

~~~powershell
adb push inputs/mobile-en.wav /sdcard/Download/
python -B "$tests/meetings.py" mobile-en.wav --conference --operator-gpu --deepseek --output en-new.json
python -B $bench mobile mobile-en en-new.json
~~~


# 06B 可选的语音复核服务

运行在 Linux 同机，独立于知识库存储和检索。云端服务需使用本版 integrations/link/cloud_host.py。手机通过原有 TLS 固定身份中继发送 review_speech_clip。仅接受有效个人库设备令牌和显式 review-clip-v1 标记。16 kHz 单声道 PCM16 小端以 URL 安全 Base64 编码，单段 1 至 23 秒。单路复核，忙碌或服务不存在时返回 503。模型在私有 Unix 套接字后运行，没有公网端口，不写录音或候选文件。服务端仍能接触原始数据。只有额外传 deepseek-speech-v1 才允许发候选文字与术语给 DeepSeek。不会把音频传给 DeepSeek。用户另行选择入库才走原来的写入流程。

## 部署

Ubuntu 24.04 x86_64，Python 3.12，先部署 06B 并建立 heterokb 服务用户。本目录的服务单元按以下位置安装。生产替换之前先验证隔离实例并备份服务端代码和状态。不要将测试身份或参考文本导入正式库。

```sh
install -d /opt/hkb-asr08
install -m 0644 speech_worker.py acoustics.py /opt/hkb-asr08/
install -m 0644 heterokb-speech.service /etc/systemd/system/
cd /opt/hkb-asr08
python3 -m pip install --target lib sherpa-onnx==2.0.4 numpy==2.2.6
curl -fL -o model.tar.bz2 https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2
echo '393f8a14e2f5fb96746aaab342997a40641001fbd5bf9592a080a8329178ee96  model.tar.bz2' | sha256sum -c - && tar --no-same-owner -xjf model.tar.bz2
systemctl daemon-reload
systemctl enable --now heterokb-speech
```

服务上限约 2.1 GiB，CPU 配额为 1.6 核，允许使用系统交换空间。首次请求才加载模型。空闲两分钟后通过进程重启释放原生模型内存。小服务器同时运行向量检索和语音模型时可能有内存压力。需要停用时只停 heterokb-speech 即可，旧手机和普通问答不依赖它。

## 技术依据和复测

- [讯飞听见](https://www.iflyrec.com/helpCenter_features_xftj/helpCenter_features_xftj.html)公开了领域、热词和讲话人设置。[Google Speech-to-Text](https://docs.cloud.google.com/speech-to-text/docs/adaptation-model)说明了词组适配与误触发风险。[Google 两遍识别研究](https://research.google/pubs/two-pass-end-to-end-speech-recognition/)提供了低延迟初稿与再次识别的设计思路。[Google 翻译](https://blog.google/products-and-platforms/products/translate/google-translate-ios-android-upgrades/)公开了 Android 后台长会话交互。以上均为设计参考，没有接入这些付费识别服务，也不推断其未公开的内部实现。
- 实际解码器使用 [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) 的 sherpa-onnx INT8 版本。远场开关采用单通道 [WPE](https://github.com/fgnt/nara_wpe) 思路，32 ms 窗、8 ms 步长、32 ms 延迟、10 阶、两轮加权预测、混回部分原声。只在复核时运行，默认关闭。
- 从仓库根目录运行 `python -B -m unittest discover -s apps/android/cloud` 和 `python -B -m unittest discover -s integrations/link`。前者需要 NumPy。Java 领域回归用 JDK 17 编译 `apps/android/src/Domain.java` 与 `apps/android/tests/DomainTest.java` 到同一临时目录，开启 -ea 运行 com.heterokb.mobile.DomainTest。Android 计分命令见上级说明。用隔离服务逐项比较无复核、只复核、复核加校对，保持输入不变，参考文本只给主机计分器。
## 可选的电脑 GPU

0.6.0 增加 operator-gpu-v1。仅当已授权的个人设备显式传入此标记，服务器才尝试 /run/hkb-gpu/gpu.sock，默认仍使用本机 CPU。电脑主动发起 SSH 会话，不开放公网端口。转发内容只有 PCM、词表、远场开关和是否强制英语。GPU 回复超时或解码失败后尝试 CPU，仍受原有 41 秒总预算限制。SSH 断开后桥退出，晚到的回复不会传给下一请求。若电脑与服务器分属不同运营方，请先核实该电脑的信任范围。所有已授权并开启此项的个人用户共用相同的工作站。

Linux 上将 gpu_bridge.py 安装为 /opt/hkb-asr08/gpu_bridge.py，属主 root，权限 0644。用 tmpfiles 在重启时重建套接字目录。更新 06B 的 cloud_host.py 并重启 heterokb-cloud。单独的 CPU 服务无需重启。

~~~sh
install -m 0644 gpu_bridge.py /opt/hkb-asr08/
echo 'd /run/hkb-gpu 0700 heterokb heterokb -' > /etc/tmpfiles.d/heterokb-gpu.conf
systemd-tmpfiles --create /etc/tmpfiles.d/heterokb-gpu.conf
~~~

Windows 电脑在仓库根目录运行下列命令。已安装的机器只需最后一行。依赖 Python 3.13、NVIDIA CUDA 12.8 兼容驱动、可用的 SSH 别名和已验证的主机指纹。示例沿用现有管理连接，远端实际桥进程以 heterokb 身份运行。脚本不保存凭据。终端出现 GPU ready 后才开始接收任务，Ctrl+C 结束。不会设置电脑开机自启。运行时占用约 5 GB 显存，关闭后释放。

~~~powershell
./apps/android/cloud/start-gpu.ps1 -Install -VerifyOnly
./apps/android/cloud/start-gpu.ps1 -Server sas207
~~~

脚本在被 Git 忽略的 .local/asr08/gpu 下安装和验证 [Qwen3-ASR 1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/tree/7278e1e70fe206f11671096ffdd38061171dd6e5)，BF16、单路、最多 180 个生成 token。固定文件散列见 gpu-model.sha256。部署只用本地 Transformers 后端。GPU 服务不对外开放 HTTP 或 UI，不需要 vLLM。回退时先关电脑工作进程，保留 CPU 服务。恢复 06B 代码时请使用上线前的代码备份，避免覆盖在线数据库。

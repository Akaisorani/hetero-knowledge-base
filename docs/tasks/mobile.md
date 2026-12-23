# 08　手机 APP

Android 0.8.0（versionCode 12）随桌面 v1.5.0 发布。[使用与构建](../../apps/android/README.md) · [更新](../../apps/android/updates/README.md) · [06B 连接](remote.md)

**下一步用不同运营商的真机复测两源直连、弱网续传和安装权限。** 模拟器直连仍有 DNS、TLS 问题。手机资料与语音使用各自的冻结样本。

## 更新与连接

- [发布约定](../updates.md) 规定 Android 使用独立清单和原签名，递增 versionCode。自动模式优先 sas207，支持 GitHub 回退与手动选源。0.7.2 及更早版本需手动覆盖，0.7.3 是过渡试验版。服务版本和协议分别显示，旧主机缺字段、协议冲突和网络错误分别验证。
- Android 15 模拟器从 0.7.4 发现并安装 0.8.0，安装后哈希吻合。默认 DNS 解析失败，指定 DNS 后 TLS 中断，临时 SSH 转发至同一服务器后通过，保留证书和 APK 校验。Windows 直连下载通过。真机直连、系统拒绝安装及断网恢复待验。

## 检索、引用与记忆

- [03](retrieval.md) 与 08 分工。聊天通过 `phoneCall("recall")` 查本机带密钥的词项倒排索引。组合模式单列本机证据，云端回答只使用远端证据。把白鹭会议地点仅存本机、时间仅存云端，三种范围分别验证。断开远端应明确提示并保留本机结果。已确认上传的个人库副本只显示一次。
- 引用先显示片段，异步回读按服务器、设备、对象版本隔离。模拟回答「第一部分【资料 ２】，第二部分[1」应按序绑定，缺号不补造。延迟 500 ms 连点两条时，最后仍显示第 2 条。
- [05](memory.md) 与 08 分工。个人库检索在回答前按 `phoneCall("versions")` 过滤已确认替换的旧版，问历史才保留多版。日历取消要查 Events 显式状态，不能从 Instances 缺失推断。更改、取消后问历史应有三版。异机、迟到写入、清空本机与旧版无关联待测。

## 采集与转写

- [手机资料](../../apps/android/phone-sources.md) 与 [0.7 冻结样本](../../apps/android/tests/baseline-07.json) 用于回归。关注逐项授权、撤回、来源筛选和滚动时未保存的设置。正文分类只加标题前缀，个人写入走私有 `memory.put`。
- [语音基线](../../apps/android/speech-baseline.md) 记录模型和误差。听写停止前不改草稿，不自动发送，切后台或取消丢弃本次听写。随身采集保留加密全文，重点筛选与自动写入独立。续录沿用原记录 ID、序号和时间偏移，旧数据缺失云端选项时仅本机。匿名分组中心不落盘。
- 模拟器连续注入偶发第二段零电平，在构建结束后用连续 gRPC 流独立复测。用新房间和独立标注测重混响、短插话和重叠讲话。ARM 真机锁屏、来电、温升、电量与长时间稳定性待验。已反复使用的课程样本不再作盲测。

## 验收

从 `apps/android` 运行。发布时三组 Python 测试分别通过 6、2、2 项。模拟器按使用与构建说明准备隔离服务、合成输入和模型，按改动选跑 `tests/navigation.py`、`tests/live_capture.py` 或 `tests/phone_motion.py`。引用及本机词项用 Node 离线复测。

```powershell
python -B -m unittest discover -s tests
python -B -m unittest discover -s cloud
python -B -m unittest discover -s updates
node tests/evidence.test.js
node tests/terms.test.js
```

# 08　手机 APP

Android 0.8.5（versionCode 18）在 v1.7.0 沿用原签名包，包含 0.8.4 的全部拍照与图片检索改动。13 留给本地试用包 0.9.0。[使用与构建](../../apps/android/README.md) · [更新](../../apps/android/updates/README.md) · [06B 连接](remote.md)

**下一步用真机复测密集柜架、倾斜书脊与会议投屏，以及不同运营商的两源直连、弱网续传和安装权限。** 模拟器直连仍有 DNS、TLS 问题。手机资料与语音使用各自的冻结样本。

## 更新与连接

独立构建默认 ARM64，模拟器用 `--abi x86_64`，共享更新用 `--abi universal`。两个架构使用同一清单，单架构包不能覆盖共同更新入口。

- 0.8.5 恢复下拉菜单，更新状态只替换结果区域。Android 15 只读模拟器确认自动回退、切换 sas207 与 GitHub、重启记忆。自动下载遇 TLS 错误后仅尝试另一源，文件仍须匹配原清单和应用签名。
- 开发版 APK 和模型下载共用 PartialDownload。206 核对范围，200 忽略续传请求时跳过重复前缀，二次断网不截短已有进度。下载前和每追加 4 MiB 检查剩余容量，预留 10 MB，安装包低盘可释放空间后再试。仅完整校验后生效。JDK 17 编译 Android 35 全部源码通过。单测用 `javac --release 8 -d target/android/partial-download-tests apps/android/src/PartialDownload.java apps/android/tests/PartialDownloadTest.java` 和 `java -cp target/android/partial-download-tests com.heterokb.mobile.PartialDownloadTest`，另跑 `node apps/android/tests/updates.test.js`。覆盖断线、暂停、错范围与低盘，未更新已发布 APK。

- 0.8.2 原签名，67,045,424 字节，SHA-256 为 `2c4142c74c8f23a33952f91b66f14c95c91efbb676fa5d71c747ceee1d8407e5`。两源清单、整包回下载及 GitHub 校验表吻合，sas207 的公钥和 Range 206 通过。0.8.1（14）只发过 sas207。
- 0.8.0 复现点选 sas207 后仍勾选自动。0.8.2 用三个按钮代替系统下拉框，回前台才自动检查，检查中切源按最后一次选择生效。自动回退到旧 GitHub 清单时不再报全局最新。Android 15 只读模拟器复测切源、重启记忆和回退提示。用临时 HTTPS 隧道保留客户端 TLS 和安装校验，0.8.0 回退到 GitHub 后直接安装 0.8.2，安装后哈希吻合。模拟器直连 sas207 仍不稳定。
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

## 随手拍

- 首页相机 → 以图搜图，「＋」→ 添加照片记录。普通包与隔离测试包均按需在线下载。搜图单独下载 DINOv2-small INT8（24,451,943 字节），自动备注四个模型独立下载。查询图仅驻留内存，关闭时按草稿 ID 取消。检索仅限本机随手拍。
- ImageEncoder → ImageFeatures（384 维整图和 4×4 局部向量，按行量化共 6528 字节）。PhoneStore.visual 按版本加密，随照片删除。视觉线程保存后异步建索引，首次搜索补缺。相似度为整图余弦 65% 与每个查询区域最佳局部匹配平均值 35%，0.38 以下不展示，最多 12 条。未做身份判断。换模型或预处理时递增 ImageFeatures.VERSION。
- Android 15 隔离包在线获取五个视觉模型，系统相机搜空库未新增记录，断网重启后查不同角度、补索引、查备注、删除和清空。空测试库可用 `python -B tests/visual.py --item <物品图> --other <干扰图> --query <同物品另一视角>`。只推送三张输入图。主机 JDK 编译 src/ImageFeatures.java 和 tests/ImageFeaturesTest.java，开启断言运行。[COIL-20](https://www1.cs.columbia.edu/CAVE/software/softlib/coil-20.php) 以每个物品 0° 为库，转 30°、60°、90°、180° 后分别 20、20、14、20 个排首位。背景单一，未覆盖实际杂乱柜架和同款物品。

- [操作与模型](../../apps/android/README.md#随手拍)。系统相机临时授权或单选图片 → PhotoCapture → SegFormer 场景区域、YOLOv8n 实例轮廓、PhoneOcr 文字 → 唯一可编辑备注。只在检测到的柜架内判隔板，未知位置不补画面方位。来源 `snap` 不加入后台扫描。JPEG 单独加密，`phoneCall("recall")` 只返回片段，详情按 ID 读图。文字手动上传通过 `MeetingStore.writeVerified` 写私有记忆。相册 OCR 与随手拍 OCR 的启用范围隔离。
- Android 15 隔离包验证先写后填、清空和修改、沙发与遥控器的关系、横竖排文字、检索、回看和单删。四格排版图有长边缘但不是柜架，不能生成层格。店面截图仅在离线模拟器截取照片区域复测，店名和数字正确，末尾拉丁字母未能确认，还有店内英文残片。仅用于诊断，不作盲测。待测多柜、遮挡、实拍小字、ARM 资源和独立 06B 服务文字回读。勿把家庭照片或预期导入验收服务。
- 单测用 JDK 编译 `src/Shelf.java src/PhotoScene.java tests/ShelfTest.java`，运行 `java -ea com.heterokb.mobile.ShelfTest`。在空白模拟器安装 `--test` 包并下载自动备注模型，仅把两张输入图放到系统选择器下载目录的可见位置。运行 `python -B tests/photos.py --objects <物品图文件名> --label <预期物品> --relation <场景关系> --text <排版图文件名> --word <横排词> --vertical <旋转词>`，预期只在主机提供。

## 验收

从 `apps/android` 运行。发布时三组 Python 测试分别通过 6、2、2 项。模拟器按使用与构建说明准备隔离服务、合成输入和模型，按改动选跑 `tests/navigation.py`、`tests/live_capture.py` 或 `tests/phone_motion.py`。引用及本机词项用 Node 离线复测。

```powershell
python -B -m unittest discover -s tests
python -B -m unittest discover -s cloud
python -B -m unittest discover -s updates
node tests/photos.test.js
node tests/updates.test.js
node tests/evidence.test.js
node tests/terms.test.js
```

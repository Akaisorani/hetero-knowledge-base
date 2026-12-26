# Android 更新发布

sas207 的 heterokb-updates.service 在 TCP 443 单独提供只读 HTTPS 服务，不经过知识库中继或占用其流量配额。手机接口为 /android/current.json 和当前清单内的 /android/<sha256>.apk，支持 Range。另有[桌面更新接口](../../../docs/updates.md)。手机连接 sas207 时固定校验独立 TLS 公钥。这里使用自签名证书，下载通道供客户端使用。首次分发使用本地已签名 APK。GitHub Release 同步上传相同的 APK 和 current.json，文件名分别固定为 heterokb-android.apk 和 android.json。

## 发布

1. 提高 AndroidManifest.xml 的 versionCode 和 versionName，沿用现有私钥。手机单独安装用默认 ARM64 包。两个架构的旧客户端共用同一更新地址，发布前运行 `python -B apps/android/build.py --abi universal` 并验收双架构包。保留原版本用于回归。
2. 在仓库根执行下列命令。需要构建所用 JAVA_HOME、ANDROID_BUILD_TOOLS、Python 3.11+ 及 sas207 的 SSH 发布权限。检查输出包名、版本、散列。发布脚本只接受常规包和指定签名，拒绝相同或更低版本。每次只运行一个发布任务。

```powershell
python -B apps/android/updates/publish.py target/android/HeteroKB-universal.apk --notes "本次更新内容"
python -B apps/android/updates/publish.py target/android/HeteroKB-universal.apk --notes "本次更新内容" --publish
```

3. 脚本上传到 /opt/heterokb-updates/releases，远端验 SHA-256 后原子替换 current.json，再删除已被替换且未被 paused-*.json 引用的旧 APK。回归用原版留在构建机。按[发布维护](../../../docs/updates.md#发布维护)复查磁盘空间。无需重启。已安装设备可从「应用更新」重新检查。发现回归时用更高版本号重新签发修复版本。

## 维护

- 程序和服务文件分别为 /opt/heterokb-updates/server.py 和 /etc/systemd/system/heterokb-updates.service。复用现有 /opt/heterokb-venv 和 aiohttp。变更单元后执行 systemctl daemon-reload 与 systemctl restart heterokb-updates。不要重启知识库服务。
- 保持 /var/lib/heterokb-updates/identity/identity.pem 私有并在服务器迁移时保留。初始化使用现有 setup_link.identity 生成，服务公钥指纹必须与 Updates.ROUTE 一致。换公钥会使已安装客户端失去更新能力。APK 签名私钥只留在构建机。测试包和调试页面不能发布。
- 运行 python -B -m unittest discover -s apps/android/updates，覆盖空清单、指定包、续传、越界、拒绝写入及其他路径。隔离模拟器使用带相同更新器、同签名且版号较低的试验包验证更新。旧 0.7.2 没有此入口。

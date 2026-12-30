# 内部插件市场

插件市场使用一个长期稳定的目录地址。维护者把插件 ZIP 放在受控的 HTTPS 服务上，更新默认分支的 `catalog.json`。使用者在桌面「插件市场」粘贴这个 JSON 的原始文件地址，点击「搜索」。搜索成功后桌面保留地址，重新搜索可检查更新。没有后台自动安装。

## 手动发布

1. 按[插件协议](plugin-platform-quickstart.md)构建并测试 ZIP。根目录应有 `plugin.json`、入口程序及必要文件。每一版只构建一次。Windows 可用 `Get-FileHash -Algorithm SHA256 .\plugin.zip` 计算校验值，写入目录时转换为小写。
2. 在内部仓库选择对应提交，新建标签和 Release，上传测试过的插件 ZIP。使用插件 ID 作为标签前缀以区分多个插件。若平台只提供标签，可将 ZIP 放在内部制品库。
3. 复制版本固定、能直接下载 ZIP 的 HTTPS 地址，在默认分支的 `catalog.json` 中追加记录。发布前用 HKB 在干净的环境验证目录和下载。保护目录和制品的写权限。SHA-256 校验的可信度取决于目录本身。
4. 分享默认分支下 `catalog.json` 的 Raw 链接。固定提交的 Raw 链接只会看到该提交中的版本。只提供仓库首页、发行说明或 ZIP 地址无法搜索。
5. 下次升级时提高插件的 `release`，用新标签和文件名重复上述步骤。目录中同一 ID、版本、平台只能出现一次。已安装版本拒绝就地替换不同摘要的包。

以下是结构示例，地址和摘要需要换成真实值。

```json
{
  "version": 1,
  "releases": [
    {
      "id": "demo.login",
      "name": "Demo login",
      "release": "1.0.0",
      "platform": "windows-x86_64",
      "requires_host": ">=1.7.1, <2.0.0",
      "repository": "team/plugins",
      "tag": "demo.login-v1.0.0",
      "asset": "demo.login-1.0.0.zip",
      "download_url": "https://packages.example.org/demo.login/1.0.0/demo.login-1.0.0.zip",
      "sha256": "0000000000000000000000000000000000000000000000000000000000000000"
    }
  ]
}
```

## 下载和权限

- 有 `download_url` 时，HKB 直接 GET 文件。可写 HTTPS 绝对地址或相对于目录 JSON 的路径，如 `dist/demo.login-1.0.0.zip`。相对路径的末段须等于 `asset`，只使用安全的文件名组件。也可以将本机目录 JSON 和相对路径下的附件一起离线分发。远端目录不能引用本机文件。
- 省略 `download_url` 时，使用 GitHub API，按 `owner/repository`、标签和附件名定位资产。`KB_PLUGIN_GITHUB_TOKEN` 只用于原有的 GitHub API 请求。旧宿主不识别新字段时可用「从 ZIP 安装」。
- 目录上限 256 KiB、512 项，ZIP 上限 32 MiB，解压后上限 64 MiB、64 个文件。安装会重新读取目录，比对选择时的 SHA-256，检查下载、压缩包路径、清单和宿主兼容性。
- 安装前请核对发布者和摘要。1.8.8 起，插件默认启用，所有知识库共用一个开关。插件以当前系统用户运行。更新仅在点击「更新至」后发生。「回滚至」会切回本机保留的上一个版本。更新和回滚均保留当前开关状态。每个插件最多保留 16 个版本。

## 只读令牌

免登录服务无需配置。对受保护的目录和附件，在启动 HKB 的进程环境中设置 `KB_PLUGIN_MARKET_ORIGIN`（如 `https://packages.example.org`，包含非默认端口，不带路径）及 `KB_PLUGIN_MARKET_TOKEN`（只读令牌）。`KB_PLUGIN_MARKET_AUTH` 支持 `bearer`（默认）、`private-token`、`x-auth-token`，分别发送 Authorization Bearer、PRIVATE-TOKEN、X-Auth-Token。具体选项应由站点管理员确认。

令牌只对配置的源发送。重定向最多三次，跨源后不再携带令牌。使用 TLS，只有本机 127.0.0.1 回环测试允许 HTTP。仅保留长期有效的原始下载入口。持久链接允许 ref、download、raw、inline、filepath、file_path、filePath、branch 查询参数。请勿将口令、签名或令牌放入链接、目录、脚本或命令行。

若出现 401、403 或 HTML 登录页，请分别核对目录和附件权限。HKB 不继承浏览器登录态。仅支持交互登录时可用浏览器手动下载 ZIP，再从本机安装。

import { tr } from "./language.js";
// Host access, local installation packages and capture controls share one state.
export function createHostConnection({ $, api, app, task, notify, visiblePath, confirmProject, clipboard }) {
  const quotePs = path => "'" + path.replaceAll("'", "''") + "'";
  function hostInstall(connection = app.hostConnection) {
    if (!connection) return {};
    if (app.hostTab === "dsh") return {
      path: connection.dsh,
      command: connection.dsh ? `dsh plugin --profile desktop add ${quotePs(visiblePath(connection.dsh))}` : "",
      detail: tr("在 DSH「添加插件」中选择本机 .tgz 文件或粘贴文件的完整路径，无需解压。使用下方命令前，请先打开一次 DSH 桌面端，再完全退出。")
    };
    return {
      path: connection.zip,
      command: connection.marketplace ? `codex plugin marketplace add ${quotePs(connection.marketplace)}` : "",
      detail: tr("压缩包用于本机备份和检查。含本机桥的私有插件通过本地市场登记；之后在 ChatGPT 插件页安装 heterokb。")
    };
  }
  function hostButtons() {
    const connection = app.hostConnection;
    const install = hostInstall(connection);
    $("host-revoke").hidden = !connection?.workspace;
    $("host-resume").hidden = !connection?.paused;
    $("host-revoke").disabled = app.busy;
    $("host-resume").disabled = app.busy;
    $("host-copy").disabled = app.busy || (app.hostTab!=="dsh" && !connection?.current) || !install.command;
    $("plugin-open").disabled = app.busy || !install.path;
    $("plugin-prompt").disabled = app.busy || (app.hostTab!=="dsh" && !connection?.current) || !install.command;
    const writable = !app.busy && connection?.capture_allowed;
    $("host-capture-root").disabled = !writable;
    document.querySelector('[data-folder="host-capture-root"]').disabled = !writable;
    $("host-capture-enable").disabled = !writable;
    $("host-capture-disable").disabled = app.busy || !connection?.capture_root;
    $("host-capture-codex").disabled = !writable || !connection?.capture_hooks;
    $("host-capture-copy").disabled = !writable || !connection?.capture_hooks;
  }
  function showHostConnection(connection) {
    const previous = app.hostConnection;
    app.hostConnection = connection;
    const access = connection.allow_write ? tr("读写") : tr("只读");
    $("host-state").textContent = connection.paused ? tr("插件访问已暂停。") :
      connection.current ? tr("已开启@访问 · @", access, connection.workspace) : connection.workspace ?
        tr("插件仍连接 @（@）。当前知识库完成索引后自动切换。", connection.workspace, access) : tr("首次索引完成后自动启用本机插件访问。");
    for (const name of ["dsh", "chatgpt"]) $("plugin-" + name).setAttribute("aria-pressed", String(app.hostTab === name));
    const install = hostInstall(connection);
    const aliasHelp = connection.store_package && !connection.store_aliases ?
      tr("可在 Windows 的「应用执行别名」中启用 Hetero KB 的桥接程序和查询引擎，以便后续商店升级后沿用插件连接。") : "";
    $("host-package").textContent = [install.detail, aliasHelp].filter(Boolean).join(" ");
    $("plugin-command").textContent = install.command || tr("插件包准备完成后显示命令。");
    if (previous?.workspace !== connection.workspace || previous?.capture_root !== connection.capture_root) {
      $("host-capture-root").value = connection.capture_root ? visiblePath(connection.capture_root) : "";
      $("host-capture-result").textContent = "";
    }
    $("host-capture-enable").textContent = connection.capture_root ? tr("更新项目目录") : tr("启用");
    $("host-capture-status").textContent = connection.capture_root && connection.capture_allowed
      ? tr("已启用 · @ 及其子目录", visiblePath(connection.capture_root))
      : connection.capture_allowed ? tr("启用后保存项目会话中明确表达的偏好和可核验的测试结果。") : tr("启用需要当前知识库的本机读写连接。");
    hostButtons();
  }
  let hostRefresh = Promise.resolve();
  function refreshHostConnection(ensure = false) {
    const workspace = app.settings.workspace;
    hostRefresh = hostRefresh.then(async () => {
      if (workspace !== app.settings.workspace) return;
      try {
        const connection = await api.invoke("agent_connection", {
          workspace, action: ensure && app.publishedWorkspace === workspace ? "ensure" : "show"
        });
        if (workspace === app.settings.workspace) showHostConnection(connection);
      } catch (error) {
        if (workspace === app.settings.workspace) $("host-state").textContent = tr("无法准备插件 · @", String(error));
      }
    });
    return hostRefresh;
  }
  function changeHostConnection(action) {
    return task(tr("正在更新插件连接…"), async () => {
      await hostRefresh;
      const reply = await api.invoke("agent_connection", { workspace: app.settings.workspace, action });
      showHostConnection(reply);
      await app.refreshLinks?.();
      $("host-result").textContent = action === "revoke" ? tr("已暂停本机知识库的插件访问。远端知识库请在检索范围中取消勾选。") : tr("已恢复访问。请开启新的宿主会话。");
      notify("");
    });
  }
  function changeHostCapture(action, captureRoot = null) {
    return task(tr("正在更新自动沉淀设置…"), async () => {
      await hostRefresh;
      const reply = await api.invoke("agent_connection", { workspace: app.settings.workspace, action, captureRoot });
      showHostConnection(reply);
      $("host-capture-result").textContent = reply.hooks_installed
        ? tr("已配置 @。在 Codex 中通过 /hooks 检查并信任。", visiblePath(reply.hooks_installed))
        : captureRoot ? tr("已启用。首次使用请重新启动 DSH，或安装并信任 Codex 钩子。") : tr("已关闭自动沉淀。");
      notify("");
    });
  }
  function bindHostConnection() {
    $("host-revoke").addEventListener("click", async () => {
      if (await confirmProject(tr("暂停宿主访问"),tr("DSH 和 ChatGPT 将无法访问当前知识库。可在此页恢复。"))) changeHostConnection("revoke");
    });
    $("host-resume").addEventListener("click", () => changeHostConnection("resume"));
    $("host-capture-form").addEventListener("submit", event => {
      event.preventDefault();
      return changeHostCapture("configure_capture", $("host-capture-root").value.trim());
    });
    $("host-capture-disable").addEventListener("click", () => changeHostCapture("configure_capture"));
    $("host-capture-codex").addEventListener("click", () => changeHostCapture("install_capture_hooks"));
    $("host-capture-copy").addEventListener("click", () => {
      if (app.hostConnection?.capture_hooks) {
        void clipboard(JSON.stringify(app.hostConnection.capture_hooks, null, 2), tr("已复制 Codex 配置。"));
      }
    });
    for (const name of ["dsh", "chatgpt"]) $("plugin-" + name).addEventListener("click", () => {
      app.hostTab = name;
      if (app.hostConnection) showHostConnection(app.hostConnection);
    });
    $("host-copy").addEventListener("click", () => {
      const { command } = hostInstall();
      if (command) void clipboard(command, tr("已复制安装命令。"));
    });
    $("plugin-open").addEventListener("click", () => {
      const { path } = hostInstall();
      if (path) void api.invoke("locate_file", { path }).catch(error => notify(String(error), true));
    });
    $("plugin-prompt").addEventListener("click", () => {
      const { command } = hostInstall();
      if (!command) return;
      const steps = app.hostTab === "dsh"
        ? tr("请用本机插件包安装 Hetero KB。DSH 有多个配置时，安装到当前桌面会话使用的配置。完成后确认插件可见。")
        : tr("请将本机 Hetero KB 市场登记到 Codex。完成后告诉我如何在 ChatGPT 桌面插件目录安装 heterokb。");
      void clipboard(tr("@ 安装命令如下：\n@", steps, command), tr("已复制。可粘贴到对应 Agent 的会话中。"));
    });
  }
  return { hostButtons, refreshHostConnection, bindHostConnection };
}

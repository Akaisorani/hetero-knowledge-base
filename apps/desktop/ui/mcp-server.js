export function bindMcpServer({ $, api, node, button, clipboard, currentWorkspace, visiblePath, teamProjects }) {
  const request = (action, args = {}) => api.invoke("mcp_server", { request: { action, ...args } });
  let settings = null;
  let devices = [];
  let busy = false;
  let revokeId = null;
  let cleanup = null;

  function endpoint() {
    const host = settings?.running?.lan || settings?.running?.local;
    return host ? `http://${host}/mcp` : "";
  }

  function render() {
    const running = !!settings?.running;
    const lan = $("mcp-lan").checked;
    const ips = settings?.ips ?? [];
    $("mcp-status").textContent = running ? "服务运行中" : settings ? "服务已停止" : "正在读取服务状态…";
    $("mcp-lan-fields").hidden = !lan;
    for (const id of ["mcp-port", "mcp-lan", "mcp-ip"]) $(id).disabled = busy || running;
    $("mcp-start").disabled = busy || !settings || running || (lan && !ips.includes($("mcp-ip").value));
    $("mcp-stop").disabled = busy || !running;
    $("mcp-refresh").disabled = busy;
    $("mcp-add").disabled = busy || !settings;
    $("mcp-copy-worker").disabled = !settings;
    $("mcp-connection").hidden = !running;
    $("mcp-url").value = endpoint();
    for (const field of $("mcp-device-form").elements) field.disabled = busy;
    const projects = new Map(teamProjects().map(p => [p.id, p.name]));
    const rows = devices.map(device => {
      const row = node("article", undefined, "mcp-device");
      row.dataset.device = device.id;
      const title = node("strong", device.name);
      const label = projects.get(device.project_id) || device.project_name;
      const scope = device.project_id ? "项目「" + label + "」 · " + device.sources.length + " 个来源" : "整个工作区";
      const workspace = node("p", scope + " · " + visiblePath(device.workspace) + " · 设备 " + device.id.slice(0, 8), "subtle");
      if (!device.active) {
        const preview = button("预览清理", () => execute(async () => {
          const plan = await request("cleanup", {device:device.id});
          if (!plan.memories && !plan.receipts) return "该设备没有可清理的私人数据。";
          cleanup = {device:device.id, confirmation:plan.confirmation};
          $("mcp-cleanup-count").textContent = device.name + " · 设备 " + device.id.slice(0,8) +
            " 有 " + plan.memories + " 条私人记忆和 " + plan.receipts + " 条请求回执。删除后无法在此撤销。";
          const dialog = $("mcp-cleanup-dialog");
          dialog.returnValue = "";
          dialog.showModal();
        }));
        preview.disabled = busy;
        const footer = node("div", undefined, "actions");
        footer.append(node("span", "已撤销", "subtle"), preview);
        row.append(title, workspace, footer);
        return row;
      }
      const access = node("select");
      access.setAttribute("aria-label", `${device.name} 的访问权限`);
      access.append(new Option("只读", "read"), new Option("读写", "write"));
      access.value = device.allow_write ? "write" : "read";
      access.disabled = busy;
      const save = button("保存权限", () => execute(async () => {
        const write = access.value === "write";
        await request("permission", { device: device.id, allow_write: write });
        await readDevices();
        return `已设为${write ? "读写" : "只读"}，下次工具调用即生效。`;
      }), "secondary");
      save.disabled = true;
      access.addEventListener("change", () => {
        save.disabled = busy || (access.value === "write") === device.allow_write;
      });
      const codex = button("复制 Codex 配置", () => copyConnection(device.id, "codex"), "secondary");
      const claude = button("复制 Claude Code 配置", () => copyConnection(device.id, "claude"), "secondary");
      codex.disabled = claude.disabled = busy || !running;
      const revoke = button("撤销", () => {
        revokeId = device.id;
        $("mcp-revoke-note").textContent = `${device.name} 的令牌会立即失效。需要重新接入时，请生成新凭据。`;
        const dialog = $("mcp-revoke-dialog");
        dialog.returnValue = "";
        dialog.showModal();
      });
      revoke.disabled = busy;
      const controls = node("div", undefined, "actions");
      controls.append(access, save, codex, claude, revoke);
      row.append(title, workspace, controls);
      return row;
    });
    $("mcp-devices").replaceChildren(...(rows.length ? rows : [node("p", "还没有设备凭据。", "subtle")]));
  }

  async function copyConnection(device, client) {
    await execute(async () => {
      const url = endpoint();
      if (!url) throw new Error("请先启动服务。");
      const { token } = await request("credential", { device });
      const authorization = `Bearer ${token}`;
      const config = client === "codex"
        ? `[mcp_servers.heterokb-remote]\nurl = ${JSON.stringify(url)}\nhttp_headers = { Authorization = ${JSON.stringify(authorization)} }\n`
        : JSON.stringify({ mcpServers: { "heterokb-remote": { type: "http", url, headers: { Authorization: authorization } } } }, null, 2);
      await clipboard(config, "已复制含设备令牌的连接配置。");
    });
  }

  async function readDevices() {
    devices = (await request("devices")).devices;
  }

  async function readSettings() {
    const old = settings;
    settings = await request("show");
    if (!old) {
      $("mcp-port").value = settings.network.port;
      $("mcp-lan").checked = !!settings.network.lan_ip;
    }
    const select = $("mcp-ip");
    const chosen = select.value || settings.network.lan_ip;
    select.replaceChildren(...settings.ips.map(ip => new Option(ip, ip)));
    if (chosen && !settings.ips.includes(chosen)) {
      const offline = new Option(`${chosen}（地址已离线）`, chosen);
      offline.disabled = true;
      select.add(offline);
    }
    if (chosen) select.value = chosen;
    if (!select.options.length) select.add(new Option("未找到专用网络地址", ""));
  }

  async function execute(operation) {
    if (busy) return;
    busy = true;
    $("mcp-result").textContent = "";
    render();
    try {
      $("mcp-result").textContent = (await operation()) || "";
    } catch (error) {
      $("mcp-result").textContent = String(error);
    } finally {
      busy = false;
      render();
    }
  }

  const refresh = () => execute(async () => {
    await readSettings();
    await readDevices();
  });
  $("mcp-refresh").addEventListener("click", refresh);
  $("mcp-lan").addEventListener("change", render);
  $("mcp-ip").addEventListener("change", render);
  $("mcp-network-form").addEventListener("submit", event => {
    event.preventDefault();
    void execute(async () => {
      const reply = await request("start", { network: {
        port: $("mcp-port").valueAsNumber, lan_ip: $("mcp-lan").checked ? $("mcp-ip").value : null,
      } });
      settings.running = reply.running;
      return "MCP 服务已启动。";
    });
  });
  $("mcp-stop").addEventListener("click", () => execute(async () => {
    settings.running = (await request("stop")).running;
    return "MCP 服务已停止。";
  }));
  $("mcp-copy-url").addEventListener("click", () => clipboard(endpoint(), "已复制 MCP 地址。"));
  $("mcp-copy-worker").addEventListener("click", () => clipboard(visiblePath(settings.service_path), "已复制查询组件路径。"));
  $("mcp-firewall").addEventListener("click", () => execute(() => request("firewall")));
  const form = $("mcp-device-form");
  const scope = $("mcp-project");
  let options = [];
  const available = () => $("mcp-workspace").value === visiblePath(currentWorkspace()) ? teamProjects() : [];
  function explainScope() {
    const project = options.find(p => p.id === scope.value);
    $("mcp-scope-info").textContent = project ? "仅共享以下来源（含后续新增内容）和本项目交接记录\n" + project.paths.join("\n")
      : scope.value === "all" ? "会开放整个工作区的可检索原文，包含今后新增的来源。团队协作建议在「知识检索 → 项目与收藏」创建项目。"
      : "选择项目可限制团队成员的访问范围。仅支持当前工作区内已启用、未分批的来源。";
  }
  function loadScopes(id) {
    options = available();
    scope.replaceChildren(new Option("请选择共享范围", ""));
    for (const project of options) {
      const option = new Option(project.name + (project.ready ? "" : "（部分来源不可用）"), project.id);
      option.disabled = !project.ready;
      scope.add(option);
    }
    scope.add(new Option("整个工作区（适用于自己的设备）", "all"));
    scope.value = id || "";
    explainScope();
  }
  scope.onchange = explainScope;
  const selectCurrent = () => { $("mcp-workspace").value = visiblePath(currentWorkspace()); loadScopes(); };
  $("mcp-current").addEventListener("click", selectCurrent);
  $("mcp-choose").addEventListener("click", () => execute(async () => {
    const workspace = await api.invoke("choose_folder");
    if (workspace) { $("mcp-workspace").value = visiblePath(workspace); loadScopes(); }
  }));
  function openForm(projectId) {
    form.reset();
    selectCurrent();
    form.hidden = false;
    if (projectId) loadScopes(projectId);
    $("mcp-device-name").focus();
  }
  $("mcp-add").addEventListener("click", () => openForm());
  refresh.invite = projectId => {
    openForm(projectId);
    form.scrollIntoView({block:"center"});
  };
  $("mcp-device-cancel").addEventListener("click", () => { form.hidden = true; });
  form.addEventListener("submit", event => {
    event.preventDefault();
    void execute(async () => {
      let project = null;
      if (scope.value !== "all") {
        const selected = options.find(p => p.id === scope.value);
        if (!selected?.ready || !available().some(p => JSON.stringify(p) === JSON.stringify(selected))) {
          throw new Error("项目范围已变化，请取消并重新添加设备。");
        }
        project = { id:selected.id, name:selected.name, sources:selected.sources };
      }
      await request("create", { project, name: $("mcp-device-name").value, workspace: $("mcp-workspace").value,
        allow_write: $("mcp-permission").value === "write" });
      form.hidden = true;
      await readDevices();
      return "设备凭据已生成。";
    });
  });
  $("mcp-cleanup-dialog").addEventListener("close", event => {
    const plan = cleanup;
    cleanup = null;
    if (event.target.returnValue !== "apply" || !plan) return;
    void execute(async () => {
      const done = await request("cleanup", plan);
      return "已清理 " + done.memories + " 条私人记忆和 " + done.receipts + " 条请求回执。";
    });
  });
  $("mcp-revoke-dialog").addEventListener("close", event => {
    const id = revokeId;
    revokeId = null;
    if (event.target.returnValue !== "revoke" || !id) return;
    void execute(async () => {
      await request("revoke", { device: id });
      await readDevices();
      return "设备凭据已撤销。";
    });
  });
  return refresh;
}

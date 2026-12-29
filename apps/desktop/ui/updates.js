import { tr } from "./language.js";

const interval = 6 * 60 * 60 * 1000;

export async function bindUpdates({ app, api, $, choosePage }) {
  const prefs = "heterokb.updates.";
  const source = $("update-source"), auto = $("update-auto"), check = $("update-check");
  const prefetch = $("update-download"), relay = $("update-relay");
  const relayState = $("update-relay-state"), relayRefresh = $("update-relay-refresh");
  const status = $("update-state"), install = $("update-install"), notice = $("update-notice");
  const open = $("update-store"), info = $("update-description");
  const call = (action, expected = null) =>
    api.invoke("software_update", {action, source: source.value, expected});
  const channel = await call("channel");
  const store = channel.store;
  const incomplete = () => tr("安装组件缺失或版本不一致。请用最新的 Windows 安装包覆盖安装到原目录。");
  function showDiagnostics(error) {
    if (store) return;
    const lines = String(error).split(/\r?\n/).filter(line => line.startsWith("HKB update "));
    info.textContent = lines.map(line => line.slice("HKB update ".length)).join(" · ");
  }
  const tasks = $("update-tasks");
  const rail = $("update-rail"), quick = $("update-quick"), later = $("update-later");
  const blocked = (ownHolds = 0) => app.busy || app.reading || app.maintaining || app.batchHolds > ownHolds;
  let phase = "", next = null, showNotice = false, relayBusy = false;
  const running = () => phase === "check" || phase === "download" || phase === "install";
  $("update-version").textContent = "HKB " + channel.current;
  $("update-origin").hidden = !store;
  $("update-source-label").hidden = source.hidden = store;
  source.value = localStorage.getItem(prefs+"source") || "auto";
  if (!source.value) source.value = "auto";
  auto.checked = localStorage.getItem(prefs+"auto") !== "off";
  $("update-download-options").hidden = $("update-relay-options").hidden = !!store;
  prefetch.checked = !store && localStorage.getItem(prefs+"download") === "on";
  relay.checked = !store && localStorage.getItem(prefs+"relay") === "on";
  relayRefresh.hidden = !relay.checked;
  const key = () => prefs + channel.current + "." + (store ? "store" : source.value);
  function renderControls() {
    const busy = running(), ready = phase === "ready", failed = phase === "failed";
    const waiting = ready && blocked();
    check.disabled = busy;
    source.disabled = busy || relayBusy;
    $("update-progress").hidden = !busy;
    install.disabled = quick.disabled = busy || waiting;
    install.textContent = store ? tr("通过商店更新") : next?.repair ? tr("修复安装并重启") :
      ready ? tr("安装并重启") : tr("下载、安装并重启");
    later.hidden = busy || ready;
    if (next) {
      $("update-quick-label").textContent = phase === "download" ? tr("正在下载…") :
        phase === "install" ? tr("正在更新…") : waiting ? tr("等待任务完成") :
        failed ? tr("重试更新") : store || ready || next.repair ? install.textContent : tr("更新至 @", next.version);
    }
    tasks.hidden = !waiting;
    tasks.textContent = waiting ? [...app.taskLabels.values(), tr("任务完成后即可安装。")].join("\n") : "";
    quick.title = waiting ? tasks.textContent : busy || failed ? status.textContent : install.textContent;
    notice.hidden = !showNotice || !(waiting || failed);
    $("update-summary").textContent = notice.hidden ? "" : [status.textContent, tasks.textContent].filter(Boolean).join("\n");
  }
  app.onTasksChanged = () => {
    if (phase === "ready") renderControls();
  };
  async function syncRelay(refresh = false) {
    if (store || relayBusy) return;
    const enabled = relay.checked;
    relayBusy = source.disabled = relay.disabled = relayRefresh.disabled = true;
    relayState.textContent = tr("正在配置更新中转…");
    try {
      const result = await api.invoke("knowledge_links", {request:{
        action:"update-relay", enabled, source:source.value, refresh
      }});
      if (result.running !== enabled) throw Error();
      localStorage.setItem(prefs+"relay", enabled ? "on" : "off");
      relayState.textContent = refresh ? tr("已请求中转检查。") :
        enabled ? tr("更新中转已开启。") : tr("更新中转已关闭。");
    } catch {
      relay.checked = localStorage.getItem(prefs+"relay") === "on";
      relayState.textContent = tr("更新中转设置失败，请重试。");
    } finally {
      relayRefresh.hidden = !relay.checked;
      relayBusy = relay.disabled = relayRefresh.disabled = false;
      source.disabled = running();
    }
  }
  relay.onchange = () => syncRelay();
  relayRefresh.onclick = () => syncRelay(true);
  if (relay.checked) void syncRelay();
  prefetch.onchange = () => {
    if (store) return;
    localStorage.setItem(prefs+"download",prefetch.checked ? "on" : "off");
    if (prefetch.checked && next && phase !== "ready") return update(false, true);
  };
  function render(item, manual) {
    phase = "";
    next = item?.newer ? item : null;
    install.hidden = !next;
    rail.hidden = !next || (!manual && Date.now() < Number(localStorage.getItem(key()+".later")));
    renderControls();
    info.textContent = "";
    notice.hidden = true;
    if (!next) {
      status.textContent = tr("当前已是最新版本");
      return;
    }
    const label = store ? tr("Microsoft Store 有可用更新") : next.repair ?
      tr("上次安装未完成，可修复至 @。",next.version) : tr("发现新版本 @", next.version);
    status.textContent = label;
    if (!store) {
      info.textContent = (next.source === "github" ? "GitHub" : "sas207") + " · " +
        Math.ceil(next.bytes / 1048576) + " MiB · " + tr("更新会关闭应用并重启，请先保存工作。");
      if (prefetch.checked) return update(false, true);
    }
  }
  async function refresh(manual) {
    if (running() || (!manual && (!auto.checked || phase === "ready"))) return;
    if (!manual) {
      try {
        const {time, item} = JSON.parse(localStorage.getItem(key()));
        if (Date.now() >= time && Date.now()-time < interval) return render(item, false);
      } catch { /* no recent result */ }
    }
    showNotice = false;
    next = null;
    install.hidden = notice.hidden = rail.hidden = open.hidden = true;
    phase = "check";
    renderControls();
    status.textContent = tr("正在检查更新…");
    info.textContent = "";
    try {
      const item = await call("check");
      localStorage.setItem(key(),JSON.stringify({time:Date.now(),item}));
      await render(item,manual);
    } catch (error) {
      phase = "";
      renderControls();
      status.textContent = error === "update-components" ? incomplete() : tr("检查失败，请检查网络或稍后重试。");
      showDiagnostics(error);
      open.hidden = !store;
    }
  }
  source.onchange = () => {
    localStorage.setItem(prefs+"source",source.value);
    if (relay.checked) void syncRelay();
    void refresh(true);
  };
  auto.onchange = () => {
    localStorage.setItem(prefs+"auto",auto.checked ? "on" : "off");
    if (auto.checked) void refresh(false);
    else if (!running() && phase !== "ready") rail.hidden = true;
  };
  check.onclick = () => refresh(true);
  open.onclick = () => call("open").catch(()=>{status.textContent=tr("请在 Microsoft Store 中检查更新。");});
  function dismiss() { showNotice = false; notice.hidden = true; }
  $("update-dismiss").onclick = dismiss;
  $("update-view").onclick = () => {
    dismiss();
    choosePage("general");
    $("updates").scrollIntoView({block:"nearest"});
  };
  later.onclick = () => {
    rail.hidden = true;
    localStorage.setItem(key()+".later", String(Date.now()+interval));
  };
  install.onclick = () => update(false);
  quick.onclick = () => update(true);
  async function update(fromRail, downloadOnly = false) {
    if (running() || !next) return;
    if (downloadOnly && (store || phase === "ready")) return;
    showNotice = !downloadOnly && (fromRail || app.page !== "general");
    if (!downloadOnly) rail.hidden = false;
    if ((store || phase === "ready") && blocked()) {
      phase = "ready";
      return renderControls();
    }
    const deferred = Symbol();
    const downloaded = tr("安装包已下载并通过验证。");
    try {
      if (!store && phase !== "ready") {
        status.textContent = tr("正在下载安装包并验证签名和文件…");
        phase = "download";
        renderControls();
        await call("download",next.version);
        phase = "ready";
        status.textContent = downloaded;
        if (downloadOnly || blocked()) return;
      }
      status.textContent = store ? tr("正在请求 Microsoft Store 更新…") : tr("正在启动安装程序…");
      phase = "install";
      renderControls();
      await app.withBatchYield(async()=>{
        // A task can start while the scan is yielding. Ignore only our own hold.
        if (blocked(1)) throw deferred;
        await api.invoke("cancel_enrichment");
        if (blocked(1)) throw deferred;
        await call("install");
      },null,!store);
      localStorage.removeItem(key());
      rail.hidden = install.hidden = true;
      phase = "";
      next = null;
      if (store) status.textContent=tr("商店已完成检查，请按系统提示重启。");
    } catch (error) {
      if (error === deferred) {
        phase = "ready";
        status.textContent = store ? tr("Microsoft Store 有可用更新") : downloaded;
        return;
      }
      phase = "failed";
      showDiagnostics(error);
      open.hidden = !store;
      status.textContent = store ? tr("商店更新未完成，可在商店中重试。") : error === "update-components" ? incomplete() :
        tr("更新未完成，当前版本仍可使用。请重新检查或切换更新源。");
    } finally {
      showNotice ||= !downloadOnly && app.page !== "general";
      renderControls();
    }
  }
  setInterval(()=>refresh(false), interval);
  await refresh(false);
}

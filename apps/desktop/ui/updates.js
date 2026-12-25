import { tr } from "./language.js";

const interval = 6 * 60 * 60 * 1000;

export async function bindUpdates({ app, api, $, choosePage }) {
  const prefs = "heterokb.updates.";
  const source = $("update-source"), auto = $("update-auto"), check = $("update-check");
  const status = $("update-state"), install = $("update-install"), notice = $("update-notice");
  const open = $("update-store"), info = $("update-description");
  const call = (action, expected = null) =>
    api.invoke("software_update", {action, source: source.value, expected});
  const channel = await call("channel");
  const store = channel.store;
  function showDiagnostics(error) {
    if (store) return;
    const lines = String(error).split(/\r?\n/).filter(line => line.startsWith("HKB update "));
    info.textContent = lines.map(line => line.slice("HKB update ".length)).join(" · ");
  }
  const available = () => !app.busy && !app.reading && !app.maintaining && !app.batchHolds;
  let running = false, next = null, ready = false;
  $("update-version").textContent = "HKB " + channel.current;
  $("update-origin").hidden = !store;
  $("update-source-label").hidden = source.hidden = store;
  source.value = localStorage.getItem(prefs+"source") || "auto";
  if (!source.value) source.value = "auto";
  auto.checked = localStorage.getItem(prefs+"auto") !== "off";
  const key = () => prefs + channel.current + "." + (store ? "store" : source.value);
  const toggle = busy => {
    running = busy;
    install.disabled = check.disabled = source.disabled = busy;
    $("update-progress").hidden = !busy;
  };
  function render(item, manual) {
    next = item?.newer ? item : null;
    install.hidden = !next;
    install.textContent = store ? tr("通过商店更新") : tr("下载、安装并重启");
    info.textContent = "";
    notice.hidden = true;
    if (!next) {
      status.textContent = tr("当前已是最新版本");
      return;
    }
    const label = store ? tr("Microsoft Store 有可用更新") : tr("发现新版本 @", next.version);
    status.textContent = label;
    if (!store) {
      info.textContent = (next.source === "github" ? "GitHub" : "sas207") + " · " +
        Math.ceil(next.bytes / 1048576) + " MiB · " + tr("更新会关闭应用并重启，请先保存工作。");
    }
    $("update-summary").textContent = label;
    notice.hidden = !manual && Date.now() < Number(localStorage.getItem(key()+".later"));
  }
  async function refresh(manual) {
    if (running || (!manual && (!auto.checked || ready))) return;
    if (!manual) {
      try {
        const {time, item} = JSON.parse(localStorage.getItem(key()));
        if (Date.now() >= time && Date.now()-time < interval) return render(item, false);
      } catch { /* no recent result */ }
    }
    toggle(true);
    ready = false;
    install.hidden = notice.hidden = open.hidden = true;
    status.textContent = tr("正在检查更新…");
    info.textContent = "";
    try {
      const item = await call("check");
      localStorage.setItem(key(),JSON.stringify({time:Date.now(),item}));
      render(item,manual);
    } catch (error) {
      status.textContent = tr("检查失败，请检查网络或稍后重试。");
      showDiagnostics(error);
      open.hidden = !store;
    } finally { toggle(false); }
  }
  source.onchange = () => {
    localStorage.setItem(prefs+"source",source.value);
    void refresh(true);
  };
  auto.onchange = () => {
    localStorage.setItem(prefs+"auto",auto.checked ? "on" : "off");
    if (auto.checked) void refresh(false);
    else notice.hidden = true;
  };
  check.onclick = () => refresh(true);
  open.onclick = () => call("open").catch(()=>{status.textContent=tr("请在 Microsoft Store 中检查更新。");});
  $("update-view").onclick = () => { choosePage("general"); notice.hidden = true; };
  $("update-later").onclick = () => {
    notice.hidden = true;
    localStorage.setItem(key()+".later", String(Date.now()+interval));
  };
  install.onclick = async () => {
    if (running || !next) return;
    const wait = tr("有任务正在运行，请在完成后安装。");
    if (!available()) {status.textContent=wait;return;}
    toggle(true);
    notice.hidden = true;
    try {
      if (!store && !ready) {
        status.textContent = tr("正在下载安装包并验证签名和文件…");
        await call("download",next.version);
        ready = true;
        install.textContent = tr("安装并重启");
        if (!available()) {status.textContent=wait;return;}
      }
      status.textContent = store ? tr("正在请求 Microsoft Store 更新…") : tr("正在启动安装程序…");
      await app.withBatchYield(async()=>{
        await api.invoke("cancel_enrichment");
        await call("install");
      },null,!store);
      localStorage.removeItem(key());
      if (store) {install.hidden=true;status.textContent=tr("商店已完成检查，请按系统提示重启。");}
    } catch (error) {
      ready = false;
      showDiagnostics(error);
      install.textContent = store ? tr("通过商店更新") : tr("下载、安装并重启");
      open.hidden = !store;
      status.textContent = store ? tr("商店更新未完成，可在商店中重试。") :
        tr("更新未完成，当前版本仍可使用。请重新检查或切换更新源。");
    } finally {toggle(false);}
  };
  setInterval(()=>refresh(false), interval);
  await refresh(false);
}

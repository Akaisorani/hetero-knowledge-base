// node apps/desktop/tests/updates.mjs
import assert from "node:assert/strict";
import { bindUpdates } from "../ui/updates.js";

async function fixture(store, failure = false, prefs = {}) {
  const dom = {}, calls = [], relays = [];
  const storage = new Map(Object.entries(prefs).map(([key,value])=>["heterokb.updates."+key,value]));
  const app = {
    page: "general", taskLabels: new Map(), batchHolds: 0,
    async withBatchYield(operation) {
      calls.push("yield");
      this.batchHolds++;
      try { return await operation(); }
      finally { this.batchHolds--; }
    }
  };
  function tasks(read, maintenance) {
    app.reading = !!read;
    app.maintaining = !!maintenance;
    app.busy = app.reading || app.maintaining;
    app.taskLabels.clear();
    if (read) app.taskLabels.set("read", read);
    if (maintenance) app.taskLabels.set("maintenance", maintenance);
    app.onTasksChanged();
  }
  const $ = id => dom[id] ??= {};
  globalThis.localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key)
  };
  globalThis.setInterval = (_, ms) => assert.equal(ms, 21600000);
  const api = { async invoke(op, {action, expected, request} = {}) {
    if (op === "knowledge_links") {
      relays.push(request);
      if (failure.relay) throw Error();
      return {running:request.enabled};
    }
    if (op === "cancel_enrichment") {
      calls.push(op);
      app.onCancel?.();
      return;
    }
    assert.equal(op, "software_update");
    calls.push(action);
    if (action === "channel") return {store, current: "1.0.0"};
    if (action === "check") {
      if (failure === true) throw Error();
      if (failure.check) throw failure.check;
      if (failure.repair) return {newer:true,repair:true,source:"sas207",version:"1.0.0",bytes:12345};
      return {newer:!failure.current, source:store ? "store" : "github", version:"2.0.0", bytes:12345};
    }
    if (action === "download") {
      assert.equal(expected, failure.repair ? "1.0.0" : "2.0.0");
      if (failure.download) throw failure.download;
      await app.onDownload?.();
    }
  }};
  await bindUpdates({api, $, app, choosePage: page => assert.equal(page, "general")});
  assert.equal($("update-source").hidden, store);
  if (Object.keys(prefs).length===0) {
    assert.deepEqual(calls, ["channel", "check"]);
    assert.deepEqual(relays, []);
    assert.equal($("update-download").checked, false);
    assert.equal($("update-relay").checked, false);
  }
  return {calls, $, app, tasks, relays, storage};
}

{
  const {calls, $, tasks, storage} = await fixture(false);
  tasks("正在检索证据…");
  $("update-download").checked = true;
  await $("update-download").onchange();
  assert.equal(storage.get("heterokb.updates.download"),"on");
  assert.deepEqual(calls, ["channel", "check", "download"]);
  assert.equal($("update-install").disabled,true);
  assert.equal($("update-notice").hidden,true);
  tasks();
  assert.equal($("update-install").disabled,false);
  assert.equal($("update-install").textContent,"安装并重启");
  assert.deepEqual(calls, ["channel", "check", "download"]);
  await $("update-install").onclick();
  assert.deepEqual(calls.slice(3), ["yield","cancel_enrichment","install"]);
}
{
  const {calls, $, storage} = await fixture(false, false, {download:"on"});
  assert.deepEqual(calls,["channel","check","download"]);
  assert.equal($("update-install").textContent,"安装并重启");
  const cached = storage.get("heterokb.updates.1.0.0.auto");
  const restarted = await fixture(false,false,{download:"on","1.0.0.auto":cached});
  assert.deepEqual(restarted.calls,["channel","download"]);
  assert.equal(restarted.$("update-quick-label").textContent,"安装并重启");
}
{
  const failure = {download:"HKB update github package SHA256 ValueError"};
  const {calls, $} = await fixture(false, failure, {download:"on",auto:"off"});
  assert.deepEqual(calls,["channel"]);
  await $("update-check").onclick();
  assert.equal($("update-quick-label").textContent,"重试更新");
  assert.equal($("update-notice").hidden,true);
  failure.download = null;
  await $("update-check").onclick();
  assert.equal($("update-install").textContent,"安装并重启");
  assert.deepEqual(calls,["channel","check","download","check","download"]);
}
{
  const {calls, $, relays} = await fixture(true, false, {download:"on",relay:"on"});
  assert.equal($("update-download-options").hidden,true);
  assert.equal($("update-relay-options").hidden,true);
  assert.deepEqual(calls,["channel","check"]);
  assert.deepEqual(relays,[]);
}
{
  const failure = {relay:true};
  const {calls, $, relays, storage} = await fixture(false,failure);
  $("update-relay").checked = true;
  await $("update-relay").onchange();
  assert.equal($("update-relay").checked,false);
  assert.equal($("update-relay-refresh").hidden,true);
  failure.relay = false;
  $("update-relay").checked = true;
  await $("update-relay").onchange();
  assert.equal(storage.get("heterokb.updates.relay"),"on");
  assert.equal($("update-relay-refresh").hidden,false);
  await $("update-relay-refresh").onclick();
  assert.equal($("update-relay-state").textContent,"已请求中转检查。");
  assert.deepEqual(relays.at(-1),{action:"update-relay",enabled:true,source:"auto",refresh:true});
  $("update-source").value = "github";
  await $("update-source").onchange();
  assert.deepEqual(relays.at(-1),{action:"update-relay",enabled:true,source:"github",refresh:false});
  $("update-relay").checked = false;
  await $("update-relay").onchange();
  assert.equal(relays.at(-1).enabled,false);
  assert.equal(storage.get("heterokb.updates.relay"),"off");
  assert.deepEqual(calls,["channel","check","check"]);
}
{
  const {calls, relays} = await fixture(false,false,{relay:"on",source:"sas207",auto:"off"});
  assert.deepEqual(relays,[{action:"update-relay",enabled:true,source:"sas207",refresh:false}]);
  assert.deepEqual(calls,["channel"]);
}
{
  const {calls} = await fixture(false, {current:true}, {download:"on"});
  assert.deepEqual(calls,["channel","check"]);
}
{
  const {$} = await fixture(false, {current:true});
  assert.equal($("update-rail").hidden, true);
  assert.equal($("update-install").hidden, true);
}
{
  const {calls, $, app, tasks} = await fixture(false);
  tasks("正在运行查询…");
  let finish;
  app.onDownload = () => new Promise(resolve => { finish = resolve; });
  const download = $("update-quick").onclick();
  assert.equal($("update-quick-label").textContent, "正在下载…");
  assert.equal($("update-install").disabled, true);
  assert.equal($("update-notice").hidden, true);
  await $("update-install").onclick();
  await $("update-quick").onclick();
  assert.deepEqual(calls, ["channel", "check", "download"]);
  finish();
  await download;
  assert.equal($("update-notice").hidden, false);
  assert.match($("update-summary").textContent, /正在运行查询/);
  $("update-dismiss").onclick();
  tasks();
  assert.equal($("update-notice").hidden, true);
  await $("update-install").onclick();
  assert.deepEqual(calls.slice(3), ["yield", "cancel_enrichment", "install"]);
}
{
  const {calls, $, app, tasks} = await fixture(false);
  assert.equal($("update-rail").hidden, false);
  assert.equal($("update-quick-label").textContent, "更新至 2.0.0");
  $("update-later").onclick();
  assert.equal($("update-rail").hidden, true);
  await $("update-check").onclick();
  assert.equal($("update-rail").hidden, false);
  app.onDownload = () => tasks(null, "正在增量扫描 D:\\docs");
  await $("update-install").onclick();
  assert.deepEqual(calls, ["channel", "check", "check", "download"]);
  assert.match($("update-tasks").textContent, /正在增量扫描 D:\\docs/);
  assert.equal($("update-install").disabled, true);
  tasks();
  await $("update-install").onclick();
  assert.deepEqual(calls.slice(4), ["yield", "cancel_enrichment", "install"]);
}
{
  const {calls, $, tasks} = await fixture(false);
  tasks("正在检索证据…", "正在重建向量索引…");
  const button = $("update-install");
  assert.equal(button.textContent, "下载、安装并重启");
  assert.equal($("update-tasks").hidden, true);
  assert.equal(button.disabled, false);
  await button.onclick();
  assert.equal(button.textContent, "安装并重启");
  assert.equal(button.disabled, true);
  assert.match($("update-state").textContent, /已下载并通过验证/);
  assert.match($("update-tasks").textContent, /正在检索证据…\n正在重建向量索引…/);
  tasks("正在检索证据…");
  assert.doesNotMatch($("update-tasks").textContent, /重建/);
  await button.onclick();
  tasks();
  assert.equal($("update-tasks").hidden, true);
  assert.equal(button.disabled, false);
  assert.deepEqual(calls, ["channel", "check", "download"]);
  await button.onclick();
  assert.deepEqual(calls.slice(3), ["yield", "cancel_enrichment", "install"]);
}
{
  const {calls, $, app, tasks} = await fixture(false);
  tasks("正在运行查询…");
  app.onDownload = () => tasks();
  await $("update-install").onclick();
  assert.deepEqual(calls, ["channel", "check", "download", "yield", "cancel_enrichment", "install"]);
  assert.equal($("update-rail").hidden, true);
}
{
  const {calls, $, app, tasks} = await fixture(false);
  app.onCancel = () => tasks("正在运行查询…");
  await $("update-install").onclick();
  assert.deepEqual(calls, ["channel", "check", "download", "yield", "cancel_enrichment"]);
  assert.equal($("update-install").disabled, true);
  assert.match($("update-tasks").textContent, /正在运行查询/);
  tasks();
  app.onCancel = null;
  await $("update-install").onclick();
  assert.deepEqual(calls.slice(5), ["yield", "cancel_enrichment", "install"]);
}
{
  const {calls, $, tasks} = await fixture(true);
  tasks("正在运行查询…");
  await $("update-install").onclick();
  assert.equal($("update-install").disabled, true);
  assert.deepEqual(calls, ["channel", "check"]);
  assert.match($("update-tasks").textContent, /正在运行查询/);
  tasks();
  await $("update-install").onclick();
  assert.deepEqual(calls, ["channel", "check", "yield", "cancel_enrichment", "install"]);
}
{
  const {calls, $} = await fixture(true, true);
  assert.equal($("update-store").hidden, false);
  await $("update-store").onclick();
  assert.deepEqual(calls, ["channel", "check", "open"]);
}
{
  const {calls, $} = await fixture(false, {repair:true});
  assert.match($("update-state").textContent, /上次安装未完成.*1\.0\.0/);
  assert.equal($("update-quick-label").textContent, "修复安装并重启");
  await $("update-install").onclick();
  assert.deepEqual(calls, ["channel","check","download","yield","cancel_enrichment","install"]);
}
{
  const {$} = await fixture(false, {check:"update-components"});
  assert.match($("update-state").textContent, /版本不一致.*覆盖安装/);
  assert.equal($("update-install").hidden,true);
}
{
  const check = "HKB update sas207 manifest via=windows CONNECT-200/TLS timeout\r\nprivate detail";
  const {$} = await fixture(false, {check});
  assert.equal($("update-description").textContent, "sas207 manifest via=windows CONNECT-200/TLS timeout");
}
{
  const {calls, $} = await fixture(false, {download:"HKB update github package SHA256 ValueError"});
  await $("update-quick").onclick();
  assert.equal($("update-quick-label").textContent, "重试更新");
  assert.equal($("update-notice").hidden, false);
  assert.equal($("update-description").textContent, "github package SHA256 ValueError");
  assert.equal(calls.at(-1), "download");
}
console.log("PASS desktop update reminder, auto-download, relay preferences, busy guard, Store routing, fallback and diagnostics");

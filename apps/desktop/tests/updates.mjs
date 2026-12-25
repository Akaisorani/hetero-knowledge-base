// node apps/desktop/tests/updates.mjs
import assert from "node:assert/strict";
import { bindUpdates } from "../ui/updates.js";

async function fixture(store, failure = false) {
  const dom = {}, calls = [], storage = new Map();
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
  const api = { async invoke(op, {action, expected} = {}) {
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
      return {newer:!failure.current, source:store ? "store" : "github", version:"2.0.0", bytes:12345};
    }
    if (action === "download") {
      assert.equal(expected, "2.0.0");
      if (failure.download) throw failure.download;
      await app.onDownload?.();
    }
  }};
  await bindUpdates({api, $, app, choosePage: page => assert.equal(page, "general")});
  assert.equal($("update-source").hidden, store);
  assert.deepEqual(calls, ["channel", "check"]);
  return {calls, $, app, tasks};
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
console.log("PASS desktop update reminder, busy guard, Store routing, fallback and diagnostics");

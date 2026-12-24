// node apps/desktop/tests/updates.mjs
import assert from "node:assert/strict";
import { bindUpdates } from "../ui/updates.js";

async function fixture(store, failure = false) {
  const dom = {}, calls = [], storage = new Map(), app = {};
  const $ = id => dom[id] ??= {};
  globalThis.localStorage = {
    getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key)
  };
  globalThis.setInterval = (_, ms) => assert.equal(ms, 21600000);
  const api = { async invoke(op, {action, expected}) {
    assert.equal(op, "software_update");
    calls.push(action);
    if (action === "channel") return {store, current: "1.0.0"};
    if (action === "check") {
      if (failure === true) throw Error();
      if (failure.check) throw failure.check;
      return {newer:true, source:store ? "store" : "github", version:"2.0.0", bytes:12345};
    }
    if (action === "download") {
      assert.equal(expected, "2.0.0");
      if (failure.download) throw failure.download;
      app.busy = true; // a scan began during the download
    }
  }};
  await bindUpdates({api, $, app, choosePage: page => assert.equal(page, "general")});
  assert.equal($("update-source").hidden, store);
  assert.deepEqual(calls, ["channel", "check"]);
  return {calls, $, app};
}

{
  const {calls, $, app} = await fixture(false);
  assert.equal($("update-notice").hidden, false);
  $("update-later").onclick();
  assert.equal($("update-notice").hidden, true);
  await $("update-check").onclick();
  $("update-view").onclick();
  await $("update-install").onclick();
  assert.deepEqual(calls, ["channel", "check", "check", "download"]);
  app.busy = false;
  await $("update-install").onclick();
  assert.equal(calls.at(-1), "install");
}
{
  const {calls, $} = await fixture(true);
  await $("update-install").onclick();
  assert.deepEqual(calls, ["channel", "check", "install"]);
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
  await $("update-install").onclick();
  assert.equal($("update-description").textContent, "github package SHA256 ValueError");
  assert.equal(calls.at(-1), "download");
}
console.log("PASS desktop update reminder, busy guard, Store routing, fallback and diagnostics");

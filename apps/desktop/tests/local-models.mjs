// node apps/desktop/tests/local-models.mjs
import assert from "node:assert/strict";
import {bindLocalModels, progressText} from "../ui/local-models.js";

const elements = new Map(), calls = [], scheduled = [];
const node = (tag, textContent) => ({
  tag, textContent, children: [],
  append(...nodes) { this.children.push(...nodes); },
  replaceChildren() { this.children = []; },
  setAttribute(key, value) { this[key] = value; },
  removeAttribute(key) { delete this[key]; },
  set id(value) { elements.set(value, this); }
});
function $(id) {
  if (!elements.has(id)) elements.set(id, node("div"));
  return elements.get(id);
}
const panels = [node("div"), node("div")];
let send, resolve, reject;
globalThis.document = {querySelectorAll: () => panels};
globalThis.window = {__TAURI__: {event: {async listen(name, callback) {
  assert.equal(name, "model-progress");
  send = payload => callback({payload});
}}}};
const app = {
  defaults: {local_models: {vision: false, speech: true}},
  settings: {workspace: "work"},
  scheduleVision: workspace => scheduled.push(workspace)
};
const api = {invoke(command, {model, enabled}) {
  calls.push([command, model, enabled]);
  if (command === "set_local_model_enabled") return Promise.resolve();
  assert.equal(command, "prepare_local_model");
  if (model === "status") return Promise.resolve({e5: true, vision: false, speech: false});
  return new Promise((yes, no) => { resolve = yes; reject = no; });
}};
const models = await bindLocalModels({app, api, $, node});
await models.refresh();
assert.equal($("enable-e5").disabled, true);
assert.equal($("enable-vision").checked, false);
const work = $("install-vision").onclick();
const same = models.prepare("vision");
assert.equal(calls.length, 2);
send({model: "vision", stage: "download", bytes: 500, total: 1000});
assert.equal(panels[0].children[1].value, 500);
assert.equal(panels[1].children[1].max, 1000);
assert.match(progressText({stage: "download", bytes: 500, total: 1000}), /50%/);
send({model: "vision", stage: "verify"});
assert.equal(panels[0].children[1].value, undefined);
resolve({});
await Promise.all([same, work]);
assert.equal(models.enabled("vision"), true);
assert.deepEqual(scheduled, ["work"]);
assert.deepEqual(calls.at(-1), ["set_local_model_enabled", "vision", true]);
assert.equal(panels[1].hidden, true);
$("enable-speech").checked = false;
await $("enable-speech").onchange();
const failed = $("speech-prepare").onclick();
reject("offline");
await failed;
assert.equal(models.enabled("speech"), false);
assert.equal($("speech-status").textContent, "offline");
assert.equal($("install-speech").disabled, false);
send({model: "e5", stage: "download", bytes: 1000, total: 5000});
assert.equal(panels[0].hidden, false);
models.interrupted("e5", "cancelled");
assert.equal(panels[0].hidden, true);
console.log("PASS independent model downloads, byte progress, consent, retry and scan cancellation");

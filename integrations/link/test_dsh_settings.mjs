// Exercise the plugin's registered route without a real DSH session or user profile.
import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Readable } from "node:stream";
import { apply } from "../dsh/index.js";

const cwd = process.cwd();
const home = mkdtempSync(join(tmpdir(), "hkb-dsh-settings-"));
try {
  process.chdir(home);
  for (const key of Object.keys(process.env)) if (key.startsWith("HETEROKB_")) delete process.env[key];
  process.env.LOCALAPPDATA = home;
  process.env.HETEROKB_LINK = process.execPath;
  writeFileSync("desktop", `
    const request = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
    if (request.action !== "dsh-settings") process.exit(1);
    console.log(JSON.stringify({action: request.payload.action}));
  `);
  let route;
  apply({inject: (_, register) => register({
    effect: start => start(), webServer: {register: entry => { route = entry; }}
  })});
  assert.equal(route.path, "/api/heterokb/settings");
  const host = "127.0.0.1:3080";
  async function request(headers, action = "load", remoteAddress = "127.0.0.1") {
    const req = Readable.from([Buffer.from(JSON.stringify({action}))]);
    req.method = "POST";
    req.socket = {remoteAddress};
    req.headers = {host, "content-type":"application/json", ...headers};
    const res = {writeHead(status) {this.status = status;}, end(body) {this.body = JSON.parse(body);}};
    await route.handler(req, res);
    if (res.status === 200) assert.deepEqual(res.body, {action});
    return res.status;
  }
  const desktop = {"x-heterokb":"desktop-settings", cookie:"dsh-desktop-session=fixture"};
  const web = {"x-heterokb":"settings", origin:"http://" + host};
  assert.equal(await request(desktop), 200, "DSH Desktop session");
  assert.equal(await request(desktop, "save"), 200);
  assert.equal(await request({...desktop, cookie:"other=x; dsh-auth-local=fixture"}), 200);
  assert.equal(await request(web), 200);
  for (const cookie of [undefined, "", "dsh-desktop-session=", "other-dsh-desktop-session=x", "dsh-desktop-session-other=x"]) {
    assert.equal(await request({...desktop, cookie}), 403);
  }
  for (const headers of [desktop, web]) {
    assert.equal(await request({...headers, origin:"https://example.org"}), 403);
    assert.equal(await request({...headers, host:"example.org"}), 403);
    assert.equal(await request(headers, "load", "192.0.2.1"), 403);
  }
  assert.equal(await request({...desktop, "sec-fetch-site":"cross-site"}), 403);
  assert.equal(await request({...desktop, "x-heterokb":"settings"}), 403);
  assert.equal(await request({...web, origin:undefined}), 403);
  console.log("PASS DSH settings, current and legacy desktop sessions, same-origin Web and rejection cases");
} finally {
  process.chdir(cwd);
  rmSync(home, {recursive:true, force:true});
}

const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const fs = require("node:fs/promises");
const path = require("node:path");

module.exports = async function verifyRemote(page, scratch, cli, env) {
  const run = (args, input) => JSON.parse(execFileSync(cli, ["remote", ...args], {
    input, encoding: "utf8", timeout: 30000, windowsHide: true, env,
  }));
  const external = Boolean(process.env.KB_GUI_TEST_CREDENTIAL);
  const credential = external ? process.env.KB_GUI_TEST_CREDENTIAL : path.join(scratch, "gui-device.credential");
  const state = path.join(scratch, "host-state");
  const workspaceId = external ? process.env.KB_GUI_TEST_WORKSPACE : "desktop-test";
  assert.ok(workspaceId, "Provide the expected synthetic workspace ID");
  const sourceId = process.env.KB_GUI_TEST_SOURCE || "gui-source";
  let host, device;
  const connect = async () => {
    if (!(await page.locator("#remote-credential").isVisible())) await page.locator("#remote-import summary").click();
    await page.locator("#remote-credential").fill(credential);
    await page.locator("#remote-connect-form [type=submit]").click();
    await page.locator("#remote-state").filter({ hasText: workspaceId }).waitFor();
  };
  try {
    if (!external) {
      const data = path.join(scratch, "remote-workspace");
      await fs.mkdir(data);
      await fs.writeFile(path.join(data, ".knowledge-workspace"), "hetero-knowledge-base/workspace-v1\n");
      const profile = path.join(scratch, "server-profile.json");
      await fs.writeFile(profile, JSON.stringify({ version: 1, workspace_id: workspaceId, scope_id: "qa", principal_id: "gui-test",
        data_dir: data, allow_write: true, allow_excerpts: true, allow_memory: true, snapshot_sources: [sourceId] }));
      const invite = run(["invite", "--state", state, "--profile", profile]);
      host = spawn(cli, ["remote", "serve", "--state", state, "--listen", "127.0.0.1:0"], { stdio: ["ignore", "ignore", "pipe"], env, windowsHide: true });
      const lines = createInterface({ input: host.stderr });
      const startup = await once(lines, "line", { signal: AbortSignal.timeout(15000) });
      const address = startup[0].match(/127\.0\.0\.1:\d+/)?.[0];
      assert.ok(address, "Ephemeral test host did not announce a port: " + startup[0]);
      device = run(["pair", "--url", "http://" + address, "--host-id", invite.host_id, "--credential", credential], invite.code + "\n").device_id;
    }
    await page.locator('.nav-item[data-page="remote"]').click();
    await connect();
    if (!external) {
      assert.equal(await page.locator("#remote-write-panel").isVisible(), false);
      assert.equal(await page.locator("#remote-push-panel").isVisible(), false);
      run(["grant-write", "--state", state, "--device", device]);
      run(["grant-source", "--state", state, "--device", device, "--source-id", sourceId]);
      await connect();
    }
    const id = "gui-report-" + randomUUID();
    const statement = "Synthetic regression for " + id;
    await page.locator("#remote-record").fill(id);
    await page.locator("#remote-note").fill(statement);
    await page.locator("#remote-write-form [type=submit]").click();
    await page.locator("#remote-receipt").filter({ hasText: "版本 1" }).waitFor();
    await page.locator("#remote-receipt").getByRole("button", { name: "刷新任务状态" }).click();
    await page.waitForFunction(() => !document.getElementById("save-settings").disabled);
    const search = async query => {
      await page.locator("#remote-question").fill(query);
      await page.locator("#remote-search-form button.primary").click();
      await page.waitForFunction(() => !document.getElementById("save-settings").disabled);
    };
    await search(id);
    await page.locator("#remote-results").getByRole("button", { name: "读取证据" }).first().click();
    await page.locator("#remote-results").getByText(statement, { exact: true }).first().waitFor();
    const manifest = path.join(scratch, "push.json");
    const original = path.join(scratch, "client-proof.md");
    await fs.writeFile(original, "Snapshot evidence " + id);
    await fs.writeFile(manifest, JSON.stringify([{ op: "put", path: "client-proof.md" }]));
    await page.locator("#push-source").fill(sourceId);
    await page.locator("#push-root").fill(scratch);
    await page.locator("#push-manifest").fill(manifest);
    await page.locator("#push-revision").fill(process.env.KB_GUI_TEST_SOURCE_REVISION || "0");
    await page.locator("#remote-push-form [type=submit]").click();
    await page.locator("#push-receipt").filter({ hasText: "published" }).waitFor();
    assert.equal(await fs.readFile(original, "utf8"), "Snapshot evidence " + id);
    await search("Snapshot evidence " + id);
    await page.locator("#remote-results").getByRole("button", { name: "读取证据" }).first().click();
    await page.locator("#remote-results").getByText("Snapshot evidence " + id, { exact: true }).first().waitFor();
    let memory = false;
    if (await page.locator("#remote-memory-panel").isVisible()) {
      const evidence = run(["call", "--credential", credential, "--tool", "search_knowledge"],
        JSON.stringify({ query: "Snapshot evidence " + id })).citations.find(row => row.object_id.startsWith("snapshot:"));
      assert.ok(evidence);
      const memoryId = "gui-memory-" + randomUUID();
      const memoryText = "A versioned desktop memory " + memoryId;
      await page.locator("#remote-memory-id").fill(memoryId);
      await page.locator("#remote-memory-title").fill("Synthetic desktop memory");
      await page.locator("#remote-memory-body").fill(memoryText);
      await page.locator("#remote-memory-visibility").selectOption("project");
      await page.locator("#remote-memory-evidence").fill(`${evidence.object_id}@${evidence.file_version}`);
      await page.locator("#remote-memory-write [type=submit]").click();
      await page.locator("#remote-memory-receipt").filter({ hasText: "版本 1" }).waitFor();
      await page.locator("#remote-memory-query").fill(memoryId);
      await page.locator("#remote-memory-search [type=submit]").click();
      const results = page.locator("#remote-memory-results");
      await results.getByRole("button", { name: "读取证据" }).click();
      await results.getByRole("button", { name: `${evidence.object_id} · 版本 ${evidence.file_version}` }).click();
      await results.getByText("Snapshot evidence " + id, { exact: true }).waitFor();
      await page.locator("#remote-memory-action").selectOption("retract");
      await page.locator("#remote-memory-write [type=submit]").click();
      await page.locator("#remote-memory-receipt").filter({ hasText: "版本 2" }).waitFor();
      await page.locator("#remote-memory-search [type=submit]").click();
      await results.getByText("未找到可见的当前记忆。").waitFor();
      memory = true;
    }
    if (!external) {
      run(["revoke", "--state", state, "--device", device]);
      await search(id);
      assert.equal(await page.locator("#remote-results").innerText(), "");
      assert.equal(await page.locator("#notice").evaluate(el => el.classList.contains("error")), true);
    }
    return { status: "PASS", workspace_id: workspaceId, route: external ? "paired-test-host" : "Windows-loopback",
      pairing_and_live_revoke: !external, write_read_job: true, source_push_read_back: true, memory };
  } finally {
    if (host && host.exitCode === null && !host.signalCode) {
      const finished = once(host, "exit");
      host.kill();
      await finished;
    }
  }
};

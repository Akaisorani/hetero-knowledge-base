const assert = require("node:assert/strict");
const { execFileSync, spawnSync } = require("node:child_process");
const fs = require("node:fs/promises");
const net = require("node:net");
const path = require("node:path");

module.exports = async function verifyMcp(page, scratch, cli, env, restartApp) {
  const workspace = {};
  for (const name of ["ALPHA", "BETA"]) {
    const source = path.join(scratch, name + "-source");
    workspace[name] = path.join(scratch, name + "-workspace");
    await fs.mkdir(source);
    await fs.writeFile(path.join(source, "decision.md"), `SECRET_${name} approved three retries.`);
    execFileSync(cli, ["ingest", "--root", source, "--data-dir", workspace[name], "--embedding", "test"],
      { env, windowsHide: true, timeout: 45000 });
  }
  const go = name => page.locator(`.nav-item[data-page="${name}"]`).click();
  const selectWorkspace = async name => {
    await go("library");
    await page.locator("#workspace-field").fill(workspace[name]);
    await page.locator("#save-settings").click();
    await page.locator("#notice").filter({ hasText: "设置已保存" }).waitFor();
    await go("plugins");
    await page.locator("#mcp-add").waitFor();
  };
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", { configurable: true,
    value: { writeText: async text => { window.mcpTestClipboard = text; } } }));
  await selectWorkspace("ALPHA");
  const portProbe = net.createServer();
  await new Promise(resolve => portProbe.listen(0, "127.0.0.1", resolve));
  const { port } = portProbe.address();
  await new Promise(resolve => portProbe.close(resolve));
  const url = `http://127.0.0.1:${port}/mcp`;
  const listenStatus = page.locator("#mcp-status");
  await listenStatus.filter({ hasText: "服务已停止" }).waitFor();
  assert.equal(await page.locator("#mcp-lan").isChecked(), false);
  await page.locator("#mcp-port").fill(String(port));
  const start = async () => {
    await page.locator("#mcp-start").click();
    await listenStatus.filter({ hasText: "服务运行中" }).waitFor();
  };
  const stop = async () => {
    await page.locator("#mcp-stop").click();
    await listenStatus.filter({ hasText: "服务已停止" }).waitFor();
    await assert.rejects(fetch(url));
  };
  await start();
  assert.equal(await page.locator("#mcp-url").inputValue(), url);
  const issue = async (name, library, write) => {
    await page.locator("#mcp-add").click();
    await page.locator("#mcp-device-name").fill(name);
    assert.equal(await page.locator("#mcp-workspace").inputValue(), workspace[library]);
    assert.equal(await page.locator("#mcp-permission").inputValue(), "read");
    assert.equal(await page.locator("#mcp-project").inputValue(), "");
    await page.locator("#mcp-project").selectOption("all");
    if (write) await page.locator("#mcp-permission").selectOption("write");
    await page.getByRole("button", { name: "生成凭据" }).click();
    const row = page.locator(".mcp-device").filter({ hasText: name });
    await row.waitFor();
    return row;
  };
  const copy = async (row, target) => {
    await page.evaluate(() => { window.mcpTestClipboard = null; });
    await row.getByRole("button", { name: `复制 ${target} 配置` }).click();
    await page.waitForFunction(() => typeof window.mcpTestClipboard === "string");
    const copied = await page.evaluate(() => window.mcpTestClipboard);
    assert.ok(!await row.textContent().then(text => text.includes("Bearer")));
    return copied;
  };
  const rpc = async (address, header, method, params = {}, status = 200) => {
    const response = await fetch(address, { method: "POST",
      headers: { "Content-Type": "application/json", Authorization: header },
      body: JSON.stringify({ jsonrpc: "2.0", id: "fixture", method, params }) });
    assert.equal(response.status, status);
    return response.json();
  };
  const tool = async (header, name, args, address = url) =>
    (await rpc(address, header, "tools/call", { name, arguments: args })).result;
  const search = (header, name, address) =>
    tool(header, "search_knowledge", { query: `SECRET_${name}`, retrieval_mode: "lexical", graph: false }, address);
  const canWrite = async (header) =>
    (await rpc(url, header, "tools/list")).result.tools.some(tool => tool.name === "apply_knowledge_change");
  let reader = await issue("只读设备", "ALPHA", false);
  const toml = await copy(reader, "Codex");
  assert.ok(toml.includes("[mcp_servers.heterokb-remote]") && toml.includes(url));
  const readAuth = toml.match(/Authorization = "(Bearer [a-f0-9]{64})"/)?.[1];
  assert.ok(readAuth);
  assert.equal(await canWrite(readAuth), false);
  const alpha = (await search(readAuth, "ALPHA")).structuredContent.citations[0];
  assert.match(alpha.excerpt, /SECRET_ALPHA/);
  assert.deepEqual((await search(readAuth, "BETA")).structuredContent.citations, []);
  const evidence = { object_id: alpha.object_id, file_version: alpha.file_version };
  const original = (await tool(readAuth, "get_evidence", evidence)).structuredContent;
  assert.match(original.excerpt, /SECRET_ALPHA/);
  const change = { kind: "record.put", record_id: "gui-proof", expected_revision: 0,
    idempotency_key: "gui-record", text: "GUI MCP note" };
  assert.equal((await tool(readAuth, "apply_knowledge_change", change)).isError, true);
  await reader.getByRole("combobox").selectOption("write");
  await reader.getByRole("button", { name: "保存权限" }).click();
  await page.locator("#mcp-result").filter({ hasText: "已设为读写" }).waitFor();
  assert.equal(await canWrite(readAuth), true);
  assert.equal((await tool(readAuth, "apply_knowledge_change", change)).structuredContent.revision, 1);
  await reader.getByRole("combobox").selectOption("read");
  await reader.getByRole("button", { name: "保存权限" }).click();
  await page.locator("#mcp-result").filter({ hasText: "已设为只读" }).waitFor();
  assert.equal(await canWrite(readAuth), false);

  await selectWorkspace("BETA");
  const writer = await issue("读写设备", "BETA", true);
  const config = JSON.parse(await copy(writer, "Claude Code")).mcpServers["heterokb-remote"];
  assert.equal(config.url, url);
  assert.equal(config.type, "http");
  const writeAuth = config.headers.Authorization;
  assert.ok(writeAuth && writeAuth !== readAuth);
  assert.match((await search(writeAuth, "BETA")).structuredContent.citations[0].excerpt, /SECRET_BETA/);
  assert.deepEqual((await search(writeAuth, "ALPHA")).structuredContent.citations, []);
  assert.equal((await tool(writeAuth, "apply_knowledge_change", change)).structuredContent.revision, 1);
  const clientChecks = {};
  if (process.env.KB_MCP_REAL_CODEX) {
    const response = spawnSync("python", ["-B", path.resolve("crates/agent-bridge/tests/codex_model.py"),
      "--http-fixture-stdin", "--codex", process.env.KB_MCP_REAL_CODEX], {
      encoding: "utf8", timeout: 90000, windowsHide: true,
      input: JSON.stringify({ server_name: "heterokb-remote", server_config: toml,
        allow_write: false, calls: [["get_evidence", evidence]], expected: [["SECRET_ALPHA"]] }),
    });
    assert.equal(response.status, 0, (response.stderr || "").replaceAll(readAuth, "[redacted]"));
    clientChecks.codex = JSON.parse(response.stdout).status === "PASS";
  }
  if (process.env.KB_MCP_REAL_CLAUDE) {
    const home = path.join(scratch, "claude-mcp-client");
    await fs.mkdir(home);
    const personalConfig = path.join(home, ".claude.json");
    try {
      await fs.writeFile(personalConfig, JSON.stringify({ mcpServers: { "heterokb-remote": config } }));
      const response = spawnSync(process.env.KB_MCP_REAL_CLAUDE, ["mcp", "list"], {
        cwd: home, encoding: "utf8", timeout: 30000, windowsHide: true,
        env: { ...env, HOME: home, USERPROFILE: home, CLAUDE_CONFIG_DIR: home,
          CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1", DISABLE_AUTOUPDATER: "1" },
      });
      assert.equal(response.status, 0, (response.stderr || "").replaceAll(writeAuth, "[redacted]"));
      assert.match(response.stdout.replaceAll(writeAuth, "[redacted]"), /heterokb-remote[^\n]*[Cc]onnected/);
      clientChecks.claude_code = true;
    } finally {
      await fs.unlink(personalConfig);
    }
  }
  const stored = await fs.readFile(path.join(env.LOCALAPPDATA, "com.heterokb.desktop", "mcp-server", "access", "devices.sqlite3"));
  assert.ok(!stored.includes(Buffer.from(writeAuth.slice(7))), "Windows writes no plaintext token to the database");
  await stop();

  await page.locator("#mcp-lan").check();
  const localIp = await page.locator("#mcp-ip").inputValue();
  let lan = false;
  if (localIp) {
    await start();
    const lanUrl = await page.locator("#mcp-url").inputValue();
    assert.equal(new URL(lanUrl).hostname, localIp);
    assert.match((await search(writeAuth, "BETA", lanUrl)).structuredContent.citations[0].excerpt, /SECRET_BETA/);
    assert.equal((await fetch(new URL("/v1/info", lanUrl))).status, 404);
    lan = true;
    await stop();
    assert.equal(await page.locator("#mcp-lan").isChecked(), true);
    await page.locator("#mcp-lan").uncheck();
  }
  await start();
  assert.equal(await canWrite(writeAuth), true);
  await writer.getByRole("button", { name: "撤销", exact: true }).click();
  await page.locator("#mcp-revoke-dialog").getByRole("button", { name: "撤销凭据" }).click();
  await writer.getByText("已撤销", { exact:true }).waitFor();
  await rpc(url, writeAuth, "tools/list", {}, 401);
  const preview = writer.getByText("预览清理");
  await preview.click();
  await page.locator("#mcp-cleanup-dialog[open]").waitFor();
  assert.match(await page.locator("#mcp-cleanup-count").innerText(),/1 条请求回执/);
  await page.keyboard.press("Escape");
  await preview.click();
  await page.getByRole("button", {name:"确认清理"}).click();
  await page.locator("#mcp-result").filter({hasText:"已清理"}).waitFor();
  await preview.click();
  await page.locator("#mcp-result").filter({hasText:"没有可清理"}).waitFor();
  assert.equal(await canWrite(readAuth), false);
  assert.match((await search(readAuth, "ALPHA")).structuredContent.citations[0].excerpt, /SECRET_ALPHA/);
  await stop();
  await start();
  const reopened = await restartApp(async () => assert.rejects(fetch(url)));
  await reopened.locator('.nav-item[data-page="plugins"]').click();
  await reopened.locator("#mcp-status").filter({ hasText: "服务已停止" }).waitFor();
  assert.equal(await reopened.locator("#mcp-port").inputValue(), String(port));
  await reopened.locator(".mcp-device").filter({ hasText: "读写设备" }).getByText("已撤销").waitFor();
  await reopened.locator("#mcp-start").click();
  await reopened.locator("#mcp-status").filter({ hasText: "服务运行中" }).waitFor();
  assert.equal(await canWrite(readAuth), false);
  await rpc(url, writeAuth, "tools/list", {}, 401);
  await reopened.locator("#mcp-stop").click();
  await reopened.locator("#mcp-status").filter({ hasText: "服务已停止" }).waitFor();
  return { status: "PASS", start_stop_restart: true, two_workspace_grants: true, readback: true,
    write_upgrade_downgrade: true, revoked_denied: true, copied_codex_and_claude: true,
    dpapi_no_plaintext: true, lan_private_endpoint: lan, desktop_exit_stops_service: true,
    cleanup_verified: true, credentials_survive_desktop_restart: true, clientChecks };
};

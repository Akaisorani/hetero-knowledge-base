// Windows WebView2 end-to-end check. Start from the repository root with Playwright on NODE_PATH.
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { createHash, randomUUID } = require("node:crypto");
const fs = require("node:fs/promises");
const { createReadStream } = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");
const { chromium } = require("playwright");

function samplePdf() {
  const pages = ["Project introduction.", "EXACTPDF marker describes the copper checksum."];
  const objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [4 0 R 6 0 R] /Count 2 >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"];
  for (const text of pages) {
    const contents = "BT /F1 12 Tf 36 650 Td (" + text + ") Tj ET";
    objects.push("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 540 720] /Resources << /Font << /F1 3 0 R >> >> /Contents " + (objects.length + 2) + " 0 R >>",
      "<< /Length " + contents.length + " >>\nstream\n" + contents + "\nendstream");
  }
  let pdf = "%PDF-1.4\n";
  const offsets = [];
  for (const [i, object] of objects.entries()) {
    offsets.push(pdf.length);
    pdf += (i + 1) + " 0 obj\n" + object + "\nendobj\n";
  }
  const xref = pdf.length;
  return pdf + "xref\n0 " + (objects.length + 1) + "\n0000000000 65535 f \n" +
    offsets.map(offset => String(offset).padStart(10, "0") + " 00000 n \n").join("") +
    "trailer\n<< /Size " + (objects.length + 1) + " /Root 1 0 R >>\nstartxref\n" + xref + "\n%%EOF\n";
}

async function main() {
  const repo = process.cwd();
  const upgrade = process.argv.includes("--upgrade-prepare") ? "prepare" : process.argv.includes("--upgrade-check") ? "check" : null;
  const onlineFirst = process.argv.includes("--online-first");
  const watchHost = process.argv.includes("--watch-host");
  const proactive = process.argv.includes("--proactive");
  const scratch = upgrade ? path.resolve(process.env.KB_GUI_UPGRADE_DIR) : await fs.mkdtemp(path.join(repo, ".local", "desktop-071-"));
  if (upgrade) {
    assert.equal(path.dirname(scratch), path.join(repo, ".local"));
    assert.equal(await fs.readFile(path.join(scratch, ".desktop-upgrade-test"), "utf8"), "hetero-kb-upgrade");
  }
  const workspace = path.join(scratch, "workspace");
  const alpha = path.join(scratch, "项目 甲");
  const beta = path.join(scratch, "项目 乙");
  const report = { workspace };
  const originalText = "ALPHA_DOCUMENT budget permits three attempts.";
  const changedText = "ALPHA_DOCUMENT budget permits one attempt.";
  const inputs = new Map([
    [path.join(alpha, "decision.txt"), originalText],
    [path.join(alpha, "proof.pdf"), samplePdf()],
    [path.join(alpha, "room.json"), JSON.stringify({ conversations: [{ conv_id: "team", title: "项目组", messages: [
      { message_id: "m-101", role: "member", content: "IMCHECK selects the silver cartridge." },
    ] }] })],
    [path.join(alpha, "skip.xyz"), "Unsupported extension."],
    [path.join(beta, "decision.txt"), "BETA_DOCUMENT defines eight retries."],
  ]);
  const preferenceText = "I enjoy listening to history podcasts during my commute.";
  const proactiveDomain = "项目文档用 ALPHA 指代试运行。";
  const receivedProactiveContexts = [];
  if (proactive) inputs.set(path.join(alpha, "room.json"), JSON.stringify({ conversations: [
    { conv_id: "team", title: "Synthetic preferences", messages: [{ message_id: "m-101", role: "user", author_id: "fixture-author",
      created_at: "2026-11-20T18:00:00Z", content: preferenceText }] },
  ] }));
  if (!upgrade) {
    await Promise.all([fs.mkdir(alpha), fs.mkdir(beta)]);
    await Promise.all([...inputs].map(([file, text]) => fs.writeFile(file, text)));
  }
  const digest = text => createHash("sha256").update(text).digest("hex");
  const desktop = process.env.KB_DESKTOP_EXE || path.join(repo, "target", "desktop", "debug", "kb-desktop.exe");
  const bundled = Boolean(process.env.KB_DESKTOP_EXE);
  const env = {
    ...process.env, KB_DESKTOP_RUNTIME: process.env.KB_DESKTOP_RUNTIME || (bundled ? path.join(path.dirname(desktop), "runtime") : path.join(repo, "target", "debug")),
    KB_LLM_PROFILE: "desktop-071-" + randomUUID(), WEBVIEW2_USER_DATA_FOLDER: path.join(scratch, "webview"),
    HTTPS_PROXY: "http://127.0.0.1:9", HTTP_PROXY: "http://127.0.0.1:9", NO_PROXY: "127.0.0.1,localhost",
  };
  if (!upgrade) env.LOCALAPPDATA = path.join(scratch, "isolated-appdata");
  const packagedRuntime = bundled ? path.join(path.dirname(desktop), "runtime") : env.KB_DESKTOP_RUNTIME;
  if (bundled) {
    for (const name of ["KB_DESKTOP_PROJECT", "KB_DESKTOP_RUNTIME", "OPENSSL_DIR", "OPENSSL_ROOT_DIR",
      "CARGO_HOME", "RUSTUP_HOME", "PYTHONPATH", "VSINSTALLDIR", "VCToolsInstallDir", "ORT_DYLIB_PATH"]) delete env[name];
    const systemRoot = env.SystemRoot || env.SYSTEMROOT;
    env.PATH = [systemRoot, path.join(systemRoot, "System32")].join(";");
  } else env.KB_DESKTOP_PROJECT = repo;
  for (const key of ["KB_ENGINE_MANIFEST", "KB_LLM_API_KEY", "DEEPSEEK_API_KEY", "KB_LLM_API_URL", "KB_LLM_PROTOCOL", "KB_LLM_MODEL"]) delete env[key];
  let child, browser, page, remoteHost, imInbox;
  let modelServer;
  let modelRequests = 0;
  let firstFactRequest;
  let releaseFactRequest;
  const assets = new Map([["/onnx/model.onnx", ["model.onnx", 470268510]], ["/tokenizer.json", ["tokenizer.json", 17082730]]]);
  if (onlineFirst) {
    modelServer = http.createServer((request, response) => {
      const asset = assets.get(request.url.split("?")[0]);
      const range = /^bytes=(\d+)-(\d+)$/.exec(request.headers.range ?? "");
      if (!asset || !range) return response.writeHead(400).end();
      const [file, size] = asset;
      const start = Number(range[1]), end = Number(range[2]);
      if (start > end || end >= size) return response.writeHead(416).end();
      modelRequests++;
      response.writeHead(206, { "Content-Range": `bytes ${start}-${end}/${size}`, "Content-Length": end - start + 1 });
      createReadStream(path.join(repo, ".local", "models", "multilingual-e5-small", file), { start, end }).pipe(response);
    });
    await new Promise(resolve => modelServer.listen(0, "127.0.0.1", resolve));
    env.HETEROKB_E5_TEST_ORIGIN = "http://127.0.0.1:" + modelServer.address().port;
  }
  if (proactive) {
    let admitRequest;
    firstFactRequest = new Promise(resolve => { admitRequest = resolve; });
    const release = new Promise(resolve => { releaseFactRequest = resolve; });
    modelServer = http.createServer(async (request, response) => {
      let body = "";
      for await (const part of request) body += part;
      const payload = JSON.parse(body);
      const input = JSON.parse(payload.messages.at(-1).content);
      receivedProactiveContexts.push(input.domain_context);
      modelRequests++;
      admitRequest();
      await release;
      const objects = input.objects.map(({ object_id, text }) => ({
        object_id,
        entities: text.includes(originalText) ? [{ name: "ALPHA_DOCUMENT", kind: "document", quote: originalText, confidence: 0.95 }] : [],
        relations: [],
        claims: text.includes(preferenceText) ? [{ kind:"preference", topic:"commute_audio", value:"history podcasts", quote:preferenceText, confidence:0.95 }] : [],
      }));
      response.setHeader("Content-Type", "application/json");
      response.end(JSON.stringify({ choices: [{ finish_reason: "stop", message: { content: JSON.stringify({ objects }) } }] }));
    });
    await new Promise(resolve => modelServer.listen(0, "127.0.0.1", resolve));
    env.KB_LLM_API_KEY = "local-mock-no-external-service";
    env.KB_LLM_API_URL = `http://127.0.0.1:${modelServer.address().port}/v1`;
    env.KB_LLM_PROTOCOL = "chat_completions";
    env.KB_LLM_MODEL = "fixture-model";
  }
  const errors = [];
  const launch = async () => {
    const server = net.createServer();
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    const port = server.address().port;
    await new Promise(resolve => server.close(resolve));
    env.WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = "--remote-debugging-port=" + port + " --remote-debugging-address=127.0.0.1";
    child = spawn(desktop, [], { cwd: bundled ? scratch : repo, env, stdio: "ignore", windowsHide: true });
    browser = null;
    for (let i = 0; i < 300; i++) {
      if (child.exitCode !== null) throw Error("Desktop closed during startup");
      try {
        const version = await (await fetch("http://127.0.0.1:" + port + "/json/version")).json();
        browser = await chromium.connectOverCDP(version.webSocketDebuggerUrl, { timeout: 2000 });
        break;
      } catch { /* WebView is starting */ }
      await new Promise(r => setTimeout(r, 100));
    }
    assert.ok(browser, "WebView debugging endpoint did not become ready");
    const context = browser.contexts()[0];
    page = context.pages()[0] || await context.waitForEvent("page");
    page.on("pageerror", error => errors.push(String(error)));
    page.setDefaultTimeout(90000);
    // Observe the clipboard payload without overwriting the user's system clipboard.
    await context.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
        writeText: async value => { window.testClipboard = value; },
      } });
    });
  };
  const waitIdle = () => page.waitForFunction(() => !document.getElementById("save-settings").disabled);
  const clickNav = name => page.locator('.nav-item[data-page="' + name + '"]').click();
  const search = async query => {
    await page.locator("#question").fill(query);
    await page.locator("#search-form [type=submit]").click();
    await waitIdle();
  };
  const row = root => page.locator(".source-row").filter({ has: page.getByText(root, { exact: true }) });
  const openPreview = async (query, filename, expected) => {
    await search(query);
    const result = page.locator(".evidence-item").filter({ hasText: filename }).filter({ hasText: expected }).first();
    await result.getByRole("button", { name: "核对原文" }).click();
    await page.locator("#evidence-dialog[open]").waitFor();
    const location = await page.locator("#evidence-location").innerText();
    assert.ok((await page.locator("#evidence-text").innerText()).includes(expected));
    await page.locator("#evidence-dialog").getByRole("button", { name: "关闭" }).click();
    return location;
  };
  const close = async () => {
    const running = () => child && child.exitCode === null && !child.signalCode;
    if (running()) {
      // Send WM_CLOSE to the specific process started by this test, allowing WebView to flush its settings.
      execFileSync("powershell.exe", ["-NoProfile", "-Command", "(Get-Process -Id " + child.pid + ").CloseMainWindow()"], { windowsHide: true, stdio: "ignore" });
      for (let i = 0; i < 60 && running(); i++) await new Promise(r => setTimeout(r, 100));
    }
    await browser?.close().catch(() => {});
    if (running()) {
      const exited = new Promise(r => child.once("exit", r));
      child.kill(); await exited;
    }
  };
  try {
    await launch();
    if (upgrade === "prepare") {
      await page.locator('.nav-item[data-page="library"]').waitFor();
      await clickNav("library");
      await fs.mkdir(alpha);
      await fs.writeFile(path.join(alpha, "upgrade.txt"), "UPGRADE_CANARY original source text.");
      await page.locator("#workspace-field").fill(workspace);
      if (await page.locator('[data-page="sources"]').count()) {
        await page.locator("#save-settings").click();
        await clickNav("sources");
      }
      await page.locator("#source-field").fill(alpha);
      if (!(await page.locator('[data-page="sources"]').count())) await page.locator("#save-settings").click();
      await page.locator("#ingest").click();
      await page.locator("#index-status").filter({ hasText: /384/ }).waitFor({ state: "attached" });
      const worker = path.join(packagedRuntime, "kb.exe");
      const bundle = JSON.parse(execFileSync(worker, ["search", "UPGRADE_CANARY", "--baseline", "--top-k", "1", "--limit", "1", "--data-dir", workspace],
        { env, cwd: scratch, encoding: "utf8", windowsHide: true, timeout: 90000 }));
      const hit = bundle.evidence[0];
      assert.ok(hit.object_id && hit.source.version === 1);
      await fs.writeFile(path.join(scratch, "old-citation.json"), JSON.stringify({ id: hit.object_id, version: hit.source.version, hash: hit.source.file_hash, generation: bundle.generation }));
      console.log("PREPARED " + (await page.locator(".version").innerText()));
      return;
    }
    await page.waitForSelector('body[data-ready="true"]');
    if (process.env.KB_GUI_EXPECT_VERSION) {
      assert.equal(await page.locator(".version").innerText(), process.env.KB_GUI_EXPECT_VERSION);
    }
    if (process.argv.includes("--market")) {
      await fs.mkdir(workspace);
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("market");
      await page.locator("#market-installed").getByText("尚未安装插件。").waitFor();
      await page.locator("#market-catalog").fill(process.env.KB_GUI_MARKET_CATALOG);
      await page.locator("#market-query").fill("handbook");
      await page.locator("#market-form").getByRole("button", { name: "搜索" }).click();
      await page.locator("#market-results").getByRole("button", { name: "安装 1.0.1" }).click();
      const installed = page.locator("#market-installed");
      await installed.getByText("demo.handbook · 1.0.1").waitFor();
      await waitIdle();
      const authorize = installed.getByRole("button", { name: "授权当前工作区" });
      await authorize.click();
      await page.locator("#market-status").filter({ hasText: "请先确认信任" }).waitFor();
      await page.locator("#market-trust").check();
      await authorize.click();
      await installed.getByText(/当前工作区已授权/).waitFor();
      await waitIdle();
      await page.locator("#market-results").getByRole("button", { name: "安装 1.0.2" }).click();
      await installed.getByText("demo.handbook · 1.0.2").waitFor();
      await waitIdle();
      await installed.getByRole("button", { name: "回滚至 1.0.1" }).click();
      await installed.getByText("demo.handbook · 1.0.1").waitFor();
      await installed.getByText(/当前工作区已授权/).waitFor();
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({ status: "PASS", market: true, install: true, authorization: true, update: true, rollback: true }));
      return;
    }
    const pickNarrowSearch = async () => {
      if (await page.locator("#search-range").count()) await page.locator("#search-range").selectOption("small");
      else {
        await page.locator("#graph-settings").evaluate(details => { details.open = true; });
        await page.locator("#hops").selectOption("0");
      }
    };
    if (process.argv.includes("--domain-context")) {
      const changeWorkspace = async directory => {
        await clickNav("library");
        await page.locator("#workspace-field").fill(directory);
        await page.locator("#save-settings").click();
        await waitIdle();
        await clickNav("llm");
        await page.locator("#domain-save:enabled").waitFor();
      };
      const context = "灰度窗口指周二的合成验收时段。";
      await changeWorkspace(workspace);
      await page.locator("#domain-text").fill(context);
      await page.locator("#domain-save").click();
      await page.locator("#domain-status").filter({ hasText: "已保存" }).waitFor();
      await waitIdle();
      await changeWorkspace(path.join(scratch, "other-workspace"));
      assert.equal(await page.locator("#domain-text").inputValue(), "");
      await changeWorkspace(workspace);
      assert.equal(await page.locator("#domain-text").inputValue(), context);
      await page.locator("#domain-text").fill("");
      await page.locator("#domain-save").click();
      await page.locator("#domain-status").filter({ hasText: "已清空" }).waitFor();
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({status:"PASS", domain_context: true, workspace_isolation: true}));
      return;
    }
    if (process.argv.includes("--capture-settings")) {
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await clickNav("sources");
      await page.locator("#source-field").fill(alpha);
      await page.locator("#ingest").click();
      await page.locator("#search-page").waitFor();
      await waitIdle();
      await clickNav("plugins");
      await page.locator("#host-capture-status").filter({ hasText: "启用后保存" }).waitFor();
      const profile = path.join(env.LOCALAPPDATA, "com.heterokb.desktop", "agent-connection.json");
      const readProfile = async () => JSON.parse(await fs.readFile(profile, "utf8"));
      assert.equal((await readProfile()).auto_capture_root, undefined);
      await page.locator("#host-capture-root").fill(alpha);
      await page.locator("#host-capture-enable").click();
      await page.locator("#host-capture-status").filter({ hasText: "已启用" }).waitFor();
      assert.match((await readProfile()).auto_capture_root, /项目 甲$/);
      const hooks = path.join(alpha, ".codex", "hooks.json");
      await page.locator("#host-capture-codex").click();
      await page.locator("#host-capture-result").filter({ hasText: "/hooks" }).waitFor();
      const generated = JSON.parse(await fs.readFile(hooks, "utf8"));
      assert.match(generated.hooks.UserPromptSubmit[0].hooks[0].commandWindows, /--agent-capture codex/);
      assert.match(generated.hooks.PostToolUse[0].matcher, /apply_patch/);
      assert.ok(generated.hooks.PreToolUse);
      const previousHooks = structuredClone(generated);
      delete previousHooks.hooks.PreToolUse;
      previousHooks.hooks.PostToolUse[0].matcher = "Bash|exec_command|shell_command";
      previousHooks.hooks.PostToolUse[0].hooks[0].async = true;
      previousHooks.hooks.Stop[0].hooks[0].async = true;
      await fs.writeFile(hooks, JSON.stringify(previousHooks));
      await page.locator("#host-capture-codex").click();
      await waitIdle();
      assert.deepEqual(JSON.parse(await fs.readFile(hooks, "utf8")), generated);
      const external = '{"hooks":{"Stop":[]}}';
      await fs.writeFile(hooks, external);
      await page.locator("#host-capture-codex").click();
      await page.locator("#notice").filter({ hasText: "项目已有 Codex 钩子" }).waitFor();
      assert.equal(await fs.readFile(hooks, "utf8"), external);
      await page.locator("#host-revoke").click();
      await page.locator("#host-state").filter({ hasText: "已暂停" }).waitFor();
      await assert.rejects(fs.stat(profile), { code: "ENOENT" });
      await page.locator("#host-resume").click();
      await page.locator("#host-capture-status").filter({ hasText: "已启用" }).waitFor();
      assert.match((await readProfile()).auto_capture_root, /项目 甲$/);
      await page.locator("#host-capture-disable").click();
      await page.locator("#host-capture-result").filter({ hasText: "已关闭" }).waitFor();
      assert.equal((await readProfile()).auto_capture_root, undefined);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({ status: "PASS", capture_gui: true, codex_config_preserved: true, pause_resume: true }));
      return;
    }
    if (process.argv.includes("--im-inbox")) {
      const integration = path.join(repo, "integrations", "im");
      const examples = path.join(integration, "examples");
      const root = path.join(scratch, "realtime");
      const token = randomUUID() + randomUUID();
      const senderEnv = { ...env, HETEROKB_IM_QQ_TOKEN: token, HETEROKB_IM_WECHAT_TOKEN: randomUUID() + randomUUID() };
      const { sendImEvent } = await import("../../../integrations/im/send-event.mjs");
      const event = JSON.parse(await fs.readFile(path.join(examples, "qq-message.json"), "utf8"));
      const withdrawal = JSON.parse(await fs.readFile(path.join(examples, "qq-withdrawal.json"), "utf8"));
      imInbox = spawn(process.env.KB_TEST_PYTHON || "python", [
        "-B", path.join(integration, "inbox.py"), "--directory", root,
        "--config", path.join(examples, "senders.json"), "--port", "0",
      ], { env: senderEnv, stdio: ["ignore", "pipe", "inherit"], windowsHide: true });
      const endpoint = await new Promise((resolve, reject) => {
        imInbox.once("error", reject);
        imInbox.once("exit", code => reject(Error(`IM inbox exited with ${code}`)));
        imInbox.stdout.once("data", data => resolve(data.toString("utf8").trim()));
      });
      const send = (body) => sendImEvent(body, { endpoint, token });
      event.event.message.text = "IMLIVE first approved bot message.";
      assert.equal((await send(event)).status, "stored");
      const filename = (await fs.readdir(root)).find(file => file.endsWith(".json"));
      await clickNav("library");
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await clickNav("sources");
      await page.locator("#source-field").fill(root);
      await page.getByText("限定聊天导出的会话", { exact: true }).click();
      await page.locator("#im-file").fill(path.join(root, filename));
      await page.locator("#im-preview").click();
      await page.locator("#im-list label").filter({ hasText: "1 条事件" }).locator("input").check();
      await page.locator("#ingest").click();
      await page.locator("#search-page").waitFor();
      await waitIdle();
      await page.locator("#retrieval-mode").selectOption("lexical");
      await pickNarrowSearch();
      assert.match(await openPreview("IMLIVE", filename, "IMLIVE"), /消息 msg-101.*版本 1/);
      await clickNav("sources");
      await page.locator("#watch-field").check();
      const watcher = page.locator("#watch-status");
      await watcher.filter({ hasText: "监控 1 个来源" }).waitFor({ timeout: 15000 });
      const later = structuredClone(event);
      later.event.message_id = "msg-102";
      later.event.message.text = "IMUPDATE second approved bot message.";
      assert.equal((await send(later)).status, "stored");
      await watcher.filter({ hasText: "已发布第 2 代" }).waitFor({ timeout: 20000 });
      await clickNav("search");
      assert.match(await openPreview("IMUPDATE", filename, "IMUPDATE"), /消息 msg-102.*版本 2/);
      await clickNav("sources");
      assert.equal((await send(withdrawal)).status, "stored");
      await watcher.filter({ hasText: "已发布第 3 代" }).waitFor({ timeout: 20000 });
      await clickNav("search");
      await search("IMLIVE");
      assert.equal(await page.locator(".evidence-item").count(), 0);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({ status: "PASS", real_http_inbox: true, watched_message_and_withdrawal: true, scoped_citations: true }));
      return;
    }
    if (process.argv.includes("--im-connector")) {
      const filename = "wechat.jsonl";
      const exportFile = path.join(alpha, filename);
      const conversation = (name, key, content) => [
        { _type: "header", chatlab: { version: "0.0.2" }, meta: { name, type: "private", platform: "wechat", ownerId: "wx-synthetic" } },
        { _type: "message", platformMessageId: key, sender: "wx-sender", timestamp: 1795900000, type: 0, content },
      ];
      const exportText = rows => rows.map(row => JSON.stringify(row)).join("\n");
      const selected = conversation("Synthetic permitted room", "wx-1", "CHATLABFIRST authorized project note.");
      await fs.writeFile(exportFile, exportText(selected));
      await fs.writeFile(path.join(alpha, "private.jsonl"),
        exportText(conversation("Synthetic other room", "wx-1", "CHATLABPRIVATE excluded private note.")));
      await clickNav("library");
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await clickNav("sources");
      await page.locator("#source-field").fill(alpha);
      await page.getByText("限定聊天导出的会话", { exact: true }).click();
      await page.locator("#im-file").fill(exportFile);
      await page.locator("#im-preview").click();
      await page.locator("#im-list label").filter({ hasText: "Synthetic permitted room" }).locator("input").check();
      await page.locator("#ingest").click();
      await page.locator("#search-page").waitFor();
      await waitIdle();
      await page.locator("#retrieval-mode").selectOption("lexical");
      await pickNarrowSearch();
      assert.match(await openPreview("CHATLABFIRST", filename, "CHATLABFIRST"), /消息 wx-1.*版本 1/);
      await clickNav("sources");
      await page.locator("#watch-field").check();
      const watcher = page.locator("#watch-status");
      await watcher.filter({ hasText: "监控 1 个来源" }).waitFor({ timeout: 15000 });
      const temporary = exportFile + ".tmp";
      await fs.writeFile(temporary, exportText([...selected, {
        ...selected[1], platformMessageId: "wx-2", content: "CHATLABSECOND incremental note.",
      }]));
      await fs.rename(temporary, exportFile);
      await watcher.filter({ hasText: "已发布第 2 代" }).waitFor({ timeout: 20000 });
      await clickNav("search");
      assert.match(await openPreview("CHATLABSECOND", filename, "CHATLABSECOND"), /消息 wx-2.*版本 2/);
      await search("CHATLABPRIVATE");
      assert.equal(await page.locator(".evidence-item").count(), 0);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({ status: "PASS", chatlab_desktop_preview: true, watched_atomic_update: true, scoped_citations: true }));
      return;
    }
    if (process.argv.includes("--related-only")) {
      const fixture = path.join(scratch, "related-fixture");
      await fs.cp(path.join(repo, "fixtures", "work-im", "sources", "team"), fixture, { recursive: true });
      execFileSync(path.join(packagedRuntime, "kb.exe"),
        ["ingest", "--root", fixture, "--data-dir", workspace, "--embedding", "test"],
        { env, cwd: scratch, windowsHide: true, timeout: 30000 });
      await page.evaluate(settings => localStorage.setItem("hetero-kb.settings.v03", JSON.stringify(settings)), { workspace });
      await page.reload();
      await page.waitForSelector('body[data-ready="true"]');
      await clickNav("search");
      assert.equal(await page.locator("#search-range").inputValue(), "medium");
      await page.locator("#retrieval-mode").selectOption("lexical");
      await page.locator("#search-range").selectOption("large");
      await search("test_budget_exhausted");
      const cards = page.locator(".evidence-item");
      const first = await cards.count();
      assert.ok(first > 1);
      const more = page.locator("#more-related");
      if (await more.isVisible()) {
        await more.click(); await waitIdle();
        assert.ok(await cards.count() > first);
      }
      await page.locator("#graph-canvas").waitFor();
      assert.ok(await page.locator("#graph-node-picker option").count() > 1);
      await page.locator("#graph-node-picker").selectOption({ index: 1 });
      await page.locator("#graph-open-proof").click();
      await page.locator("#evidence-dialog[open]").waitFor();
      await page.locator("#evidence-dialog").getByRole("button", { name: "关闭" }).click();
      await page.locator("#graph-expand-node").click(); await waitIdle();
      const proofCard = cards.filter({ hasText: "查看关联依据" }).last();
      const pathProof = proofCard.getByText("查看关联依据", { exact: true });
      await pathProof.click();
      await proofCard.locator("details button").first().click();
      await page.locator("#evidence-dialog[open]").waitFor();
      assert.ok((await page.locator("#evidence-location").innerText()).includes("版本"));
      await page.locator("#evidence-dialog").getByRole("button", { name: "关闭" }).click();
      await page.locator("#question").fill("new question");
      assert.equal(await more.isVisible(), false);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({ status: "PASS", first_page: first, graph_proof_and_expand: true, path_proof: true }));
      return;
    }
    if (upgrade === "check") {
      await clickNav("library");
      assert.equal(await page.locator("#workspace-field").inputValue(), workspace);
      assert.equal(await page.locator("#source-field").inputValue(), alpha);
      if (await page.locator('[data-page="sources"]').count()) await clickNav("sources");
      await row(alpha).getByText("已启用").waitFor();
      const saved = JSON.parse(await fs.readFile(path.join(scratch, "old-citation.json"), "utf8"));
      const checkSavedCitation = () => {
        const record = JSON.parse(execFileSync(path.join(packagedRuntime, "kb.exe"), ["evidence", "--object-id", saved.id, "--file-version", String(saved.version), "--data-dir", workspace],
          { env, cwd: scratch, encoding: "utf8", windowsHide: true, timeout: 30000 }));
        assert.equal(record.status, "current");
        assert.equal(record.source.file_hash, saved.hash);
      };
      checkSavedCitation();
      const state = JSON.parse(execFileSync(path.join(packagedRuntime, "kb.exe"), ["status", "--data-dir", workspace], {env, encoding:"utf8"}));
      assert.equal(state.active_generation, saved.generation);
      await clickNav("search");
      await pickNarrowSearch();
      await page.locator("#retrieval-mode").selectOption("vector");
      assert.match(await openPreview("UPGRADE_CANARY", "upgrade.txt", "original source text"), /版本 1/);
      await page.locator("#retrieval-mode").selectOption("lexical");
      await search("UPGRADE_CANARY");
      const repair = page.locator("#search-repair");
      if (await repair.isVisible()) await repair.click();
      await page.locator(".evidence-item").filter({ hasText: "original source text" }).first().waitFor();
      assert.match(await openPreview("UPGRADE_CANARY", "upgrade.txt", "original source text"), /版本 1/);
      checkSavedCitation();
      assert.equal(await fs.readFile(path.join(alpha, "upgrade.txt"), "utf8"), "UPGRADE_CANARY original source text.");
      console.log("UPGRADED " + (await page.locator(".version").innerText()));
      return;
    }
    const fraud = path.join(scratch, "fraud");
    await page.evaluate(settings => localStorage.setItem("hetero-kb.settings.v03", JSON.stringify(settings)), { workspace, fraud });
    await page.reload();
    await page.waitForSelector('body[data-ready="true"]');
    await page.locator("#library-title").filter({ hasText: "导入第一份资料" }).waitFor();
    await waitIdle();
    if (proactive) {
      await clickNav("llm");
      assert.equal(await page.locator("#agent-query").isChecked(), true);
      assert.equal(await page.locator("#agent-maintain").isChecked(), true);
      await page.locator("#domain-save:enabled").waitFor();
      await page.locator("#domain-text").fill(proactiveDomain);
      await page.locator("#domain-save").click();
      await page.locator("#domain-status").filter({ hasText: "已保存" }).waitFor();
      await waitIdle();
      await clickNav("library");
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await clickNav("sources");
      await page.locator("#source-field").fill(alpha);
      await page.locator("#ingest").click();
      await page.locator("#search-page").waitFor();
      assert.equal(modelRequests, 0);
      await page.locator("#retrieval-mode").selectOption("lexical");
      await openPreview("ALPHA_DOCUMENT", "decision.txt", "three attempts");
      await Promise.race([firstFactRequest, new Promise((_, reject) => {
        const timer = setTimeout(() => reject(Error("Background fact extraction did not start")), 25000);
        timer.unref();
      })]);
      await openPreview("ALPHA_DOCUMENT", "decision.txt", "three attempts");
      releaseFactRequest();
      await page.locator("#agent-maintain-status").filter({ hasText: "1 条实体" }).waitFor({ state: "attached" });
      const worker = path.join(packagedRuntime, "kb.exe");
      const run = args => JSON.parse(execFileSync(worker, args, { env, encoding: "utf8", windowsHide: true, timeout: 10000 }));
      const facts = run(["facts", "--data-dir", workspace]);
      assert.equal(facts.entities.some(entity => entity.name === "ALPHA_DOCUMENT"), true);
      await page.locator("#retrieval-mode").selectOption("prepared");
      await search("Activities during my commute");
      const derived = page.locator("#proactive-results");
      await derived.getByText(/commute_audio · history podcasts/).waitFor({ timeout: 15000 });
      const node = page.locator("#graph-node-picker option").filter({hasText: "commute_audio · history podcasts"});
      await page.locator("#graph-node-picker").selectOption(await node.getAttribute("value"));
      await page.locator("#graph-open-proof").click();
      await page.locator("#evidence-dialog[open]").waitFor();
      assert.match(await page.locator("#evidence-text").innerText(), /history podcasts/);
      await page.locator("#evidence-dialog").getByRole("button", { name: "关闭" }).click();
      const requestCount = modelRequests;
      assert.ok(receivedProactiveContexts.length > 0);
      assert.ok(receivedProactiveContexts.every(value => value === proactiveDomain));
      const repeat = run(["__maintain-facts", workspace, alpha]);
      assert.equal(repeat.objects, 0);
      assert.equal(modelRequests, requestCount);
      assert.equal(await fs.readFile(path.join(alpha, "decision.txt"), "utf8"), originalText);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({status:"PASS", original_searchable_before_and_during_model: true,
        grounded_fact_published: true, derived_memory_graph_citation: true, repeat_model_requests: 0,
        source_unchanged: true, workspace_domain_context: true}));
      return;
    }
    if (onlineFirst) {
      assert.equal(modelRequests, 0);
      assert.equal(await page.locator("#model-field").inputValue(), "");
      await page.locator("#source-field").fill(alpha);
      await page.locator("#preview-source").click(); await waitIdle();
      assert.equal(modelRequests, 0);
      await page.locator("#ingest").click();
      await page.locator("#search-page").waitFor({ timeout: 120000 });
      await waitIdle();
      assert.ok(modelRequests > 1);
      const downloads = modelRequests;
      assert.match(await openPreview("ALPHA_DOCUMENT", "decision.txt", "three attempts"), /版本 1/);
      assert.equal(modelRequests, downloads);
      await clickNav("plugins");
      await page.locator("#host-state").filter({ hasText: "已开启读写" }).waitFor();
      const appData = path.join(env.LOCALAPPDATA, "com.heterokb.desktop");
      const profilePath = path.join(appData, "agent-connection.json");
      const profile = JSON.parse(await fs.readFile(profilePath, "utf8"));
      assert.equal(profile.allow_write, true);
      assert.equal(profile.data_dir, workspace);
      assert.ok(await fs.stat(path.join(path.dirname(profile.kb_path), "kb-agent-bridge.exe")));
      await page.locator("#plugin-chatgpt").click();
      assert.ok((await fs.stat(path.join(appData,"host-marketplace","heterokb-local.zip"))).isFile());
      const manifest = JSON.parse(await fs.readFile(path.join(appData, "host-marketplace", "plugins", "heterokb", ".mcp.json"), "utf8"));
      assert.deepEqual(manifest.mcpServers.heterokb.args, ["--desktop-profile", profilePath]);
      assert.equal(manifest.mcpServers.heterokb.command, path.join(path.dirname(profile.kb_path), "kb-agent-bridge.exe"));
      assert.equal(manifest.mcpServers.heterokb.cwd, path.dirname(manifest.mcpServers.heterokb.command));
      assert.ok((await fs.stat(manifest.mcpServers.heterokb.command)).isFile());
      assert.equal(await fs.readFile(path.join(alpha, "decision.txt"), "utf8"), originalText);
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({status:"PASS", first_index_download_requests: downloads, search_download_requests: 0, verified_gui_connections: true }));
      return;
    }
    if (watchHost) {
      const appData = path.join(env.LOCALAPPDATA, "com.heterokb.desktop");
      const profileFile = path.join(appData, "agent-connection.json");
      const readProfile = async () => JSON.parse(await fs.readFile(profileFile, "utf8"));
      const result = (text) => page.locator("#host-result").filter({ hasText:text }).waitFor();
      await clickNav("plugins");
      await page.locator("#host-state").filter({ hasText: "首次索引完成后" }).waitFor();
      await assert.rejects(fs.stat(profileFile), { code: "ENOENT" });
      await clickNav("library");
      await page.locator("#model-field").fill(""); await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await clickNav("sources");
      await page.locator("#source-field").fill(alpha);
      await page.locator("#ingest").click(); await page.locator("#search-page").waitFor(); await waitIdle();
      await clickNav("library");
      const anotherWorkspace = path.join(scratch,"another-workspace");
      await page.locator("#workspace-field").fill(anotherWorkspace);
      assert.equal(await page.locator("#source-field").inputValue(), "");
      await page.locator("#workspace-field").fill(workspace);
      await clickNav("sources");
      await fs.writeFile(path.join(beta,"event.md"), "BETA_WATCH initial contents.");
      await page.locator("#source-field").fill(beta); await page.locator("#ext-field").fill("md");
      await page.locator("#watch-field").check();
      assert.equal(await page.locator("#source-field").inputValue(), beta);
      assert.equal(await page.locator("#ext-field").inputValue(), "md");
      await page.locator("#watch-field").uncheck();
      await page.locator("#ingest").click(); await page.locator("#search-page").waitFor(); await waitIdle();
      assert.ok((await page.locator("#notice").innerText()).includes(beta));
      await clickNav("plugins");
      await page.locator("#host-state").filter({ hasText: "已开启读写" }).waitFor();
      assert.equal((await readProfile()).allow_write, true);
      assert.equal((await readProfile()).allow_memory, true);
      await page.locator("#plugin-chatgpt").click();
      const manifestPath = path.join(appData,"host-marketplace","plugins","heterokb",".mcp.json");
      const manifest = JSON.parse(await fs.readFile(manifestPath,"utf8"));
      assert.deepEqual(manifest.mcpServers.heterokb.args,["--desktop-profile",profileFile]);
      assert.equal(manifest.mcpServers.heterokb.command, path.join(path.dirname((await readProfile()).kb_path), "kb-agent-bridge.exe"));
      assert.equal(manifest.mcpServers.heterokb.cwd, path.dirname(manifest.mcpServers.heterokb.command));
      assert.ok((await fs.stat(manifest.mcpServers.heterokb.command)).isFile());
      const outdated = structuredClone(manifest);
      outdated.mcpServers.heterokb.command = "${PLUGIN_ROOT}/bin/kb-agent-bridge.exe";
      outdated.mcpServers.heterokb.cwd = "${PLUGIN_ROOT}";
      await fs.writeFile(manifestPath, JSON.stringify(outdated));
      await page.reload(); await page.waitForSelector('body[data-ready="true"]');
      await clickNav("plugins");
      await page.locator("#plugin-chatgpt").click();
      await page.locator("#plugin-command").filter({hasText:"codex plugin marketplace add"}).waitFor();
      assert.equal(await page.locator("#host-copy").isEnabled(), true);
      assert.deepEqual(JSON.parse(await fs.readFile(manifestPath,"utf8")), manifest);
      assert.equal((await readProfile()).allow_write, true);
      const readonly = { ...await readProfile(), allow_write: false, allow_sql: false,
        kb_path: path.join(scratch, "WindowsApps", "obsolete-version", "runtime", "kb.exe") };
      await fs.writeFile(profileFile, JSON.stringify(readonly));
      await page.reload(); await page.waitForSelector('body[data-ready="true"]');
      await page.locator("#host-state").filter({hasText:"已开启只读"}).waitFor();
      const repaired = await readProfile();
      assert.equal(repaired.allow_sql, false);
      assert.equal(repaired.kb_path, path.join(path.dirname(manifest.mcpServers.heterokb.command), "kb.exe"));
      await page.locator("#host-revoke").click(); await result("已暂停"); await waitIdle();
      await assert.rejects(fs.stat(profileFile), { code: "ENOENT" });
      await page.reload(); await page.waitForSelector('body[data-ready="true"]');
      await page.locator("#host-state").filter({hasText:"已暂停"}).waitFor();
      await assert.rejects(fs.stat(profileFile), { code: "ENOENT" });
      await page.locator("#host-resume").click(); await result("已恢复"); await waitIdle();
      assert.equal((await readProfile()).allow_write, false);
      await clickNav("sources");
      await page.locator("#watch-field").check();
      const watcher = page.locator("#watch-status");
      await watcher.filter({hasText:"监控 2 个来源"}).waitFor({timeout:15000});
      assert.equal(await page.locator("#watch-mode").inputValue(), "events");
      const worker = path.join(packagedRuntime,"kb.exe");
      const kb = (args) => JSON.parse(execFileSync(worker,[...args,"--data-dir",workspace],{env,encoding:"utf8",windowsHide:true}));
      const searchLexical = (query) => kb(["search",query,"--hops","0","--retrieval-mode","lexical"]);
      const newest = () => kb(["status"]).active_generation;
      const awaitNewer = (generation) => watcher.filter({hasText:`已发布第 ${generation+1} 代`}).waitFor({timeout:15000});
      let generation = newest();
      await fs.writeFile(path.join(beta,"event.md"),"BETA_WATCH revised event.");
      await fs.writeFile(path.join(beta,"excluded.txt"),"FILTERED_WATCH_ONLY");
      await awaitNewer(generation);
      assert.ok(searchLexical("revised event").evidence.some(x => x.source.path.endsWith("event.md")));
      assert.ok(!searchLexical("FILTERED_WATCH_ONLY").evidence.some(x => x.source.path.endsWith("excluded.txt")));
      const nested = path.join(alpha,"before");
      generation = newest(); await fs.mkdir(nested);
      await fs.writeFile(path.join(nested,"draft.md"),"ALPHA_WATCH_MOVED isolated proof.");
      await awaitNewer(generation);
      const first = searchLexical("ALPHA_WATCH_MOVED").evidence[0];
      generation = newest(); await fs.rename(nested,path.join(alpha,"after")); await awaitNewer(generation);
      const moved = searchLexical("ALPHA_WATCH_MOVED").evidence[0];
      assert.equal(moved.object_id,first.object_id);
      assert.match(moved.source.path,/after[\\/]draft\.md$/);
      generation = newest(); const outside = path.join(scratch,"moved-source");
      await fs.rename(alpha,outside);
      await watcher.filter({hasText:"目录不可用，保留现有索引"}).waitFor({timeout:15000});
      assert.equal(newest(),generation);
      await fs.rename(outside,alpha);
      await watcher.filter({hasText:"监控 2 个来源"}).waitFor({timeout:15000});
      const ownerQuote = "2024-01-01 Ada is the sole owner of Apollo at Acme.";
      await fs.writeFile(path.join(alpha,"after","draft.md"),"ALPHA_WATCH_REARMED source restored.\n\n" + ownerQuote);
      await awaitNewer(generation);
      assert.ok(searchLexical("ALPHA_WATCH_REARMED").evidence.some(x => x.source.path.endsWith("draft.md")));
      const owner = searchLexical("Apollo").evidence.find(x => x.excerpt.includes(ownerQuote));
      assert.ok(owner);
      const derivedReport = JSON.parse(execFileSync(worker, ["__mcp-host-facts", workspace], {
        env, encoding: "utf8", timeout: 10000, windowsHide: true, input: JSON.stringify({
          refs: { [owner.object_id]: owner.source.version },
          drafts: [{ object_id: owner.object_id, entities: [], relations: [], claims: [{
            kind: "owner", actor: "Ada", organization: "Acme", topic: "Apollo", valid_from: "2024-01-01",
            quote: ownerQuote, confidence: 0.99,
          }] }],
        }),
      }));
      assert.equal(derivedReport.claims, 1);
      const remoteState = path.join(scratch, "remote-host");
      const invite = JSON.parse(execFileSync(worker, ["remote", "invite", "--state", remoteState, "--profile", profileFile], {
        env, encoding: "utf8", timeout: 10000, windowsHide: true,
      }));
      remoteHost = spawn(worker, ["remote", "serve", "--state", remoteState, "--listen", "127.0.0.1:0"], {
        env, stdio: ["ignore", "ignore", "pipe"], windowsHide: true,
      });
      const address = await new Promise((resolve, reject) => {
        remoteHost.once("error", reject);
        remoteHost.once("exit", code => reject(Error(`Fixture host exited with ${code}`)));
        let output = "";
        remoteHost.stderr.on("data", chunk => {
          output += chunk;
          const match = output.match(/listening on (127\.0\.0\.1:\d+)/);
          if (match) resolve(match[1]);
        });
      });
      await clickNav("remote");
      await page.locator("#remote-url").fill(`http://${address}`);
      await page.locator("#remote-host-id").fill(invite.host_id);
      await page.locator("#remote-pair-code").fill(invite.code);
      await page.locator("#remote-pair-form button[type=submit]").click();
      await page.locator("#remote-session").waitFor();
      assert.equal(await page.locator("#remote-pair-code").inputValue(), "");
      assert.equal(await page.locator("#remote-write-panel").isVisible(), false);
      const credential = await page.locator("#remote-credential").inputValue();
      assert.equal(path.dirname(credential), path.join(appData, "devices"));
      assert.ok((await fs.stat(credential)).isFile());
      await page.locator("#remote-question").fill("ALPHA_DOCUMENT");
      await page.locator("#remote-search-form button.primary").click();
      const remoteDecision = page.locator("#remote-results article").filter({ hasText: /decision\.txt.*three attempts/s }).first();
      await remoteDecision.getByText(/three attempts/).waitFor();
      await remoteDecision.getByRole("button", { name: "读取证据" }).click();
      await remoteDecision.getByText(/three attempts/).waitFor();
      await waitIdle();
      await page.locator("#remote-question").fill("Who is the owner of Apollo?");
      await page.locator("#remote-derived").click();
      const remoteMemory = page.locator("#remote-results details").filter({hasText:"Apollo · Acme · Ada"});
      await remoteMemory.locator("summary").click();
      await remoteMemory.getByRole("button", {name:"读取证据"}).click();
      await remoteMemory.getByText(ownerQuote, {exact: false}).waitFor();
      await waitIdle();
      await page.reload(); await page.waitForSelector('body[data-ready="true"]');
      await page.locator("#remote-reconnect").click({ timeout: 10000 });
      await page.locator("#remote-session").waitFor();
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({status:"PASS", default_write_after_first_index:true, package_preserved_grants:true, reconnect_read_only:true, revoke:true, watched_sources:2, source_filters_preserved:true, rename_preserved_id:true, missing_root_held_generation:true, rearmed:true, remote_pair_and_reconnect:true, remote_derived_citation:true}));
      return;
    }
    if (process.argv.includes("--remote-only")) {
      const verifyRemote = require("./remote-forms.cjs");
      const remote = await verifyRemote(page, scratch, path.join(packagedRuntime, "kb.exe"), env);
      const label = remote.route === "Windows-loopback" ? "loopback" : "interop";
      const reportDir = path.join(repo, ".local", "reports");
      await fs.mkdir(reportDir, { recursive: true });
      await fs.writeFile(path.join(reportDir, "v092-desktop-remote-" + label + ".json"), JSON.stringify(remote, null, 2));
      console.log(JSON.stringify(remote));
      return;
    }
    if (process.argv.includes("--remote-mcp")) {
      const verifyMcp = require("./remote-mcp.cjs");
      const result = await verifyMcp(page, scratch, path.join(packagedRuntime, "kb.exe"), env, async verifyStopped => {
        await close();
        await verifyStopped();
        await launch();
        await page.waitForSelector('body[data-ready="true"]');
        return page;
      });
      assert.deepEqual(errors, []);
      const reportDir = path.join(repo, ".local", "reports");
      await fs.mkdir(reportDir, { recursive: true });
      await fs.writeFile(path.join(reportDir, "desktop-streamable-http-mcp.json"), JSON.stringify(result, null, 2));
      console.log(JSON.stringify(result));
      return;
    }
    if (process.argv.includes("--plan-metrics")) {
      execFileSync(path.join(packagedRuntime, "kb.exe"), ["fraud-init", "--fraud-dir", fraud, "--users", "256"],
        { cwd: scratch, env, windowsHide: true, timeout: 90000 });
      const sql = await fs.readFile(path.join(repo, "fixtures/fraud/two-graph-applies.sql"), "utf8");
      await clickNav("sql");
      await page.locator("#sql").fill(sql);
      await page.locator("#plan-button").click();
      const graph = page.locator("#tree .node-select").filter({ hasText: "GraphApplyExec" });
      await graph.nth(1).waitFor();
      await graph.first().click();
      assert.equal(await page.locator(".operator-metrics").count(), 0);
      await page.locator("#run-button").click();
      await page.locator("#results tbody tr").first().waitFor();
      await page.locator('[data-output="plan"]').click();
      const observed = [];
      assert.equal(await graph.count(), 2);
      for (let i = 0; i < 2; i++) {
        await graph.nth(i).click();
        const stats = page.locator("#inspector .operator-metrics");
        await stats.waitFor();
        const counters = Object.fromEntries(await stats.locator("[data-counter]").evaluateAll(
          elements => elements.map(element => [element.dataset.counter, Number(element.textContent)])));
        observed.push({ node: await stats.getAttribute("data-node-id"), detail: (await page.locator("#inspector .detail-box").innerText()).trim(), ...counters });
      }
      const inner = observed.find(item => item.detail.includes("r.target_id"));
      const outer = observed.find(item => item.detail.includes("p.target_id"));
      assert.ok(inner && outer && inner.node !== outer.node);
      assert.deepEqual([inner.batches, inner.input_rows, inner.parameter_sets, inner.output_rows], [1, 4, 2, 2]);
      assert.deepEqual([outer.batches, outer.input_rows, outer.parameter_sets, outer.output_rows], [1, 2, 1, 2]);
      await page.locator("#plan-button").click();
      await graph.nth(1).waitFor();
      await graph.first().click();
      assert.equal(await page.locator(".operator-metrics").count(), 0);
      await page.locator("#run-button").click();
      await page.locator("#results tbody tr").first().waitFor();
      await page.locator('[data-output="plan"]').click(); await graph.first().click();
      await page.locator(".operator-metrics").waitFor();
      assert.equal(await page.locator("#assistant-panel").evaluate(d => d.open), true);
      await page.locator("#sql-advanced > summary").click();
      await page.locator("#sql-params").fill("[1]");
      assert.equal(await graph.count(), 0);
      assert.equal(await page.locator(".operator-metrics").count(), 0);
      await page.locator("#sql-params").fill("[]");
      await page.locator("#sql").fill("SELECT 1 AS v");
      await page.locator("#run-button").click(); await page.locator("#results tbody tr").first().waitFor();
      await page.locator('[data-output="plan"]').click();
      assert.equal(await graph.count(), 0);
      await page.locator("#sql").fill("SELECT 2 AS v");
      assert.equal(await page.locator(".operator-metrics").count(), 0);
      assert.deepEqual(errors, []);
      const measured = { status: "PASS", workspace, observed, plan_only_unmeasured: true, new_sql_clears_previous: true, parameter_edit_clears_previous: true };
      await fs.writeFile(path.join(repo, ".local/reports/v092-desktop-plan-metrics.json"), JSON.stringify(measured, null, 2));
      console.log(JSON.stringify(measured));
      return;
    }
    const started = Date.now();
    await page.locator("#source-field").fill(alpha);
    await page.locator("#preview-source").click();
    await page.locator("#source-preview").getByText(/可导入 3 个文件/).waitFor();
    assert.match(await page.locator("#source-preview").innerText(), /格式不支持 1/);
    await assert.rejects(fs.stat(workspace), { code: "ENOENT" });
    await page.locator("#ingest").click();
    await page.locator("#search-page").waitFor();
    await waitIdle();
    await page.locator("#retrieval-mode").selectOption("lexical");
    await pickNarrowSearch();
    assert.match(await openPreview("EXACTPDF", "proof.pdf", "EXACTPDF"), /第 2 页.*版本 1/);
    report.time_to_first_pdf_citation_ms = Date.now() - started;
    assert.match(await openPreview("IMCHECK", "room.json", "IMCHECK"), /消息 m-101.*版本 1/);
    await page.locator("#retrieval-mode").selectOption("prepared");
    await search("IMCHECK");
    await page.locator("#copy-context").click();
    await page.locator("#notice").filter({ hasText: "已核对并复制" }).waitFor();
    const compiledCopy = await page.evaluate(() => window.testClipboard);
    assert.match(compiledCopy, /\[\S+ v1 \d+–\d+\] 项目组 · member ·\s+· m-101\nIMCHECK/);
    report.compiled_chat_citation_verified = true;
    await page.locator("#retrieval-mode").selectOption("lexical");
    assert.match(await openPreview("ALPHA_DOCUMENT", "decision.txt", "three attempts"), /第 1 行.*版本 1/);
    await page.locator("#copy-context").click();
    await page.locator("#notice").filter({ hasText: "已核对并复制" }).waitFor();
    const originalCopy = await page.evaluate(() => window.testClipboard);
    assert.ok(originalCopy.includes(originalText));
    await fs.writeFile(path.join(alpha, "decision.txt"), changedText);
    await page.locator("#copy-context").click();
    await page.locator("#notice").filter({ hasText: "原件已变更" }).waitFor();
    assert.equal(await page.evaluate(() => window.testClipboard), originalCopy);
    await page.locator(".evidence-item").filter({ hasText: "three attempts" }).getByRole("button", { name: "核对原文" }).click();
    await waitIdle();
    assert.equal(await page.locator("#evidence-dialog").isVisible(), false);
    await clickNav("sources"); await page.locator("#ingest").click(); await page.locator("#search-page").waitFor();
    assert.match(await openPreview("ALPHA_DOCUMENT", "decision.txt", "one attempt"), /版本 2/);
    await clickNav("sources"); await page.locator("#source-field").fill(beta);
    await page.locator("#ingest").click(); await page.locator("#search-page").waitFor(); await waitIdle();
    await page.locator("#search-source").selectOption({ label: beta });
    assert.equal(await page.locator("#search-range").isDisabled(), true);
    await openPreview("BETA_DOCUMENT", "decision.txt", "eight retries");
    assert.ok(!(await page.locator("#evidence").innerText()).includes(alpha));
    await clickNav("sources"); await row(beta).getByRole("button", { name: "停用" }).click();
    await row(beta).getByText("已停用").waitFor();
    assert.match(await row(alpha).innerText(), /最近成功/);
    await close(); await launch();
    await clickNav("sources"); await row(beta).getByText("已停用").waitFor();
    await clickNav("search"); await page.locator("#retrieval-mode").selectOption("lexical"); await pickNarrowSearch();
    await search("BETA_DOCUMENT"); assert.ok(!(await page.locator("#evidence").innerText()).includes(beta));
    await clickNav("sources"); await row(beta).getByRole("button", { name: "启用" }).click();
    await row(beta).getByText("已启用").waitFor();
    await clickNav("search");
    assert.match(await openPreview("BETA_DOCUMENT", "decision.txt", "eight retries"), /项目 乙/);
    await clickNav("sources"); await row(beta).getByRole("button", { name: "移除索引" }).click();
    await page.locator("#remove-dialog").getByRole("button", { name: "取消" }).click(); assert.equal(await row(beta).count(), 1);
    await row(beta).getByRole("button", { name: "移除索引" }).click();
    await page.locator("#remove-dialog").getByRole("button", { name: "移除索引" }).click();
    await row(beta).waitFor({ state: "detached" });
    assert.equal(await row(alpha).count(), 1);
    await clickNav("search");
    await search("BETA_DOCUMENT"); assert.ok(!(await page.locator("#evidence").innerText()).includes(beta));
    assert.match(await openPreview("ALPHA_DOCUMENT", "decision.txt", "one attempt"), /项目 甲/);
    const conversations = path.join(scratch, "会话范围");
    const exportFile = path.join(conversations, "two-rooms.json");
    await fs.mkdir(conversations);
    const room = (kind, id, content) => ({ kind, conv_id: id, title: "同名会话", messages: [{ message_id: "101", role: "member", content }] });
    const exported = JSON.stringify({ provider: "fixture-im", tenant_id: "test", account_id: "test-user",
      conversations: [room("group", "g-1", "ALLOWED_MARKER group decision"), room("direct", "dm-1", "EXCLUDED_MARKER private note")] });
    await fs.writeFile(exportFile, exported);
    await clickNav("sources");
    await page.locator("#source-field").fill(conversations);
    await page.getByText("限定聊天导出的会话", { exact: true }).click();
    await page.locator("#im-file").fill(exportFile);
    await page.locator("#im-preview").click(); await page.locator("#im-count").filter({ hasText: "0 / 2" }).waitFor();
    await page.locator("#ingest").click(); await page.locator("#notice").filter({ hasText: "至少选择一个" }).waitFor();
    await page.locator("#im-list label").filter({ hasText: "g-1" }).locator("input").check();
    await page.locator("#ingest").click(); await page.locator("#search-page").waitFor(); await waitIdle();
    await page.locator("#search-source").selectOption({ label: conversations });
    await openPreview("ALLOWED_MARKER", "two-rooms.json", "ALLOWED_MARKER");
    await search("EXCLUDED_MARKER");
    assert.ok(!(await page.locator("#evidence").innerText()).includes("private note"));
    assert.equal((await fs.readFile(exportFile, "utf8")), exported);
    const backup = path.join(scratch, "backup");
    const restored = path.join(scratch, "restored");
    await clickNav("library");
    await page.locator("#copy-workspace-panel > summary").click();
    await page.locator("#backup-field").fill(backup);
    await page.locator("#copy-workspace-submit").click();
    await page.locator("#copy-workspace-result").filter({ hasText: "已备份" }).waitFor();
    await page.locator("#workspace-copy-mode").selectOption("restore");
    await page.locator("#restore-field").fill(restored);
    await page.locator("#copy-workspace-submit").click();
    await page.locator("#copy-workspace-result").filter({ hasText: "已恢复" }).waitFor();
    assert.equal(await page.locator("#workspace-field").inputValue(), restored);
    await clickNav("sources");
    assert.equal(await page.locator("#source-add").isVisible(), true);
    await row(alpha).getByRole("button", { name: "选择扫描" }).click();
    assert.equal(await page.locator("#source-field").inputValue(), alpha);
    await clickNav("library");
    await page.locator("#workspace-size").click();
    await page.locator("#workspace-size-output").filter({ hasText: "关键词" }).waitFor();
    const migrated = path.join(scratch, "migrated");
    await page.locator("#start-workspace-move").click();
    await page.locator("#backup-field").fill(migrated);
    await page.locator("#copy-workspace-submit").click();
    await page.locator("#copy-workspace-result").filter({ hasText: "已切换到" }).waitFor();
    assert.equal(await page.locator("#workspace-field").inputValue(), migrated);
    assert.ok(await fs.stat(path.join(restored, "catalog.db")));
    await clickNav("search");
    assert.match(await openPreview("EXACTPDF", "proof.pdf", "EXACTPDF"), /第 2 页.*版本 1/);
    await clickNav("sources"); await row(alpha).getByRole("button", { name: "查看 SQL 计划" }).click();
    await page.locator("#tree .node-select").first().waitFor();
    await page.locator("#run-button").click();
    const sqlRow = page.locator("#results tbody tr").filter({ hasText: "decision.txt" }).first();
    await sqlRow.getByRole("button", { name: "核对原文" }).click();
    await page.locator("#evidence-dialog[open]").waitFor();
    assert.match(await page.locator("#evidence-location").innerText(), /项目 甲.*版本 2/);
    await page.locator("#evidence-dialog").getByRole("button", { name: "关闭" }).click();
    await page.locator("#example").selectOption("demo");
    await page.locator("#tree .node-select").first().waitFor();
    await page.locator("#tree .node-select").last().click();
    assert.ok((await page.locator("#inspector").innerText()).trim().length > 12);
    for (const [file, text] of inputs) {
      assert.equal(digest(await fs.readFile(file)), digest(file === path.join(alpha, "decision.txt") ? changedText : text));
    }
    assert.deepEqual(errors, []);
    Object.assign(report, { status: "PASS", desktop: (await page.locator(".version").innerText()), preview_files: 3, skipped: 1,
      pdf_page: 2, message_id: "m-101", text_line: 1, updated_version: 2, unchanged_inputs: true,
      clipboard_payload_verified: true, stale_copy_blocked: true, source_scope_verified: true,
      disable_restart_enable_remove: true, im_selection_verified: true, backup_restore_verified: true, workspace_migration_verified: true, example_plan_verified: true, source_sql_plan_and_citation: true });
    await fs.mkdir(path.join(repo, ".local", "reports"), { recursive: true });
    await fs.writeFile(path.join(repo, ".local", "reports", "v071-desktop-e2e.json"), JSON.stringify(report, null, 2));
    console.log(JSON.stringify(report));
  } catch (error) {
    console.error("Workspace:", workspace, "notice:", await page?.locator("#notice").textContent().catch(() => ""));
    if (watchHost) console.error("Monitor:", await page?.locator("#watch-status").textContent().catch(() => ""));
    throw error;
  } finally {
    releaseFactRequest?.();
    if (remoteHost?.exitCode === null) remoteHost.kill();
    if (imInbox?.exitCode === null) imInbox.kill();
    await close();
    if (modelServer) await new Promise(resolve => modelServer.close(resolve));
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });

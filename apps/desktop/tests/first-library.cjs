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
  const vision = process.argv.includes("--vision");
  const speech = process.argv.includes("--speech");
  const visual = vision || process.argv.includes("--visual");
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
  if (speech) {
    const command = [
      "Add-Type -AssemblyName System.Speech",
      "$voice=[System.Speech.Synthesis.SpeechSynthesizer]::new()",
      "$selected=$voice.GetInstalledVoices() | Where-Object {$_.VoiceInfo.Culture.Name -eq 'en-US'} | Select-Object -First 1",
      "$voice.SelectVoice($selected.VoiceInfo.Name)",
      "$voice.SetOutputToWaveFile($env:KB_TEST_RECORDING)",
      "$voice.Speak('The review confirmed the silver cartridge.')",
      "$voice.Dispose()",
    ].join("\n");
    execFileSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", command], {
      windowsHide: true, env: { ...process.env, KB_TEST_RECORDING: path.join(alpha, "meeting.wav") },
    });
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
  let visualPayload;
  let multimodalPayload;
  let firstFactRequest;
  let releaseFactRequest;
  const assets = new Map([["/onnx/model.onnx", ["model.onnx", 470268510]], ["/tokenizer.json", ["tokenizer.json", 17082730]]]);
  if (visual) {
    assert.ok(path.isAbsolute(env.KB_FFMPEG_PATH || ""), "configure KB_FFMPEG_PATH and KB_FFPROBE_PATH for this test");
    execFileSync(env.KB_FFMPEG_PATH, ["-v", "error", "-f", "lavfi", "-i", "testsrc=s=2200x1200:r=1",
      "-frames:v", "1", path.join(alpha, "desktopvisual.png")], { windowsHide: true });
    if (vision) execFileSync(env.KB_FFMPEG_PATH, ["-v", "error", "-f", "lavfi", "-i", "color=blue:s=320x200:r=1",
      "-frames:v", "1", path.join(alpha, "aurora-other.png")], { windowsHide: true });
    if (vision) await fs.writeFile(path.join(alpha, "media-note.md"),
      "The archived status console is in this [supporting screenshot](aurora-other.png).");
    delete env.KB_ENTERPRISE_MODEL_CONFIG;
    modelServer = http.createServer(async (request, response) => {
      let body = "";
      for await (const part of request) body += part.toString();
      const payload = JSON.parse(body);
      response.writeHead(200, { "Content-Type": "application/json" });
      if (payload.messages[0].content.startsWith("Rank source excerpts")) {
        const parts = payload.messages[1].content;
        multimodalPayload = typeof parts === "string" ? JSON.parse(parts) : JSON.parse(parts[0].text);
        const content = JSON.stringify({ order: multimodalPayload.candidates.map(item => item.label),
          discard: [], focus: [] });
        response.end(JSON.stringify({ choices: [{ finish_reason: "stop", message: { content } }] }));
        return;
      }
      visualPayload = payload;
      const multi = visualPayload.messages[1].content.length > 2;
      const content = multi ? JSON.stringify({ claims: [{ text: "Synthetic comparison", sources: ["V1", "V2"] }] }) : '{"answer":"Synthetic visual answer"}';
      response.end(JSON.stringify({ choices: [{ finish_reason: "stop", message: { content } }] }));
    });
    await new Promise(resolve => modelServer.listen(0, "127.0.0.1", resolve));
    env.KB_LLM_API_KEY = "local-visual-fixture";
    env.KB_LLM_API_URL = "http://127.0.0.1:" + modelServer.address().port + "/v1";
    env.KB_LLM_MODEL = "fixture-vision";
    env.KB_LLM_PROTOCOL = "chat_completions";
  } else if (onlineFirst) {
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
  const answers = process.argv.includes("--answers");
  if (answers) {
    delete env.KB_ENTERPRISE_MODEL_CONFIG;
    modelServer = http.createServer(async (request, response) => {
      let body = "";
      for await (const part of request) body += part.toString();
      const packet = JSON.parse(JSON.parse(body).messages[1].content);
      const text = "budget permits three attempts.";
      const proof = packet.sources?.find(s => s.excerpt.includes(text));
      const output = packet.task === "draft_claims" ? {claims:[{id:"c1", statement:originalText}]} :
        packet.task === "review_claims" ? {reviews:[{id:"c1",evidence:proof ? [{source:proof.source,quote:text}] : [],need:null}]} :
        {supported_ids:["c1"]};
      response.writeHead(200,{"Content-Type":"application/json"});
      response.end(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify(output)}}]}));
    });
    await new Promise(resolve => modelServer.listen(0,"127.0.0.1",resolve));
    env.KB_LLM_API_KEY = "local-answers";
    env.KB_LLM_API_URL = "http://127.0.0.1:" + modelServer.address().port + "/v1";
    env.KB_LLM_MODEL = "fixture";
    env.KB_LLM_PROTOCOL = "chat_completions";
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
      document.addEventListener("DOMContentLoaded", () => {
        for (const id of ["search-options", "source-options"]) {
          const details = document.getElementById(id);
          if (details) details.open = true;
        }
      });
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
        writeText: async value => { window.testClipboard = value; },
      } });
    });
  };
  const waitIdle = () => page.waitForFunction(() => !document.getElementById("save-settings").disabled);
  const clickNav = name => page.locator('.nav-item[data-page="' + name + '"]').click();
  const finishScan = async (next = "search", timeout = 90000) => {
    if (await page.locator("#scan-dialog").count()) {
      await page.locator("#scan-stage").filter({ hasText: /^扫描完成/ }).waitFor({ timeout });
      assert.equal(await page.locator('#sources-page').isVisible(), true);
      await page.locator("#scan-close").click();
      if (next !== "sources") await clickNav(next);
    } else {
      await page.locator("#search-page").waitFor({ timeout });
      if (next !== "search") await clickNav(next);
    }
    await waitIdle();
  };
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
    for (const option of ["source-options", "search-options"]) {
      await page.locator("#" + option).evaluate(el => el.open = true);
    }
    if (process.argv.includes("--storage-only")) {
      const endpoint=process.env.KB_TEST_MOTO;
      assert.match(endpoint,/^http:\/\/127\.0\.0\.1:\d+$/);
      const source=path.join(scratch,"cloud-source");
      await fs.mkdir(source);
      const doc=path.join(source,"note.md");
      const kb=(...args)=>JSON.parse(execFileSync(path.join(packagedRuntime,"kb.exe"),[...args,"--data-dir",workspace],{env,encoding:"utf8",windowsHide:true}));
      await fs.writeFile(doc,"CLOUD_CANARY 取件码为青叶。");
      kb("ingest","--root",source,"--embedding","test");
      const hit=kb("search","CLOUD_CANARY","--retrieval-mode","lexical","--hops","0").evidence[0];
      const project={id:"project:"+randomUUID(),name:"验收项目",members:[hit.source.source_id],refs:[{id:hit.object_id,version:1,source:hit.source.source_id,label:"note.md"}]};
      const projectKey=w=>"hetero-kb.settings.v03.projects."+w.toLowerCase();
      await page.evaluate(([k,p])=>localStorage.setItem(k,JSON.stringify([p])),[projectKey(workspace),project]);
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      const f=name=>page.locator("#cloud-"+name);
      const check=async text=>{
        await page.waitForFunction(t=>{const output=document.querySelector("#cloud-message");return output.classList.contains("error")||output.textContent.includes(t)},text,{timeout:30000});
        assert.ok((await f("message").innerText()).includes(text),await f("message").innerText());
      };
      await page.locator("#storage-panel > summary").click();
      await check("尚未配置");
      assert.equal(await f("adaptive").count(),1,"outdated storage UI");
      await f("region").fill("cn-shanghai");
      assert.equal(await f("endpoint").inputValue(),"https://oss-cn-shanghai.aliyuncs.com");
      await f("provider").selectOption("s3");
      await f("endpoint").fill(endpoint);
      await f("bucket").fill("desktop-test");
      const secret=randomUUID();
      await f("access").fill("desktop-test-id");await f("secret").fill(secret);
      await f("save").click();await check("连接已保存");
      try {
        assert.equal(await f("secret").inputValue(),"");
        assert.ok(!(await page.evaluate(()=>JSON.stringify(localStorage))).includes(secret));
        await f("bucket").fill("another-target");
        await f("save").click();await check("更换连接目标后需重新填写");
        assert.equal(await f("test").isDisabled(),true);
        await f("bucket").fill("desktop-test");
        await f("save").click();await check("连接已保存");
        await f("test").click();await check("连接成功");
        const publish=async()=>{
          await f("publish").click();
          await page.locator("#project-confirm-accept").click();
          await check("发布完成");
          return f("pin").inputValue();
        };
        const first=await publish();
        assert.match(first,/^[0-9a-f]{64}$/);
        await fs.writeFile(doc,"CLOUD_CANARY 取件码更新为蓝天。");
        kb("ingest","--root",source,"--embedding","test");
        const second=await publish();
        assert.notEqual(second,first);
        await f("usage").click();await check("用量已更新");
        assert.match(await f("stats").innerText(),/累计请求 [1-9]/);
        assert.match(await f("stats").innerText(),/云端 [1-9]/);
        assert.match(await f("stats").innerText(),/累计上传 [1-9]/);
        await f("pin").fill(first);await f("select").click();await check("快照已切换");
        await f("query").fill("CLOUD_CANARY");await f("search").click();await check("找到 1 条");
        assert.match(await f("results").innerText(),/青叶/);
        await f("results").locator("button").click();await check("已核对原件");
        await f("hybrid").check();await f("adaptive").check();
        await f("search").click();await check("找到 1 条");
        assert.match(await f("stats").innerText(),/下载 [1-9]/);
        assert.match(await f("stats").innerText(),/本地缓存 [1-9]/);
        await f("clear").click();await check("缓存已清理");
        assert.match(await f("stats").innerText(),/本地缓存 0 B/);
      } finally {
        await f("forget").click({timeout:5000});
        await page.locator("#project-confirm-accept").click();
        await check("已移除凭据");
      }
      const backup=path.join(scratch,"backup"), restored=path.join(scratch,"restored");
      await page.locator("#copy-workspace-panel > summary").click();
      await page.locator("#backup-field").fill(backup);
      await page.locator("#copy-workspace-submit").click();
      await page.locator("#copy-workspace-result").filter({hasText:"已备份"}).waitFor();
      await page.locator("#workspace-copy-mode").selectOption("restore");
      await page.locator("#restore-field").fill(restored);
      await page.locator("#copy-workspace-submit").click();
      await page.locator("#copy-workspace-result").filter({hasText:"已恢复"}).waitFor();
      assert.deepEqual(await page.evaluate(k=>JSON.parse(localStorage.getItem(k)),projectKey(restored)),[project]);
      assert.deepEqual(errors,[]);
      console.log("PASS: WebView storage, credential isolation, endpoint, publish, rollback, proof, usage, eviction, projects and favorites");
      return;
    }
    if (speech) {
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      await page.locator("#speech-prepare").click();
      await page.locator("#speech-status").filter({ hasText: "本地转写可用" }).waitFor();
      await page.locator("#source-field").fill(alpha);
      await page.locator("#ext-field").fill("wav");
      await page.locator("#ingest").click();
      await finishScan();
      await page.locator("#retrieval-mode").selectOption("lexical");
      await search("silver cartridge");
      await page.locator(".evidence-item").filter({ hasText: "silver cartridge" }).first().getByRole("button", { name: "核对原文" }).click();
      await page.locator("#evidence-dialog[open]").waitFor();
      await page.waitForFunction(() => document.querySelector("#evidence-audio").readyState >= 1);
      assert.match(await page.locator("#evidence-location").innerText(), /本地转写.*秒.*版本 1/);
      assert.ok(!(await page.locator("#multi-visual-open").isVisible()));
      assert.deepEqual(errors, []);
      console.log("PASS desktop local speech setup, audio search, timed citation and original playback");
      return;
    }
    if (visual) {
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      await page.locator("#source-field").fill(alpha);
      await page.locator("#ext-field").fill(vision ? "png,md" : "png");
      await page.locator("#ingest").click();
      await finishScan();
      await page.locator("#retrieval-mode").selectOption("lexical");
      await search("desktopvisual");
      await page.locator(".evidence-item").filter({ hasText: "desktopvisual.png" }).first().getByRole("button", { name: "核对原文" }).click();
      await page.locator("#evidence-dialog[open]").waitFor();
      await page.waitForFunction(() => document.querySelector("#evidence-image").naturalWidth > 0);
      assert.match(await page.locator("#evidence-location").innerText(), /图像.*版本 1/);
      assert.equal(visualPayload, undefined);
      await page.locator("#visual-question-input").fill("What does this image show?");
      await page.locator("#send-visual").click();
      await page.getByText("Synthetic visual answer", { exact: true }).waitFor();
      assert.match(visualPayload.messages[1].content[1].image_url.url, /^data:image\/jpeg;base64,\/9j\//);
      if (vision) {
        await page.locator("#evidence-dialog").getByRole("button", { name: "关闭" }).click();
        await clickNav("sources");
        await page.locator("#vision-index").click();
        await page.locator("#vision-index-status").filter({ hasText: /新增 6 项.*失败 0 项/ }).waitFor();
        await waitIdle();
        await clickNav("search");
        await page.locator("#retrieval-mode").selectOption("vision");
        await search("一张蓝色的画面");
        await page.locator(".evidence-item").filter({ hasText: "aurora-other.png" }).first().waitFor();
        await page.locator("#multi-visual-open").click();
        assert.equal(await page.locator("#multi-visual-sources input:checked").count(), 2);
        await page.locator("#multi-visual-question").fill("Compare these images.");
        await page.locator("#multi-visual-send").click();
        await page.getByText("Synthetic comparison", { exact: true }).waitFor();
        assert.equal(visualPayload.messages[1].content.length, 3);
        assert.equal(await page.locator("#multi-visual-result button").count(), 2);
        await page.locator("#multi-visual-dialog").getByRole("button", { name: "关闭" }).click();
        await page.locator("#retrieval-mode").selectOption("multimodal");
        assert.equal(await page.locator("#multimodal-llm").inputValue(), "off");
        await search("archived status console supporting screenshot");
        await page.locator(".evidence-item").filter({ hasText: /VISUAL_MATCH|引用媒体/ }).filter({ hasText: "aurora-other.png" }).first().waitFor();
        assert.equal(multimodalPayload, undefined);
        await page.locator("#multimodal-llm").selectOption("text");
        await search("archived status console supporting screenshot");
        assert.ok(multimodalPayload.candidates.some(item => item.excerpt.includes("archived status console")));
        assert.ok(multimodalPayload.candidates.every(item => item.image_position === null));
        await page.locator("#multimodal-llm").selectOption("visual");
        await search("archived status console supporting screenshot");
        assert.ok(multimodalPayload.candidates.some(item => item.image_position === 1));
      }
      assert.deepEqual(errors, []);
      console.log(vision ? "PASS GUI visual and multimodal search, local preview, explicit text rerank and multi-image citations" : "PASS visual indexing, WebView image preview and explicit model request");
      return;
    }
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
      await finishScan();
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
      await page.locator("#im-file").fill(path.join(root, filename));
      await page.locator("#im-preview").click();
      await page.locator("#im-list label").filter({ hasText: "1 条事件" }).locator("input").check();
      await page.locator("#im-ingest").click();
      await finishScan();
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
      await page.locator("#im-file").fill(exportFile);
      await page.locator("#im-preview").click();
      await page.locator("#im-list label").filter({ hasText: "Synthetic permitted room" }).locator("input").check();
      await page.locator("#im-ingest").click();
      await finishScan();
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
    await page.locator("#sources-page h1").filter({ hasText: "数据源" }).waitFor();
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
      await finishScan();
      assert.equal(modelRequests, 0);
      await page.locator("#retrieval-mode").selectOption("lexical");
      await openPreview("ALPHA_DOCUMENT", "decision.txt", "three attempts");
      await Promise.race([firstFactRequest, new Promise((_, reject) => {
        const timer = setTimeout(() => reject(Error("Background fact extraction did not start")), 25000);
        timer.unref();
      })]);
      await openPreview("ALPHA_DOCUMENT", "decision.txt", "three attempts");
      releaseFactRequest();
      await page.locator("#agent-maintain-status").filter({ hasText: "1 条有原文支持的知识记录" }).waitFor({ state: "attached" });
      const worker = path.join(packagedRuntime, "kb.exe");
      const run = args => JSON.parse(execFileSync(worker, args, { env, encoding: "utf8", windowsHide: true, timeout: 10000 }));
      const facts = run(["facts", "--data-dir", workspace]);
      assert.deepEqual(facts.entities, []);
      assert.deepEqual(facts.relations, []);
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
    if (process.argv.includes("--large-source")) {
      assert.equal(await page.locator("#retrieval-mode").inputValue(), "hybrid");
      assert.equal(await page.getByRole("button", { name: "LLM 配置" }).count(), 1);
      await clickNav("library");
      assert.equal(await page.locator("#library-page").getByRole("heading", { name: "实体与关系" }).count(), 0);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      await page.locator("#source-field").fill(alpha);
      await page.locator("#ingest").click();
      await finishScan("sources");
      const large = path.join(scratch, "large-source");
      await fs.mkdir(large);
      const count = 6144;
      const file = number => path.join(large, `entry-${String(number).padStart(5, "0")}.txt`);
      for (let offset = 0; offset < count; offset += 64) {
        await Promise.all(Array.from({ length: 64 }, (_, n) => fs.writeFile(file(offset + n), `BULKNOTE synthetic article ${offset + n}.`)));
      }
      await page.locator("#source-field").fill(large);
      await page.locator("#ext-field").fill("txt");
      await page.locator("#large-directory").check();
      await page.locator("#ingest").click();
      await page.locator("#large-scan-dialog[open]").waitFor();
      await page.locator("#large-scan-stage").filter({ hasText: /已发布 [1-9]\d* 批/ }).waitFor();
      await page.locator("#large-scan-background").click();
      await clickNav("search");
      await page.locator("#retrieval-mode").selectOption("lexical");
      await page.locator("#search-source").selectOption({ label: alpha });
      assert.match(await openPreview("ALPHA_DOCUMENT", "decision.txt", "three attempts"), /版本 1/);
      const kb = (...args) => JSON.parse(execFileSync(path.join(packagedRuntime,"kb.exe"), args,
        { env, encoding:"utf8", timeout:20000, windowsHide:true }));
      const status = () => kb("large-source","list",workspace).find(item => item.root === large);
      const checkpoint = status();
      assert.ok(checkpoint.published > 0 && checkpoint.remaining > 0, "close the desktop with an incomplete scan");
      await close();
      const stopped = status();
      assert.ok(stopped.published >= checkpoint.published && stopped.remaining > 0);
      await launch();
      await page.waitForSelector('body[data-ready="true"]');
      await clickNav("sources");
      await row(large).getByText(/扫描完成.*已发布 12 批/).waitFor({timeout:180000});
      assert.equal(status().files,count);
      await clickNav("search");
      await page.locator("#retrieval-mode").selectOption("lexical");
      await page.locator("#search-source").selectOption({ label: large });
      await search("BULKNOTE");
      const first = page.locator(".evidence-item").filter({ hasText: "BULKNOTE" }).first();
      await first.getByRole("button", { name: "核对原文" }).click();
      await page.locator("#evidence-dialog[open]").waitFor();
      await page.locator("#evidence-dialog").getByRole("button", { name: "关闭" }).click();
      await fs.writeFile(file(500), "NEWBULK exact incremental update.");
      await fs.unlink(file(501));
      await fs.writeFile(file(count), "ADDEDBULK exact incremental addition.");
      await clickNav("sources");
      await row(large).getByRole("button", { name: "扫描", exact: true }).click();
      await page.locator("#large-scan-result").getByText(/本轮读取 2 个变化文件/).waitFor({timeout:120000});
      const final = status();
      assert.equal(final.files,count);
      assert.equal(final.report.updated,1);
      assert.equal(final.report.added,1);
      assert.equal(final.report.deleted,1);
      await page.locator("#large-scan-background").click();
      await clickNav("search");
      await page.locator("#search-source").selectOption({ label: large });
      assert.match(await openPreview("NEWBULK", path.basename(file(500)), "exact incremental update"), /版本 2/);
      await clickNav("sources");
      await page.locator("#watch-field").check();
      await page.locator("#watch-status").filter({ hasText: "监控 2 个来源" }).waitFor({timeout:15000});
      await fs.writeFile(file(502),"WATCHEDBULK changed by the source directory watcher.");
      await row(large).getByRole("button", {name:"扫描进度"}).click();
      await page.locator("#large-scan-result").getByText(/本轮读取 1 个变化文件/).waitFor({timeout:30000});
      await page.locator("#large-scan-background").click();
      assert.equal(status().report.read_files,1);
      await clickNav("search");
      await page.locator("#search-source").selectOption({ label:large });
      assert.match(await openPreview("WATCHEDBULK",path.basename(file(502)),"source directory watcher"),/版本 2/);
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({status:"PASS", files:count, checkpoint:stopped.published, resumed_partitions:12-stopped.published,
        searched_while_running:true, background_changed_files:final.report.read_files, watched_changed_files:1, citation_version:2}));
      return;
    }
    if (onlineFirst) {
      assert.equal(modelRequests, 0);
      assert.equal(await page.locator("#model-field").inputValue(), "");
      await page.locator("#source-field").fill(alpha);
      await page.locator("#preview-source").click(); await waitIdle();
      assert.equal(modelRequests, 0);
      await page.locator("#ingest").click();
      await finishScan("search", 120000);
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
      await page.locator("#ingest").click(); await finishScan(); await waitIdle();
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
      await page.locator("#ingest").click(); await finishScan(); await waitIdle();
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
      await watcher.filter({hasText:"来源不可用，保留现有索引"}).waitFor({timeout:15000});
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
    assert.equal(await page.locator("#watch-field").isChecked(), true);
    assert.equal(await page.locator("#watch-mode").inputValue(), "events");
    assert.deepEqual(await page.locator("#sources-page > section > h2").allTextContents(),
      ["数据源管理", "添加目录", "添加聊天记录", "添加数据库"]);
    const watchBounds = await page.locator("label.check").filter({ has: page.locator("#watch-field") }).boundingBox();
    const managerBounds = await page.locator("#source-list").boundingBox();
    assert.ok(watchBounds.width < managerBounds.width - 100, "checkbox label must not span its card");
    await page.locator("#watch-field").uncheck();
    await page.evaluate(async () => {
      window.testScanStages = [];
      await window.__TAURI__.event.listen("scan-progress", ({ payload }) => window.testScanStages.push(payload));
    });
    const malformed = path.join(alpha, "invalid.txt");
    await fs.writeFile(malformed, Buffer.from([0, 65, 0]));
    const started = Date.now();
    await page.locator("#source-field").fill(alpha);
    await page.locator("#preview-source").click();
    await page.locator("#source-preview").getByText(/可导入 4 个文件/).waitFor();
    assert.match(await page.locator("#source-preview").innerText(), /格式不支持 1/);
    await assert.rejects(fs.stat(workspace), { code: "ENOENT" });
    await page.locator("#ingest").click();
    await page.locator("#scan-result").getByText(malformed, { exact: true }).waitFor();
    const stages = await page.evaluate(() => window.testScanStages);
    assert.ok(stages.some(update => update.stage === "discover" && update.path === alpha));
    assert.ok(stages.some(update => update.stage === "parse" && update.total === 4));
    assert.ok(stages.some(update => update.stage === "publish"));
    await finishScan("sources");
    await row(alpha).getByRole("button", { name: "扫描报告" }).click();
    await page.locator("#scan-result").getByText(malformed, { exact: true }).waitFor();
    await page.getByRole("button", {name:"搜索这批资料"}).click();
    assert.ok(await page.locator("#search-source").inputValue());
    await page.locator("#search-source").selectOption("");
    await search("从未登记的项目代号 ZULU_9472 的审批人是谁");
    assert.equal(await page.locator(".evidence-item input:checked").count(), 0);
    assert.ok(await page.locator("#copy-context").isDisabled());
    await search("ALPHA_DOCUMENT");
    assert.equal(await page.locator(".evidence-item input:checked").count(), 1);
    await page.locator("#project-panel > summary").click();
    await page.locator("#project-name").fill("Project Echo");
    await page.locator("#project-members input").first().check();
    await page.locator("#project-save").click();
    assert.match(await page.locator("#search-source").inputValue(), /^project:/);
    await search("ALPHA_DOCUMENT");
    await page.getByRole("button",{name:"收藏到项目"}).first().click();
    if (answers) {
      await page.locator("#answer-panel summary").click();
      await page.locator("#answer-go").click();
      await waitIdle();
      assert.match(await page.locator("#answer-output").innerText(), /three attempts/, await page.locator("#notice").innerText());
      await page.locator("#answer-output button").first().click();
      await waitIdle();
      assert.match(await page.locator("#evidence-text").innerText(), /three attempts/);
      await page.keyboard.press("Escape");
      await page.locator("#answer-panel summary").click();
      report.answer_verified = true;
    }
    await page.locator("#dossier-panel > summary").click();
    await page.locator("#dossier-key").fill("ALPHA_DOCUMENT");
    await page.locator("#dossier-form button").click();
    await waitIdle();
    await page.locator("#dossier-output summary").first().click();
    assert.match(await page.locator("#dossier-output").innerText(), /three attempts/);
    await page.locator("#dossier-panel > summary").click();
    report.dossier_verified = true;
    await page.locator("#project-export").click();
    await waitIdle();
    assert.match(await page.evaluate(() => window.testClipboard), /Project Echo[\s\S]+three attempts/);
    const verifyProjectZoom = async selector => {
      const overflow = await page.locator(selector).evaluate(panel => {
        const original = document.body.style.zoom;
        const overflowing = [];
        for (const zoom of [1, 1.25, 1.5]) {
          document.body.style.zoom = String(zoom);
          for (const element of [panel, ...panel.querySelectorAll("button, input, textarea, select")]) {
            if (!element.offsetWidth) continue;
            const r = element.getBoundingClientRect();
            if (r.right > window.innerWidth + 2 || r.left < -2)
              overflowing.push([zoom,element.id || element.tagName, Math.round(r.right),window.innerWidth]);
          }
        }
        document.body.style.zoom = original;
        return overflowing;
      });
      assert.deepEqual(overflow,[],selector+" controls outside the viewport");
    };
    await page.locator("#team-panel > summary").focus();
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.id), "team-invite");
    await page.locator("#team-text").fill("Synthetic handoff α");
    await page.locator("#team-refs").check();
    await page.locator("#team-save").click();
    await waitIdle();
    const team = page.locator("#team-output");
    assert.match(await team.innerText(), /Synthetic handoff α/);
    await team.getByText("核对引用 1").click();
    await waitIdle();
    assert.match(await team.innerText(), /three attempts/);
    await team.getByText("编辑",{exact:true}).click();
    await waitIdle();
    await page.locator("#team-text").fill("Revised handoff β");
    await page.locator("#team-save").click();
    await waitIdle();
    assert.match(await team.innerText(), /v2[\s\S]+Revised handoff β/);
    assert.doesNotMatch(await team.innerText(), /Synthetic handoff/);
    await verifyProjectZoom("#team-panel");
    await page.locator("#team-invite").press("Enter");
    await verifyProjectZoom("#mcp-device-form");
    assert.match(await page.locator("#mcp-project option:checked").innerText(), /Project Echo/);
    await page.locator("#mcp-device-name").fill("QA coworker");
    await page.locator("#mcp-permission").selectOption("write");
    await page.locator("#mcp-device-form button[type=submit]").click();
    await page.locator(".mcp-device").filter({hasText:"QA coworker"}).waitFor();
    assert.match(await page.locator("#mcp-devices").innerText(), /Project Echo/);
    const probe = net.createServer();
    await new Promise(resolve => probe.listen(0,"127.0.0.1",resolve));
    const rpcPort = probe.address().port;
    await new Promise(resolve => probe.close(resolve));
    await page.locator("#mcp-port").fill(String(rpcPort));
    await page.locator("#mcp-start").click();
    await page.locator("#mcp-status").filter({hasText:"服务运行中"}).waitFor();
    await page.locator(".mcp-device").getByText("复制 Claude Code 配置").click();
    await page.waitForFunction(() => window.testClipboard?.includes("mcpServers"));
    const connection = await page.evaluate(() => {
      const config = JSON.parse(window.testClipboard).mcpServers["heterokb-remote"];
      window.testClipboard = "";
      return config;
    });
    const remote = async (name, args, code = 200) => {
      const res = await fetch(connection.url,{method:"POST",headers:{"Content-Type":"application/json",...connection.headers},
        body:JSON.stringify({jsonrpc:"2.0",id:1,method:"tools/call",params:{name,arguments:args}})});
      assert.equal(res.status,code);
      if (code===200) return (await res.json()).result.structuredContent;
    };
    const handoff = (await remote("project_changes",{before:0})).changes[0];
    assert.match(handoff.excerpt,/Revised handoff/);
    assert.match((await remote("get_evidence",handoff.evidence[0])).excerpt,/three attempts/);
    await page.locator('.nav-item[data-page="search"]').click();
    await team.getByText("编辑",{exact:true}).click();
    await waitIdle();
    await page.locator("#team-text").fill("unpublished draft");
    const receipt = await remote("apply_knowledge_change", {kind:"record.put",record_id:handoff.object_id.slice(7),
      text:"Remote signoff",expected_revision:2,idempotency_key:randomUUID(),evidence:handoff.evidence});
    assert.equal(receipt.revision,3);
    await page.locator("#team-save").click();
    await waitIdle();
    assert.match(await page.locator("#team-status").innerText(),/草稿已保留/);
    await page.locator("#team-load").click();
    await waitIdle();
    assert.equal(await page.locator("#team-text").inputValue(),"unpublished draft");
    assert.match(await team.innerText(),/QA coworker[\s\S]+Remote signoff/);
    await page.locator("#team-cancel").click();
    await page.locator("#project-remove").click();
    await page.locator("#project-confirm[open]").waitFor();
    await page.keyboard.press("Escape");
    await waitIdle();
    assert.equal((await remote("project_changes",{before:0})).changes[0].file_version,3);
    await page.locator("#project-remove").click();
    await page.locator("#project-confirm[open]").waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.value),"cancel");
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement.id),"project-confirm-accept");
    await page.keyboard.press("Enter");
    report.project_keyboard_and_zoom = true;
    await waitIdle();
    assert.equal(await page.locator("#search-source").inputValue(),"");
    await remote("project_changes",{},401);
    await page.locator('.nav-item[data-page="plugins"]').click();
    await page.locator("#mcp-stop").click();
    await page.locator("#mcp-status").filter({hasText:"服务已停止"}).waitFor();
    await page.locator('.nav-item[data-page="search"]').click();
    report.team_verified = true;
    report.team_conflict_and_revocation_verified = true;
    await page.locator("#project-panel > summary").click();
    report.project_verified = true;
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
    await clickNav("sources"); await page.locator("#ingest").click(); await finishScan();
    assert.match(await openPreview("ALPHA_DOCUMENT", "decision.txt", "one attempt"), /版本 2/);
    await clickNav("sources"); await page.locator("#source-field").fill(beta);
    await page.locator("#ingest").click(); await finishScan(); await waitIdle();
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
    await fs.writeFile(path.join(conversations, "sibling.txt"), "SIBLING_SHOULD_BE_UNINDEXED");
    await clickNav("sources");
    await page.locator("#im-file").fill(exportFile);
    await page.locator("#im-preview").click(); await page.locator("#im-count").filter({ hasText: "0 / 2" }).waitFor();
    await page.locator("#im-ingest").click(); await page.locator("#notice").filter({ hasText: "至少选择一个" }).waitFor();
    await page.locator("#im-list label").filter({ hasText: "g-1" }).locator("input").check();
    await page.locator("#im-ingest").click(); await finishScan("sources");
    assert.equal(await row(exportFile).count(), 1);
    assert.equal(await row(conversations).count(), 0);
    await clickNav("search");
    await page.locator("#search-source").selectOption({ label: exportFile });
    await openPreview("ALLOWED_MARKER", "two-rooms.json", "ALLOWED_MARKER");
    await search("EXCLUDED_MARKER");
    assert.ok(!(await page.locator("#evidence").innerText()).includes("private note"));
    await page.locator("#search-source").selectOption("");
    await search("SIBLING_SHOULD_BE_UNINDEXED");
    assert.ok(!(await page.locator("#evidence").innerText()).includes("sibling.txt"));
    assert.equal((await fs.readFile(exportFile, "utf8")), exported);
    await clickNav("sources");
    await page.locator("#engine-template").click();
    await page.locator("#notice").filter({ hasText: "已复制模板" }).waitFor();
    const template = JSON.parse(await page.evaluate(() => window.testClipboard));
    assert.match(template.connections[0].dsn, /host=YOUR_HOST.*user=YOUR_USERNAME.*password=YOUR_PASSWORD/);
    for (const name of ["primary_db", "analytics_db"]) {
      const manifest = path.join(scratch, name + ".kb-engines.json");
      const content = structuredClone(template);
      content.connections[0].name = name;
      if (name === "analytics_db") {
        delete content.connections[0].dsn;
        content.connections[0].dsn_env = "TEST_POSTGRES_DSN";
      }
      await fs.writeFile(manifest, JSON.stringify(content));
      await page.locator("#manifest-field").fill(manifest);
      await page.locator("#manifest-add").click();
      await row(manifest).getByText("数据库清单 · 已启用").waitFor();
      await waitIdle();
    }
    await clickNav("sql");
    await page.locator("#sql-advanced > summary").click();
    await page.locator("#copy-catalog").click(); await waitIdle();
    const catalog = await page.evaluate(() => window.testClipboard);
    assert.match(catalog, /primary_db/); assert.match(catalog, /analytics_db/);
    await clickNav("sources");
    const analyticsManifest = path.join(scratch, "analytics_db.kb-engines.json");
    await row(analyticsManifest).getByRole("button", { name: "停用" }).click();
    await row(analyticsManifest).getByText("数据库清单 · 已停用").waitFor();
    await row(analyticsManifest).getByRole("button", { name: "启用" }).click();
    await row(analyticsManifest).getByText("数据库清单 · 已启用").waitFor();
    await row(analyticsManifest).getByRole("button", { name: "移除", exact: true }).click();
    await row(analyticsManifest).waitFor({ state: "detached" });
    assert.ok(await fs.stat(analyticsManifest));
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
    await row(alpha).getByRole("button", { name: "扫描", exact: true }).click();
    await finishScan("sources");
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
    await clickNav("sources");
    assert.equal(await row(alpha).getByRole("button", { name: "查看 SQL 计划" }).count(), 0);
    await clickNav("sql");
    await page.locator("#sql").fill("SELECT object_id, file_version, path, excerpt FROM knowledge.objects WHERE kind='chunk' AND path LIKE '%decision.txt'");
    await page.locator("#plan-button").click();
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
    Object.assign(report, { status: "PASS", desktop: (await page.locator(".version").innerText()), preview_files: 4, skipped: 1,
      pdf_page: 2, message_id: "m-101", text_line: 1, updated_version: 2, unchanged_inputs: true,
      clipboard_payload_verified: true, stale_copy_blocked: true, source_scope_verified: true,
      disable_restart_enable_remove: true, im_selection_verified: true, single_file_scope: true, live_scan_progress: true,
      database_catalog_and_management: true, backup_restore_verified: true, workspace_migration_verified: true, example_plan_verified: true, source_sql_plan_and_citation: true });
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

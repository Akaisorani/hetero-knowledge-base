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
  if (process.argv.includes("--connectors")) {
    env.HKB_IM_QQ_SECRET = require("node:crypto").randomBytes(16).toString("hex");
    delete env.HKB_IM_WECHAT_TOKEN;
  }
  const packagedRuntime = bundled ? path.join(path.dirname(desktop), "runtime") : env.KB_DESKTOP_RUNTIME;
  if (bundled) {
    for (const name of ["KB_DESKTOP_PROJECT", "KB_DESKTOP_RUNTIME", "OPENSSL_DIR", "OPENSSL_ROOT_DIR",
      "CARGO_HOME", "RUSTUP_HOME", "PYTHONPATH", "VSINSTALLDIR", "VCToolsInstallDir", "ORT_DYLIB_PATH"]) delete env[name];
    const systemRoot = env.SystemRoot || env.SYSTEMROOT;
    env.PATH = [systemRoot, path.join(systemRoot, "System32")].join(";");
  } else env.KB_DESKTOP_PROJECT = repo;
  for (const key of ["KB_ENGINE_MANIFEST", "KB_LLM_API_KEY", "DEEPSEEK_API_KEY", "KB_LLM_API_URL", "KB_LLM_PROTOCOL", "KB_LLM_MODEL"]) delete env[key];
  let child, browser, page, imInbox;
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
  const formats = process.argv.includes("--format-only");
  const formatSketches = [], replyPackets=[];
  const proofTexts=["Atlas 每批最多索引 512 个文件，让首批结果尽早可查，也减少中断后需要重复的工作。","Atlas 逐批保存检查点。重启后只需继续未完成的批次，已提交的资料仍然可以检索。"];
  let replyMode="ok";
  if (answers || formats || process.argv.includes("--memory-topics")) {
    delete env.KB_ENTERPRISE_MODEL_CONFIG;
    modelServer = http.createServer(async (request, response) => {
      let body = "";
      for await (const part of request) body += part.toString();
      const packet = JSON.parse(JSON.parse(body).messages[1].content);
      if (packet.review && process.argv.includes("--memory-topics")) {
        replyPackets.push(packet);
        const keep = packet.review.flatMap(group => group.map(note => note.n));
        response.writeHead(200,{"Content-Type":"application/json"});
        response.end(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify({keep})}}]}));
        return;
      }
      if (packet.notes && process.argv.includes("--memory-topics")) {
        replyPackets.push(packet);
        const picks = packet.notes.map(({n,text}) => ({n,group:1,quote:text}));
        response.writeHead(200,{"Content-Type":"application/json"});
        response.end(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify({picks})}}]}));
        return;
      }
      if (process.argv.includes("--synthesis-trial")) {
        replyPackets.push(packet);
        if (replyMode==="slow") await new Promise(resolve=>setTimeout(resolve,3500));
        const claims=proofTexts.map((statement,i)=>({id:"c"+(i+1),statement}));
        const reviews=claims.map(({id,statement})=>{
          const hit=packet.sources?.find(s=>s.excerpt.includes(statement));
          return {id,evidence:hit?[{source:hit.source,quote:statement}]:[],need:null};
        });
        const value=packet.task==="draft_claims"?{claims}:packet.task==="review_claims"?{reviews}:
          {supported_ids:replyMode==="reject"?[]:["c1","c2"]};
        response.writeHead(replyMode==="error"?400:200,{"Content-Type":"application/json"});
        response.end(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify(value)}}]}));
        return;
      }
      if (formats) {
        if (packet.layout) formatSketches.push(packet);
        const code = "fields(lines(), '|', [0,1])";
        response.writeHead(200,{"Content-Type":"application/json"});
        response.end(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify({code})}}]}));
        return;
      }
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
      // Search may request a synthesis or background headings independently of fact extraction.
      if (!Array.isArray(input.objects)) {
        response.setHeader("Content-Type","application/json");
        const empty = {titles:[],claims:[],reviews:[],supported_ids:[]};
        response.end(JSON.stringify({choices:[{finish_reason:"stop",message:{content:JSON.stringify(empty)}}]}));
        return;
      }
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
    const installTestClipboard = () => {
      const expandOptions = () => {
        for (const id of ["search-options", "source-options"]) {
          const details = document.getElementById(id);
          if (details) details.open = true;
        }
      };
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", expandOptions, {once:true});
      else expandOptions();
      Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
        writeText: async value => { window.testClipboard = value; },
      } });
    };
    await context.addInitScript(installTestClipboard);
    // CDP may attach after the startup document has already loaded.
    // Navigating before workspace initialization finishes can reset the active page.
    await page.waitForSelector('body[data-ready="true"]');
    await page.evaluate(installTestClipboard);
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
  const manualOnly = async () => page.locator("#answer-auto").evaluate(el=>{
    if (el.checked) {el.checked=false;el.dispatchEvent(new Event("change"));}
  });
  const search = async query => {
    if (!process.argv.includes("--synthesis-trial")) await manualOnly();
    await page.locator("#question").fill(query);
    await page.locator("#search-form [type=submit]").click();
    await waitIdle();
  };
  const row = root => page.locator(".source-row").filter({ has: page.getByText(root, { exact: true }) });
  const openPreview = async (query, filename, expected, lang="zh-CN", capture=null) => {
    await search(query);
    const result = page.locator(".evidence-item").filter({ hasText: filename }).filter({ hasText: expected }).first();
    await result.getByRole("button", { name: lang==="en"?"Check original":"核对原文" }).click();
    await page.locator("#evidence-dialog[open]").waitFor();
    const location = await page.locator("#evidence-location").innerText();
    assert.ok((await page.locator("#evidence-text").innerText()).includes(expected));
    if(capture) await page.screenshot({path:capture});
    await page.locator("#evidence-dialog").getByRole("button", { name: lang==="en"?"Close":"关闭" }).click();
    return location;
  };
  const requestClose = () => {
    // Send WM_CLOSE only to the process started by this test.
    execFileSync("powershell.exe", ["-NoProfile", "-Command", "(Get-Process -Id " + child.pid + ").CloseMainWindow()"], { windowsHide: true, stdio: "ignore" });
  };
  const expectExit = async () => {
    for (let i = 0; i < 60 && child.exitCode === null; i++) await new Promise(r => setTimeout(r, 100));
    assert.equal(child.exitCode, 0, "direct exit should close the process");
  };
  const close = async () => {
    const running = () => child && child.exitCode === null && !child.signalCode;
    if (running()) {
      requestClose();
      await page?.locator("#close-dialog[open] #close-exit").click({timeout:2000}).catch(() => {});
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
    if (process.argv.includes("--window-close")) {
      await require("./window-close.cjs")({page, child, clickNav, requestClose});
      await expectExit();
      await close();
      await launch();
      assert.equal(await page.locator("#close-action").inputValue(), "exit");
      requestClose();
      await expectExit();
      assert.deepEqual(errors, []);
      console.log("Window close and tray checks passed");
      return;
    }
    if (process.argv.includes("--connectors")) {
      await require("./connectors.cjs")({page,workspace,clickNav,waitIdle,secret:env.HKB_IM_QQ_SECRET});
      assert.deepEqual(errors, []);
      return;
    }
    if (process.argv.includes("--updates-live")) {
      await clickNav("general");
      await page.waitForFunction(() => document.querySelector("#update-version").textContent.startsWith("HKB "));
      const source = page.locator("#update-source");
      for (const name of ["sas207", "github"]) {
        await source.selectOption(name, {timeout:45000});
        await page.waitForFunction(() => !document.querySelector("#update-check").disabled, null, {timeout:45000});
        const state = await page.locator("#update-state").innerText();
        console.log(name, state);
        assert.match(state, /当前已是最新版本|发现新版本|up to date|new version|available/i);
      }
      assert.deepEqual(errors, []);
      return;
    }
    if (process.argv.includes("--languages")) {
      page.setDefaultTimeout(14000);
      const out=path.join(repo,".local","v13-ui",randomUUID());
      await fs.mkdir(out,{recursive:true});
      await clickNav("general");
      for(const lang of ["en","zh-CN"]){
        await page.locator("#language").selectOption(lang);
        await page.waitForSelector('html[lang="'+lang+'"] body[data-ready="true"]');
        await waitIdle();
        assert.equal(await page.locator("#language").inputValue(),lang);
        assert.equal(await page.locator("#general-page").isVisible(),true);
        assert.equal(await page.locator('[id^="link-settings-"]').count(),0);
        await page.locator("#scope-home").click();
        assert.ok(await page.locator("#scope-list .current").count()<=1);
        assert.equal(await page.locator("#scope-list").getByText(/All active sources|全部已启用/).count(),0);
        await page.keyboard.press("Escape");
        for(const width of [900,1024,1440]){
          await page.setViewportSize({width,height:840});
          for(const id of ["general","sources","plugins","remote","search","library","market","llm","sql"]){
            await clickNav(id);
            await page.waitForTimeout(120);
            const layout=await page.evaluate(()=>({
              scroll:document.documentElement.scrollWidth-innerWidth,
              clipped:[...document.querySelectorAll("button, .nav-item")].filter(e=>e.clientWidth && e.scrollWidth>e.clientWidth+4).map(e=>e.id||e.innerText),
              chinese:document.querySelector("main").innerText.split("\n").filter(s=>/[一-鿿]/.test(s)).slice(0,6)
            }));
            if(layout.scroll>1 || layout.clipped.length || lang==="en" && layout.chinese.length) console.log(id,width,lang,layout);
            assert.deepEqual(layout.clipped,[],id+" clipped controls");
            assert.ok(layout.scroll<=1,id+" overflows horizontally");
            if(width===1024) await page.screenshot({path:path.join(out,lang+"-"+id+".png")});
          }
        }
        await clickNav("general");
      }
      // Reuse exactly one local generation and the same query in both locales.
      page.setDefaultTimeout(90000);
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      await page.locator("#source-field").fill(alpha);
      await page.locator("#ingest").click();
      await finishScan();
      await page.setViewportSize({width:900,height:840});
      for(const lang of ["zh-CN","en"]){
        await clickNav("general");
        await page.locator("#language").selectOption(lang);
        await page.waitForSelector('html[lang="'+lang+'"] body[data-ready="true"]');
        await waitIdle();
        await clickNav("search");
        await page.locator("#search-options").evaluate(el=>el.open=true);
        await page.locator("#retrieval-mode").selectOption("lexical");
        const location=await openPreview("ALPHA_DOCUMENT","decision.txt",originalText,
          lang,path.join(out,lang+"-evidence.png"));
        assert.ok(location.includes(path.join(alpha,"decision.txt")),location);
        assert.match(location,lang==="en"?/Version 1/:/版本 1/);
      }
      assert.deepEqual(errors,[]);
      console.log("PASS bilingual navigation, single selection, layout and evidence",out);
      return;
    }
    if(process.argv.includes("--audit-links")){
      const dest=path.join(repo,".local",process.env.KB_AUDIT_AFTER?"links-after":"links-before");
      await fs.mkdir(dest,{recursive:true});
      for(const id of ["library","sources","remote","plugins","search","sql","market","llm"]){
        await clickNav(id);
        await page.waitForTimeout(850);
        await page.screenshot({path:path.join(dest,id+".png")});
      }
      assert.deepEqual(errors,[]);
      console.log("PASS desktop screenshot audit",dest);
      return;
    }
    if (process.argv.includes("--link-reuse")) {
      const helper = path.join(packagedRuntime,"link","kb-link.exe");
      const home = path.join(scratch,"test-host");
      const command = action => JSON.parse(execFileSync(helper,[action,"--home",home],
        {env,encoding:"utf8",windowsHide:true,timeout:20000}));
      const request = request => page.evaluate(request =>
        window.__TAURI__.core.invoke("knowledge_links",{request}),request);
      const port = await new Promise((resolve,reject)=>{
        const s=net.createServer().on("error",reject);
        s.listen(0,"127.0.0.1",()=>{const {port}=s.address();s.close(()=>resolve(port));});
      });
      const gateway = "127.0.0.1:"+port;
      command("center");
      const router = spawn(process.env.KB_TEST_PYTHON || "python",["-B",path.join(repo,"integrations/link/gateway.py"),
        "--port",String(port)],{windowsHide:true});
      const server = spawn(helper,["serve","--managed","--no-lan","--home",home,"--gateway",gateway],
        {env,windowsHide:true});
      let log="";
      server.stdout.on("data",chunk=>log+=chunk);
      try {
        for(let i=0;i<100;i++){
          try { if(JSON.parse(await fs.readFile(path.join(home,"sharing-status.json"))).online) break; } catch {}
          await page.waitForTimeout(200);
        }
        const {server_id,join_code:code} = command("invite");
        const join={server_id,code,gateway};
        const first = await request({action:"discover",...join});
        const {id} = await request({action:"enroll",...join,username:"reader",ids:[first.workspaces[0].workspace_id]});
        await assert.rejects(request({action:"invalid"}));
        for(let i=0;i<5;i++) assert.ok((await request({action:"libraries"})).libraries.some(l=>l.id===id));
        assert.equal(log.match(/INFO host (Direct|Relay) ready/g)?.length,1);
        await request({action:"forget",library:id});
        assert.ok(!(await request({action:"libraries"})).libraries.some(l=>l.id===id));
        const relay = {action:"update-relay",enabled:true,source:"github"};
        assert.equal((await request(relay)).running,true);
        await page.waitForTimeout(1200);
        assert.equal((await request({...relay,refresh:true})).running,true);
        assert.equal((await request({...relay,enabled:false})).running,false);
        assert.deepEqual(errors,[]);
        console.log("PASS desktop discovery, enrollment, error and catalog on one session, forget and update relay lifecycle");
      } finally {
        server.stdin.end();
        if(server.exitCode===null) await new Promise(resolve=>server.once("exit",resolve));
        router.kill();
      }
      return;
    }
    if(["--links","--remote-only","--remote-mcp"].some(flag=>process.argv.includes(flag))){
      await require("./links.cjs")(page,scratch,packagedRuntime,env);
      assert.deepEqual(errors,[]);
      return;
    }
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
    if (process.argv.includes("--device-trial")) {
      const source=path.join(scratch,"local-model");
      await fs.mkdir(source);
      await fs.writeFile(path.join(source,"atlas.md"),proofTexts[0]);
      await fs.writeFile(path.join(source,"recovery.md"),proofTexts[1]);
      assert.equal(await page.locator("#answer-auto").isChecked(),false);
      assert.equal(await page.locator("#answer-auto").isDisabled(),true);
      await clickNav("library");
      const select=page.locator("#compute-device");
      await page.waitForFunction(()=>!document.getElementById("compute-device").disabled);
      assert.equal(await select.inputValue(),"auto");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill(path.join(repo,".local","models","multilingual-e5-small"));
      await page.locator("#test-model").uncheck();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      await page.locator("#source-field").fill(source);
      await page.locator("#ext-field").fill("md");
      await page.locator("#ingest").click();
      await finishScan("sources");
      const dir=path.join(env.LOCALAPPDATA,"com.heterokb.desktop","compute");
      const gpu=(await fs.readdir(dir)).find(n=>n.startsWith("gpu-"));
      assert.ok(gpu,"This trial requires a DirectML GPU");
      const status=path.join(dir,gpu,"e5");
      const index=gpu.split("-").pop();
      const policy=()=>page.evaluate(()=>window.__TAURI__.core.invoke("resource_policy",{mode:null}));
      assert.equal((await policy()).index_worker,true,"index worker must be reusable");
      await fs.writeFile(path.join(source,"extra.md"),"A new project record after the first scan.");
      await page.locator("#source-field").fill(source);
      await page.locator("#ingest").click();
      await finishScan();
      assert.equal((await policy()).index_worker,true);
      assert.equal(await fs.readFile(status,"utf8"),"dml:"+index);
      const query=async()=>{
        await page.locator("#retrieval-mode").selectOption("vector");
        await search("Atlas 每批索引多少个文件");
        assert.match(await page.locator(".evidence-item").first().innerText(),/512/);
        assert.equal(await page.locator("#synthesis").isVisible(),false);
      };
      await query();
      assert.equal((await policy()).model_worker,true);
      await page.evaluate(()=>window.__TAURI__.core.invoke("release_reader"));
      const released=await policy();
      assert.equal(released.index_worker,false);
      assert.equal(released.model_worker,false);
      for (const value of [gpu.slice(4,gpu.lastIndexOf("-")),"cpu"]) {
        await clickNav("library");
        await select.selectOption(value);
        await page.waitForFunction(()=>!document.getElementById("compute-device").disabled);
        assert.equal(await select.inputValue(),value);
        await fs.writeFile(status,"pending");
        await clickNav("search");
        await query();
        assert.equal(await fs.readFile(status,"utf8"),value==="cpu"?"pending":"dml:"+index);
      }
      assert.deepEqual(errors,[]);
      console.log("PASS desktop automatic GPU ingest, warm reader switch, CPU-only, no LLM");
      return;
    }
    if (formats) {
      const source=path.join(scratch,"自定义格式");
      await fs.mkdir(source);
      await fs.writeFile(path.join(source,"report.datx"),"name|region|noise\neast|MAGNOLIA|1919\n");
      await fs.writeFile(path.join(source,"other.datx"),"name|region|noise\nwest|JUNIPER|2020\n");
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      if (process.argv.includes("--table-trial")) {
        const lab=path.join(repo,".local","table-oracle");
        const cases=JSON.parse(await fs.readFile(path.join(lab,"oracle.json"),"utf8"));
        const query=id=>cases.find(c=>c.id===id).question;
        await page.setViewportSize({width:1400,height:850});
        await page.locator("#source-field").fill(path.join(lab,"inputs"));
        await page.locator("#ext-field").fill("xlsx,txt,csv");
        await page.locator("#large-directory").check();
        await page.locator("#ingest").click();
        await page.locator("#large-scan-dialog[open]").waitFor({timeout:12000});
        await page.locator("#large-scan-background").filter({hasText:"关闭"}).waitFor({timeout:60000});
        await page.locator("#large-scan-background").click();
        await clickNav("search");
        await page.locator("#search-source").selectOption("");
        await page.locator("#retrieval-mode").selectOption("hybrid");
        await page.locator("#search-options").evaluate(el=>el.open=false);
        const panel=page.locator("#analytic-result");
        await search(query("spring-summary"));
        await panel.waitFor({timeout:12000});
        const text=await panel.innerText();
        for(const value of ["12003","112003.10","51876.54","状态=入账"]) assert.ok(text.includes(value),text);
        await page.screenshot({path:path.join(lab,"desktop.png")});
        await panel.getByText("查看检索结果",{exact:true}).click();
        assert.equal(await panel.isVisible(),false);
        await search(query("budget"));
        assert.equal(await panel.locator(".table-analysis").count(),3,await panel.innerText());
        for(const [i,label] of ["预算金额","实付金额"].entries()){
          await panel.getByText("核对索引内容",{exact:true}).nth(i).click();
          await page.locator("#evidence-dialog[open]").waitFor({timeout:5000});
          assert.ok((await page.locator("#evidence-text").innerText()).includes(label));
          await page.keyboard.press("Escape");
        }
        await search("北港计量站");
        assert.equal(await panel.isVisible(),false);
        assert.deepEqual(errors,[]);
        console.log("PASS table statistics, sheet proofs, return to search");return;
      }
      if (process.argv.includes("--synthesis-trial")) {
        const folder=path.join(scratch,"Atlas 项目设计与开发评审 · 历史版本和回归测试资料库");
        await fs.mkdir(folder);
        for (const [i,filename] of ["目录扫描设计.md","断点恢复测试.md"].entries()) {
          await fs.writeFile(path.join(folder,filename),proofTexts[i]);
        }
        await fs.writeFile(path.join(folder,"任务调度.rs"),"// Atlas 索引任务在后台执行，前台检索优先。");
        await page.locator("#source-field").fill(folder);
        await page.locator("#ext-field").fill("md,rs");
        await page.locator("#ingest").click();
        await finishScan();
        await page.locator("#search-options").evaluate(el=>el.open=false);
        const q="Atlas 大目录为什么分批索引？中断后怎么恢复？";
        const modelCalls=()=>replyPackets.filter(p=>p.task==="draft_claims").length;
        const out=path.join(repo,".local","synthesis");
        await fs.mkdir(out,{recursive:true});
        const shot=async(key,width=1440,height=900)=>{
          await page.setViewportSize({width,height});
          await page.evaluate(()=>window.scrollTo(0,0));
          await page.waitForTimeout(280);
          await page.screenshot({path:path.join(out,key+".png")});
          const sizes=await page.evaluate(()=>{
            const rect=id=>document.getElementById(id).getBoundingClientRect();
            return [document.documentElement.scrollWidth<=innerWidth+1,rect("scope-control").width,
              Math.abs(rect("question").top-rect("scope-control").top),rect("question").width];
          });
          assert.ok(sizes[0] && sizes[1]<260 && sizes[2]<5 && sizes[3]>240,JSON.stringify(sizes));
        };
        await page.setViewportSize({width:1440,height:900});
        assert.ok(await page.locator("#answer-auto").isChecked());
        await search(q);
        await page.locator("#answer-output .cite-chip").first().waitFor({timeout:20000});
        await waitIdle();
        assert.equal(modelCalls(),1);
        if (process.argv.includes("--readme")) {
          const gallery=path.join(repo,"docs","screenshots");
          await fs.mkdir(gallery,{recursive:true});
          await page.waitForTimeout(550);
          await page.screenshot({path:path.join(gallery,"search.png")});
          const fraud = path.join(scratch, "fraud");
          execFileSync(path.join(packagedRuntime, "kb.exe"), ["fraud-init", "--fraud-dir", fraud, "--users", "256"],
            {cwd:scratch,env,windowsHide:true,timeout:90000});
          await page.evaluate(dir=>{
            const key="hetero-kb.settings.v03";
            localStorage.setItem(key,JSON.stringify({...JSON.parse(localStorage.getItem(key)),fraud:dir}));
          },fraud);
          await page.reload();
          await page.waitForSelector('body[data-ready="true"]');
          await waitIdle();
          await clickNav("sql");
          await page.locator("#assistant-panel summary").click();
          await page.setViewportSize({width:1440,height:1080});
          const sql = [
            "SELECT u.user_id, g.hops",
            "FROM fraud.user_behavior AS u",
            "CROSS JOIN LATERAL GRAPH_TABLE (fraud.social",
            "  MATCH p = ANY SHORTEST (a:Person)-[:Knows]->{1,3}(b:Person)",
            "  WHERE a.id = u.user_id AND b.id = 73",
            "  COLUMNS (PATH_LENGTH(p) AS hops)",
            ") AS g LIMIT 12"
          ].join("\n");
          await page.locator("#sql").fill(sql);
          await page.locator("#run-button").click();
          await waitIdle();
          await page.locator("#results tbody tr").first().waitFor({state:"attached",timeout:12000});
          await page.locator('[data-output="plan"]').click();
          await page.locator("#tree .node-select").filter({hasText:"GraphApplyExec"}).first().click({timeout:6000});
          await page.evaluate(()=>window.scrollTo(0,0));
          await page.waitForTimeout(450);
          await page.screenshot({path:path.join(gallery,"query-plan.png")});
          assert.deepEqual(errors,[]);
          console.log("PASS README search citations and executed graph plan");
          return;
        }
        replyPackets.length=0;
        await clickNav("library");
        const device=page.locator("#compute-device");
        await device.selectOption("cpu");
        await page.locator("#compute-hint").filter({hasText:"使用 CPU 运行本地模型"}).waitFor({timeout:6000});
        await page.reload();
        await page.waitForSelector('body[data-ready="true"]');
        await page.waitForFunction(()=>document.getElementById("compute-device").value==="cpu");
        if (await device.locator("option").count()>2) {
          await device.selectOption({index:2});
          await page.locator("#compute-hint").filter({hasText:/优先使用 GPU|缺少显卡运行库/}).waitFor({timeout:6000});
        }
        await device.selectOption("auto");
        await page.waitForFunction(()=>!document.getElementById("compute-device").disabled);
        await clickNav("search");
        await page.locator("#answer-panel summary").click();
        await page.locator("#answer-auto").uncheck();
        await page.reload();
        await page.waitForSelector('body[data-ready="true"]');
        await clickNav("search");
        await page.locator("#search-options").evaluate(el=>el.open=false);
        assert.equal(await page.locator("#answer-auto").isChecked(),false);
        await search(q);
        assert.ok(await page.locator(".evidence-item").count()>0,await page.locator("#notice").innerText());
        assert.equal(modelCalls(),0);
        await page.locator("#answer-go").click();
        await waitIdle();
        assert.doesNotMatch(await page.locator("#answer-learning").textContent(),/置信度不足|未自动保存/);
        await shot("desktop");
        const answer=page.locator("#answer-output");
        assert.equal(await answer.locator(".cite-chip").count(),2,JSON.stringify([await answer.innerText(),await page.locator("#notice").innerText(),replyPackets.map(p=>[p.task,p.sources?.length])]));
        assert.equal(await page.locator("#graph-node-picker option[data-role=answer]").count(),1);
        await page.locator("#graph-legend [data-role=answer]").click();
        assert.match(await page.locator("#graph-node-detail").innerText(),/引用原文/);
        await page.locator("#graph-open-proof").click();
        assert.equal(await page.evaluate(()=>document.activeElement.id),"answer-output");
        await shot("compact",1024,720);
        await shot("wide",1680,960);
        await page.setViewportSize({width:1440,height:900});
        await answer.locator(".cite-chip").first().click();
        await page.locator("#evidence-dialog[open]").waitFor({timeout:5000});
        assert.ok((await page.locator("#evidence-text").textContent()).includes("512"));
        await page.keyboard.press("Escape");
        await page.locator("#answer-sources").click();
        assert.equal(await page.locator("#answer-quotes .quote-row").count(),2);
        await page.locator("#show-hits").click();
        assert.ok(await page.locator(".evidence-item").first().isVisible());
        await page.locator("#show-citations").click();
        assert.ok(await page.locator(".quote-row").first().isVisible());
        await page.locator("#answer-copy").click();
        await waitIdle();
        assert.match(await page.evaluate(()=>window.testClipboard),/512[\s\S]+目录扫描设计.md[\s\S]+断点恢复测试.md/);
        await page.locator("#answer-panel summary").click();
        await page.locator("#answer-auto").check();
        await page.locator("#answer-panel summary").click();
        await page.locator("#search-source").selectOption({index:1});
        assert.equal(await page.locator("#synthesis").isVisible(),false);
        await search(q);
        await answer.locator(".cite-chip").first().waitFor({timeout:20000});
        await waitIdle();
        assert.equal(modelCalls(),2);
        await shot("scope",1024,720);
        assert.deepEqual(await page.locator("#answer-quotes strong").allTextContents(),["目录扫描设计.md","断点恢复测试.md"]);
        await page.locator("#question").fill("另一条问题");
        assert.equal(await page.locator("#synthesis").isVisible(),false);
        await page.reload();
        await page.waitForSelector('body[data-ready="true"]');
        await clickNav("search");
        assert.ok(await page.locator("#answer-auto").isChecked());
        await page.locator("#search-options").evaluate(el=>el.open=false);
        replyMode="slow";
        await page.locator("#question").fill(q);
        await page.locator("#search-form [type=submit]").click();
        await page.getByRole("button",{name:"停止生成"}).waitFor({timeout:12000});
        await page.waitForTimeout(300);
        await page.getByRole("button",{name:"停止生成"}).click();
        await waitIdle();
        assert.match(await answer.textContent(),/停止生成/);
        assert.ok(await page.locator(".evidence-item").count()>0);
        replyMode="reject";
        await search(q);
        await answer.getByText(/不足以支持/).waitFor({timeout:20000});
        assert.equal(await answer.locator(".cite-chip").count(),0);
        replyMode="error";
        await search(q);
        await answer.getByText("重试",{exact:true}).waitFor({timeout:20000});
        assert.ok(await page.locator(".evidence-item").count()>0);
        replyMode="ok";
        await answer.getByText("重试",{exact:true}).click();
        await waitIdle();
        assert.equal(await answer.locator(".cite-chip").count(),2);
        await fs.writeFile(path.join(folder,"目录扫描设计.md"),"Atlas 内容已变更。");
        await page.evaluate(()=>window.testClipboard="unchanged");
        await page.locator("#answer-copy").click();
        await waitIdle();
        assert.equal(await page.evaluate(()=>window.testClipboard),"unchanged");
        await clickNav("library");
        await manualOnly();
        await page.locator("#workspace-field").fill(path.join(scratch,"independent"));
        await page.locator("#save-settings").click();
        await waitIdle();
        assert.equal(await page.locator("#answer-auto").isChecked(),true);
        await clickNav("llm");
        await page.locator("#agent-query").uncheck();
        assert.equal(await page.locator("#answer-auto").isChecked(),false);
        await page.locator("#agent-query").check();
        assert.equal(await page.locator("#answer-auto").isChecked(),true);
        assert.equal(await page.locator("#answer-output").textContent(),"");
        assert.deepEqual(errors,[]);
        console.log("PASS manual + automated desktop answers, citations, reload, scope, uncertainty, failure, retry, stale copy, three widths");
        return;
      }
      if (process.argv.includes("--graph-roles")) {
        await clickNav("search");
        await page.setViewportSize({width:1440,height:900});
        const roles=await page.evaluate("("+await fs.readFile("apps/desktop/tests/graph-roles.js","utf8")+")()");
        assert.equal(new Set(roles.map(r=>r[0])).size,5);
        assert.equal(roles.length,16);
        await page.locator("#graph-full").click();
        await page.waitForTimeout(300);
        if(process.env.KB_GRAPH_SHOTS)await page.screenshot({path:path.join(process.env.KB_GRAPH_SHOTS,"mixed-graph.png")});
        await page.locator("#graph-legend [data-role=memory]").click();
        assert.match(await page.locator("#graph-node-detail").textContent(),/确定采用线性核/);
        await page.locator("#graph-legend [data-role=memory]").click();
        assert.match(await page.locator("#graph-node-detail").textContent(),/实验阶段小结/);
        await page.setViewportSize({width:960,height:680});
        await page.waitForTimeout(300);
        assert.ok(await page.locator("#knowledge-graph").evaluate(el=>el.scrollWidth<=el.clientWidth+1));
        console.log("PASS graph roles, formats, version safety, navigation and cleanup");
        return;
      }
      if (process.argv.includes("--wmf-trial")) {
        // Optional local course fixture. No real path or course material in the repository.
        const folder=path.join(scratch,"Equations");
        await fs.mkdir(folder);
        await fs.copyFile(process.env.KB_TEST_WMF_DECK,path.join(folder,"lecture.pptx"));
        await page.locator("#source-field").fill(folder);
        await page.locator("#ext-field").fill("pptx");
        await page.locator("#ingest").click();
        await finishScan();
        await page.locator("#retrieval-mode").selectOption("lexical");
        await search("Lagrangian primal formula");
        const hit=page.locator(".evidence-item").filter({hasText:"第 13 张幻灯片"}).first();
        await hit.getByRole("button",{name:"在图谱中显示"}).click();
        await page.locator("#graph-open-proof").click();
        await page.waitForSelector("#evidence-dialog[open]",{timeout:30000});
        assert.match(await page.locator("#evidence-text").innerText(),/PU-SVM/);
        const sizes=await page.locator("#slide-pictures img").evaluateAll(async imgs=>
          Promise.all(imgs.map(async img=>{await img.decode();return [img.naturalWidth,img.naturalHeight]})));
        assert.equal(sizes.length,7,JSON.stringify(sizes));
        assert.ok(sizes.every(([w,h])=>w>100 && h>20));
        const dialog=page.locator("#evidence-dialog");
        const dimensions=await dialog.evaluate(el=>[el.clientWidth,el.scrollWidth,el.clientHeight,el.scrollHeight]);
        assert.ok(dimensions[1]<=dimensions[0]+1,JSON.stringify(dimensions));
        await dialog.evaluate(el=>el.scrollTop=0);
        await page.screenshot({path:path.join(repo,".local","qa2","preview.png")});
        await dialog.evaluate(el=>el.scrollTop=el.scrollHeight);
        await page.screenshot({path:path.join(repo,".local","qa2","preview-end.png")});
        await page.mouse.click(12,200);
        assert.equal(await page.locator("#evidence-dialog").isVisible(),false);
        await page.keyboard.press("Escape");
        console.log("PASS graph to preview, 7 embedded WMF equations",sizes);
        return;
      }
      if (process.argv.includes("--design-trial")) {
        const folder=path.join(scratch,"Atlas");
        await fs.mkdir(path.join(folder,".notes"),{recursive:true});
        const git=(...args)=>execFileSync("git",["-c","user.name=Fixture","-c","user.email=test@example.invalid",
          "-c","commit.gpgsign=false",...args],{cwd:folder,windowsHide:true,stdio:"pipe"});
        git("init","-b","main");
        await fs.writeFile(path.join(folder,".notes","分片设计.md"),"Atlas 搜索引擎 · 大目录扫描分批写入，每批最多处理 512 个文件。");
        await fs.writeFile(path.join(folder,"恢复测试.md"),"Atlas 搜索引擎 · 恢复后仅处理未完成的批次，已提交的两批可继续检索。");
        await fs.writeFile(path.join(folder,"private.md"),"PRIVATEGUARD");
        git("add",".notes","恢复测试.md");git("commit","-m","Atlas · 保存批次检查点");
        git("remote","add","origin","https://name:PRIVATEGUARD@example.invalid/atlas");
        const out=path.join(repo,".local","clarity");
        await fs.mkdir(out,{recursive:true});
        const capture=async key=>{
          await page.evaluate(()=>window.scrollTo(0,0));
          await page.waitForTimeout(300);
          await page.screenshot({path:path.join(out,key+".png")});
          assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth+1),key+" horizontal overflow");
        };
        await page.setViewportSize({width:1440,height:900});
        await page.locator("#add-git").click();
        await page.locator("#git-root").fill(folder);
        await page.locator("#git-add").click();
        await waitIdle();
        const status=()=>page.locator("#git-status").textContent();
        assert.match(await status(),/main.*1 条提交.*origin/,await page.locator("#notice").textContent());
        await fs.writeFile(path.join(folder,"计划.md"),"Atlas 搜索引擎 · 支持文档关联检索与引用核对。");
        git("add","计划.md");git("commit","-m","Atlas · 增加计划");
        await page.locator("#git-add").click();
        await waitIdle();
        assert.match(await status(),/2 条提交.*1 条复用/);
        assert.equal(await page.locator(".source-row").filter({hasText:"Git 历史"}).count(),1);
        await page.locator("#source-field").fill(folder);
        await page.locator("#exclude-field").fill("private.md");
        await page.locator("#ingest").click();
        await finishScan("sources");
        await page.locator("#source-options").evaluate(el=>el.open=false);
        for(const key of ["sources","plugins","market","remote","library","llm","sql","search"]){
          await clickNav(key);
          await page.locator("#"+key+"-page").waitFor();
          await waitIdle();
          await capture(key);
        }
        await page.locator("#retrieval-mode").selectOption("lexical");
        await search("PRIVATEGUARD");
        assert.equal(await page.locator(".evidence-item").count(),0);
        await page.locator("#search-options").evaluate(el=>el.open=false);
        await search("Atlas");
        const article=page.locator(".evidence-item").filter({hasText:"分片设计.md"}).filter({hasText:"每批最多处理 512 个文件"}).first();
        await article.locator(".evidence-path").filter({hasText:"分片设计.md"}).waitFor({timeout:4000});
        assert.match(await article.locator("strong").first().textContent(),/Atlas 搜索引擎/);
        await page.locator(".evidence-item").filter({hasText:"Git 版本快照"}).first().waitFor({timeout:8000});
        const searchLocation=page.locator(".evidence-item").filter({hasText:"Git 版本快照"}).first().locator(".evidence-path");
        assert.match(await searchLocation.textContent(),/Git (提交 [a-f0-9]{12}|仓库概览)/);
        await page.locator("#graph-node-picker").selectOption({label:(await page.locator("#graph-node-picker option").filter({hasText:"Git 仓库"}).first().textContent())});
        assert.match(await page.locator("#graph-node-detail").textContent(),/快照 HEAD/);
        await page.locator("#graph-node-picker").selectOption({label:(await page.locator("#graph-node-picker option").filter({hasText:"分片设计.md"}).first().textContent({timeout:5000}))});
        assert.match(await page.locator("#graph-node-detail").textContent(),/提交中记录的变更路径/);
        await capture("results");
        await page.evaluate("("+await fs.readFile("apps/desktop/tests/graph-camera.js","utf8")+")()");
        await page.keyboard.press("Escape");
        assert.equal(await page.locator("#graph-full").getAttribute("aria-pressed"),"false");
        await article.getByRole("button",{name:"在图谱中显示"}).click();
        assert.match(await page.locator("#graph-node-detail").textContent(),/分片设计/);
        // Locating an already visible node keeps its neighbors on screen.
        // Double-click the selected circle at its actual painted position.
        const target=await page.locator("#graph-canvas").evaluate(canvas=>{
          const ctx=canvas.getContext("2d"),arc=ctx.arc,box=canvas.getBoundingClientRect();
          const circles=[];
          ctx.arc=function(x,y,r,...args){
            const p=this.getTransform().transformPoint({x,y});
            circles.push({x:box.left+p.x*box.width/canvas.width,y:box.top+p.y*box.height/canvas.height,r});
            return arc.call(this,x,y,r,...args);
          };
          try{canvas.dispatchEvent(new PointerEvent("pointerleave"));}finally{ctx.arc=arc;}
          return circles.sort((a,b)=>b.r-a.r)[0];
        });
        await page.mouse.dblclick(target.x,target.y);
        assert.ok(await article.evaluate(el=>el===document.activeElement));
        await article.getByRole("button",{name:"在图谱中显示"}).click();
        await page.locator("#graph-open-proof").click();
        await page.locator("#evidence-dialog[open]").waitFor();
        await page.mouse.click(10,180);
        await page.locator("#evidence-dialog").waitFor({state:"hidden",timeout:3000});
        assert.equal(await page.locator("#graph-full").getAttribute("aria-pressed"),"true");
        await page.mouse.click(10,180);
        assert.equal(await page.locator("#graph-full").getAttribute("aria-pressed"),"false");
        await page.setViewportSize({width:1024,height:720});
        await capture("compact");
        await page.locator("#compact-graph").click();
        assert.equal(await page.locator("#graph-full").getAttribute("aria-pressed"),"true");
        await page.keyboard.press("Escape");
        assert.equal(await page.evaluate(()=>document.activeElement.id),"compact-graph");
        for(const key of ["sql","llm","remote","plugins","market","library","sources"]) {
          await clickNav(key); await waitIdle();
          await capture("compact-"+key);
        }
        await page.locator("#quick-search").click();
        await openPreview("Atlas","Git 版本快照","保存批次检查点");
        await openPreview("Atlas","分片设计.md","每批最多处理 512 个文件");
        await page.locator("#scope-home").click();
        await page.locator("#scope-list").getByText("管理本机知识库",{exact:true}).click({timeout:5000});
        await page.locator("#library-page").waitFor({timeout:5000});
        await page.reload();
        await page.waitForSelector('body[data-ready="true"]');
        await clickNav("sources");
        await page.locator("#source-list").getByText("排除规则",{exact:true}).click();
        assert.equal(await page.locator("#exclude-field").inputValue(),"private.md");
        await page.locator("#source-list").getByText("Git 设置",{exact:true}).click();
        assert.equal(await page.locator("#git-root").inputValue(),folder);
        await page.locator("#git-titles").uncheck();
        await page.locator("#git-add").click();
        await waitIdle();
        assert.match(await status(),/2 条提交/);
        await clickNav("search");
        await page.locator("#retrieval-mode").selectOption("lexical");
        await search("Atlas");
        const items=await page.locator(".evidence-item").allTextContents();
        assert.ok(items.length>0 && !items.join("").includes("保存批次检查点"));
        await clickNav("sources");
        await page.locator("#watch-field").check();
        await page.locator("#watch-status").filter({hasText:"监控 2 个来源"}).waitFor({timeout:12000});
        git("switch","-c","topic/preview");
        await page.locator("#source-list").getByText(/Git · topic\/preview/).first().waitFor({timeout:35000});
        await waitIdle();
        await page.locator("#watch-field").uncheck();
        await clickNav("search");
        await openPreview("preview","Git 仓库","topic/preview");
        assert.deepEqual(errors,[]);
        console.log("PASS eight pages at both widths, Git ingest + reuse, hidden documents, exclusions, provenance, graph and shortcuts");
        return;
      }
      if (process.argv.includes("--coverage-trial")) {
        const docs=path.join(scratch,"coverage");
        await fs.mkdir(docs);
        await fs.writeFile(path.join(docs,"archive.txt"),"rareorchid transcript");
        await fs.writeFile(path.join(docs,"guide.txt"),"earlyspindle original");
        await fs.writeFile(path.join(docs,"Editor.rs"),"// originaldraft");
        await page.locator("#ext-field").fill("txt,rs");
        await page.locator("#source-field").fill(docs);
        await page.locator("#ingest").click();
        await finishScan("sources");
        assert.equal(await page.locator("#scan-meter").evaluate(e=>e.value),100);
        await fs.writeFile(path.join(docs,"guide.txt"),"freshtelescope changed");
        await page.locator("#source-list").getByText("文件状态",{exact:true}).first().click();
        const panel=page.locator("#coverage-rows");
        await panel.getByText("原件有变化",{exact:true}).waitFor({timeout:8000});
        await panel.getByText("优先索引",{exact:true}).click();
        await page.locator("#coverage-message").filter({hasText:"已完成"}).waitFor({timeout:15000});
        assert.equal(await panel.getByText("已索引",{exact:true}).count(),3);
        await page.locator("#coverage-dialog").getByText("关闭",{exact:true}).click();
        await clickNav("search");
        await page.locator("#retrieval-mode").selectOption("lexical");
        await openPreview("rareorchid","archive.txt","rareorchid");
        assert.equal(await page.locator("#open-original").evaluate(el=>el.hidden),false);
        const missing=await page.evaluate(async workspace=>{
          try{
            await window.__TAURI__.core.invoke("open_original",{workspace,objectId:"does-not-exist",version:1});
            return "unexpected success";
          }catch(error){return String(error);}
        },workspace);
        assert.match(missing,/引用已变化|not found|invalid|object|不可用/i);
        await clickNav("sources");
        await page.locator("#source-list").getByText("移除索引",{exact:true}).first().click();
        await page.locator("#remove-dialog").getByRole("button",{name:"取消"}).click();
        await clickNav("search");
        for (let i=0;i<2;i++){
          await search("notinthelibrary");
          assert.equal(await page.locator(".evidence-item").count(),0);
          await page.locator("#fix-search").click();
          await search("freshtelescope");
          await page.getByText("这条被漏掉了",{exact:true}).first().click();
          await page.locator("#fix-note").waitFor({state:"hidden",timeout:7000});
        }
        await openPreview("notinthelibrary","guide.txt","freshtelescope");
        await page.locator(".evidence-item").first().getByText("有用",{exact:true}).click();
        await page.getByText("有用 ✓",{exact:true}).first().waitFor({timeout:6000});
        await clickNav("sources");
        await page.locator("#watch-field").check();
        await page.locator("#watch-status").filter({hasText:"监控 1 个来源"}).waitFor({timeout:12000});
        await page.locator("#watch-status").filter({hasText:"索引无变化"}).waitFor({timeout:22000});
        const generation=async()=>JSON.parse(execFileSync(path.join(path.dirname(desktop),"runtime","kb.exe"),
          ["search","rareorchid","--data-dir",workspace,"--retrieval-mode","lexical"],{encoding:"utf8",windowsHide:true})).generation;
        const first=await generation();
        for(let i=0;i<24;i++){
          await fs.writeFile(path.join(docs,"Editor.rs"),"// savedversion"+i);
          await page.waitForTimeout(130);
        }
        await page.waitForTimeout(3000);
        assert.equal(await generation(),first);
        await page.locator("#watch-status").filter({hasText:/第 .* 代/}).waitFor({timeout:25000});
        assert.equal(await generation(),first+1);
        await clickNav("search");
        await openPreview("savedversion23","Editor.rs","savedversion23");
        console.log("PASS editor: 24 saves, one generation, final version verified");
        await clickNav("library");
        await page.locator("#manual-quiet").check();
        await page.locator("#activity-hint").filter({hasText:"降速"}).waitFor({timeout:5000});
        assert.deepEqual(errors,[]);
        console.log("PASS desktop coverage, priority, feedback, query replay and activity controls");
        return;
      }
      await page.locator("#source-field").fill(source);
      await page.locator("#ingest").click();
      await finishScan("sources");
      const entry=page.locator(".source-row").filter({hasText:"自定义格式（格式发现）"});
      assert.match(await page.locator("#source-list").innerText(),/新生成程序 1 · 复用程序 1/,await page.locator("#scan-result").textContent());
      assert.equal(formatSketches.length,1);
      assert.deepEqual(formatSketches[0].layout,["A|A|A","A|A|N"]);
      await entry.getByRole("button",{name:"扫描",exact:true}).click();
      await finishScan("sources");
      assert.match(await entry.innerText(),/复用记录 2/);
      assert.match(await entry.innerText(),/受控读写量 .*只读映射 0 个 .*进程组峰值 [1-9]\d* MiB/);
      assert.equal(formatSketches.length,1);
      await clickNav("search");
      await page.locator("#retrieval-mode").selectOption("lexical");
      await openPreview("MAGNOLIA","report.datx","MAGNOLIA");
      await search("1919");
      assert.equal(await page.locator(".evidence-item").count(),0);
      await clickNav("sources");
      if (process.argv.includes("--publish-trial")) {
        await require("./priority.cjs").publishTrial({page,scratch,workspace});
        assert.deepEqual(errors,[]);
        return;
      }
      if (process.argv.includes("--resource-trial")) {
        await require("./priority.cjs")({page,clickNav,waitIdle,scratch,workspace,source,entry,pid:child.pid});
        assert.deepEqual(errors,[]);
        return;
      }
      if (process.env.KB_WASM_PYTHON) {
        assert.equal(env.LOCALAPPDATA, path.join(scratch, "isolated-appdata"));
        const registry = path.join(env.LOCALAPPDATA, "com.heterokb.desktop", "parsers");
        const moduleBytes = execFileSync(process.env.KB_WASM_PYTHON, ["-I", "-B", "-c",
          "import sys,wasmtime,pathlib;sys.stdout.buffer.write(wasmtime.wat2wasm(pathlib.Path(sys.argv[1]).read_text()))",
          path.join(repo, "examples", "parsers", "label.wat")], {windowsHide:true});
        const sha = createHash("sha256").update(moduleBytes).digest("hex");
        await fs.mkdir(registry, { recursive:true });
        await fs.writeFile(path.join(registry, sha + ".wasm"), moduleBytes);
        await fs.writeFile(path.join(registry, "registry.json"), JSON.stringify({kblabel:sha}));
        const sample = Buffer.alloc(131072);
        sample.write("KBL1\x05\x00ORBIT\xff", "latin1");
        const file = path.join(source, "demo.kblabel");
        await fs.writeFile(file, sample);
        await entry.getByRole("button",{name:"扫描",exact:true}).click();
        await finishScan("sources");
        const summary = await entry.innerText();
        assert.match(summary,/扩展解析 1 · 扩展失败 0/);
        assert.match(summary,/只读映射 1 个/);
        console.log(summary.match(/进程组峰值 \d+ MiB/)[0]);
        assert.equal(formatSketches.length,1);
        assert.deepEqual(await fs.readFile(file), sample);
        await clickNav("search");
        await openPreview("ORBIT","demo.kblabel","ORBIT");
        await clickNav("sources");
      }
      const added=path.join(scratch,"后续增加");
      await fs.mkdir(added);
      await fs.writeFile(path.join(added,"guide.md"),"Ordinary text");
      await page.locator("#source-field").fill(added);
      await page.locator("#ingest").click();
      await finishScan("sources");
      await page.locator("#watch-field").check();
      await page.locator("#watch-status").filter({hasText:"监控 3 个来源"}).waitFor({timeout:15000});
      await fs.writeFile(path.join(added,"late.latefmt"),"item|state|cost\nSecond|HARBOR|42\n");
      await page.locator(".source-row").filter({hasText:"后续增加（格式发现）"}).waitFor({timeout:30000});
      await clickNav("search");
      await openPreview("HARBOR","late.latefmt","HARBOR");
      assert.deepEqual(errors,[]);
      console.log("PASS: desktop format discovery, masked model request, execution, reuse and evidence");
      return;
    }
    if (process.argv.includes("--metadata-only")) {
      const source=path.join(scratch,"元数据测试");
      await fs.mkdir(source);
      const raw=path.join(source,"REPORT_CANARY.h5ad");
      await fs.copyFile(process.env.KB_TEST_HDF,raw);
      await fs.writeFile(path.join(source,"group1.npz"),"NO_PAYLOAD");
      await fs.writeFile(path.join(source,"group2.npz"),"NO_PAYLOAD");
      await fs.writeFile(path.join(source,"guide.txt"),"NORMAL_TEXT_CANARY");
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      await page.locator("#source-field").fill(source);
      await page.locator("#metadata-only").evaluate(el=>el.closest("details").open=true);
      await page.locator("#metadata-only").check();
      assert.ok(await page.locator("#discover-formats").isEnabled());
      await page.locator("#ingest").click();
      await waitIdle();
      await finishScan("sources");
      const entry=page.locator(".source-row").filter({hasText:"元数据测试（格式发现）"});
      await entry.getByRole("button",{name:"扫描",exact:true}).click();
      await finishScan("sources");
      assert.match(await entry.innerText(),/复用记录 2/);
      await clickNav("search");
      await page.locator("#retrieval-mode").selectOption("lexical");
      await openPreview("NORMAL_TEXT_CANARY","guide.txt","NORMAL_TEXT_CANARY");
      await openPreview("REPORT_CANARY","REPORT_CANARY","矩阵维度");
      await search("NO_PAYLOAD");
      assert.equal(await page.locator(".evidence-item").count(),0);
      await clickNav("sources");
      await page.locator("#watch-field").check();
      await fs.rename(raw,path.join(source,"RENAMED_CANARY.h5ad"));
      await entry.filter({hasText:"复用记录 1"}).waitFor({timeout:30000});
      await clickNav("search");
      await openPreview("RENAMED_CANARY","RENAMED_CANARY","矩阵维度");
      assert.deepEqual(errors,[]);
      console.log("PASS: metadata-only indexing, reuse, evidence, payload isolation and source watching");
      return;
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
          const previous=await f("pin").inputValue();
          await f("publish").click();
          await page.locator("#project-confirm-accept").click();
          await page.waitForFunction(pin=>document.querySelector("#cloud-pin").value!==pin ||
            document.querySelector("#cloud-message").classList.contains("error"),previous,{timeout:30000});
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
      await page.locator("#file-types summary").click();
      const png = page.locator('#type-choices input[value="png"]');
      assert.ok(await png.isChecked());
      await png.uncheck();
      for (const ext of ["txt","docx","pptx"]) assert.ok(await page.locator('#type-choices input[value="'+ext+'"]').isChecked());
      await png.check();
      assert.equal(await page.locator("#ext-field").inputValue(), "");
      await page.locator("#ext-field").fill(vision ? "md" : "txt");
      await png.check();
      assert.equal(await page.locator("#ext-field").inputValue(), vision ? "md,png" : "txt,png");
      await page.locator("#file-types summary").click();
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
        await page.locator(".evidence-item").filter({ hasText: /画面匹配|引用媒体/ }).filter({ hasText: "aurora-other.png" }).first().waitFor();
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
      // A fresh install must allow plugin installation before indexing or selecting a custom folder.
      const defaultWorkspace = path.join(env.LOCALAPPDATA, "com.heterokb.desktop", "knowledge");
      assert.deepEqual(await fs.readdir(defaultWorkspace), []);
      await clickNav("market");
      await page.locator("#market-installed").getByText("尚未安装插件。").waitFor();
      await page.locator("#market-catalog").fill(process.env.KB_GUI_MARKET_CATALOG);
      await page.locator("#market-query").fill("handbook");
      await page.locator("#market-form").getByRole("button", { name: "搜索" }).click();
      await page.locator("#market-results").getByRole("button", { name: "安装 1.0.1" }).click();
      const installed = page.locator("#market-installed");
      await installed.getByText("demo.handbook · 1.0.1").waitFor();
      await waitIdle();
      const toggle = installed.getByRole("switch");
      assert.equal(await toggle.getAttribute("aria-checked"), "true");
      await toggle.click();
      await installed.locator('[role="switch"][aria-checked="false"]').waitFor();
      await waitIdle();
      await page.locator("#market-results").getByRole("button", { name: "更新至 1.0.2" }).click();
      await installed.getByText("demo.handbook · 1.0.2").waitFor();
      assert.equal(await toggle.getAttribute("aria-checked"), "false");
      await waitIdle();
      await installed.getByRole("button", { name: "回滚至 1.0.1" }).click();
      await installed.getByText("demo.handbook · 1.0.1").waitFor();
      await waitIdle();
      assert.equal(await toggle.getAttribute("aria-checked"), "false");
      await toggle.click();
      await installed.locator('[role="switch"][aria-checked="true"]').waitFor();
      assert.deepEqual(errors, []);
      console.log(JSON.stringify({ status: "PASS", market: true, install: true, toggle: true, update: true, rollback: true }));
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
    if (process.argv.includes("--capture-settings") || process.argv.includes("--memory-topics")) {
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
      if (process.argv.includes("--memory-topics")) {
        await page.setViewportSize({width:1280,height:780});
        const fixture=[
          "import runpy,sys,pathlib",
          "session=runpy.run_path('scripts/evaluate-memory-topics.py')['Session'](pathlib.Path(sys.argv[1]))",
          "session.put('atlas-dec','Atlas decision','Adopt immutable segments.','decision')",
          "session.put('atlas-rpt','Atlas verification','Confirmed by three restarts.','verification')",
          "session.close()"
        ].join("\n");
        execFileSync(process.env.KB_TEST_PYTHON || "python",["-B","-c",fixture,profile],{cwd:repo, windowsHide:true, timeout:30000});
        await clickNav("llm");
        const vocabulary = page.locator("#domain-text");
        await vocabulary.fill("Atlas 代表跨端索引项目。");
        assert.equal(await page.locator("#domain-guide option").count(),11);
        await page.locator("#domain-guide").selectOption({label:"项目管理"});
        await page.locator("#guide-add").click();
        await page.locator("#guide-add").click();
        assert.equal((await vocabulary.inputValue()).split("【项目管理】").length,2);
        assert.ok((await vocabulary.inputValue()).startsWith("Atlas"));
        await page.locator("#domain-save").click();
        await waitIdle();
        assert.equal(await page.locator("#memory-curate").isChecked(),true);
        await page.locator("#memory-curate").uncheck();
        assert.equal(await page.locator("#memory-curate-now").isDisabled(),true);
        await page.locator("#memory-curate").check();
        await page.locator("#memory-curate-now").click({timeout:8000});
        await page.locator("#memory-curate-status").filter({hasText:"新增 1 组"}).waitFor({timeout:18000});
        await page.locator("#memory-handbook").click();
        const digest = page.locator("#memory-digest details");
        await digest.locator("summary").click({timeout:6000});
        await digest.locator("button").first().click();
        await digest.getByText("已核对 · v1").waitFor({timeout:6000});
        await page.locator("#memory-curate-now").click();
        await page.locator("#memory-curate-status").filter({hasText:"未调用模型"}).waitFor({timeout:9000});
        assert.equal(replyPackets.length,2);
        await page.locator("#memory-curate").uncheck();
        await page.reload();
        await page.waitForSelector('body[data-ready="true"]');
        await clickNav("llm");
        await page.waitForFunction(()=>document.getElementById("domain-text").value.includes("【项目管理】"));
        assert.equal(await page.locator("#memory-curate").isChecked(),false);
        await clickNav("search");
        await page.locator("#retrieval-mode").selectOption("lexical");
        await search("Atlas");
        const branch=page.locator("#memory-tree details");
        await branch.waitFor({timeout:12000});
        assert.equal(await branch.count(),1);
        assert.match(await branch.locator("summary").textContent(), /模型关联/);
        assert.equal(await branch.locator(".memory-entry").count(),2);
        assert.equal(await branch.evaluate(e=>e.open),false);
        assert.equal(await page.locator("#graph-node-picker option[data-role=memory]").count(),2);
        await page.locator("#graph-legend [data-role=memory]").click();
        assert.match(await page.locator("#graph-node-detail").innerText(),/包含记忆/);
        await page.locator("#graph-open-proof").click();
        assert.equal(await branch.evaluate(e=>e.open),true);
        await branch.locator(".memory-entry").first().getByText("在图谱中显示").click();
        assert.equal(await page.locator("#graph-full").getAttribute("aria-pressed"),"true");
        if (process.env.KB_GRAPH_SHOTS) await page.screenshot({path:path.join(process.env.KB_GRAPH_SHOTS,"memory.png")});
        await page.locator("#graph-open-proof").click();
        assert.ok(await page.evaluate(()=>document.activeElement.classList.contains("memory-entry")));
        await branch.locator("summary").click();
        const topic=page.locator("#graph-node-picker option").filter({hasText:"2 条记忆"});
        await page.locator("#graph-node-picker").selectOption(await topic.getAttribute("value"));
        await page.locator("#graph-open-proof").click();
        assert.equal(await branch.evaluate(e=>e.open),true);
        await branch.locator("button").first().click();
        await branch.getByText("已核对 · v1").waitFor({timeout:8000});
        const solo=fixture.split("\n").slice(0,2).concat(
          "session.put('orion-summary','Orion overview','Orion handles signed catalogs.','summary')",
          "session.close()"
        ).join("\n");
        execFileSync(process.env.KB_TEST_PYTHON || "python",["-B","-c",solo,profile],{cwd:repo, windowsHide:true, timeout:30000});
        await search("Orion");
        await page.locator("#memory-tree .memory-entry").filter({hasText:"Orion overview"}).waitFor({timeout:8000});
        assert.equal(await page.locator("#graph-node-picker option[data-role=memory][data-format=摘要]").count(),1);
        assert.equal(await page.locator("#graph-node-picker option[data-role=topic]").count(),0);
        await page.locator("#graph-legend [data-role=memory]").click();
        await page.locator("#graph-open-proof").click();
        assert.ok(await page.evaluate(()=>document.activeElement.classList.contains("memory-entry")));
        await page.locator("#memory-tree .memory-entry button").first().click();
        await page.locator("#memory-tree").getByText("已核对 · v1").waitFor({timeout:8000});
        await search("no_matching_topic_here");
        assert.equal(await page.locator("#memory-topics").isVisible(),false);
        assert.equal(await page.locator("#graph-node-picker option[data-role=memory]").count(),0);
        assert.deepEqual(errors,[]);
        console.log("PASS topic tree, graph navigation, version readback and query reset");
        return;
      }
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
      await page.locator("#project-confirm-accept").click();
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
    if (process.argv.includes("--interrupt-batch")) {
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      const input = path.join(scratch,"interrupt-input");
      await fs.mkdir(input);
      for(let n=0;n<1024;n+=32) {
        await Promise.all(Array.from({length:32},(_,i)=>fs.writeFile(path.join(input,(n+i)+".txt"),
          "sample for checkpoint " + (n+i) + " content".repeat(128))));
      }
      const status=()=>JSON.parse(execFileSync(path.join(packagedRuntime,"kb.exe"),
        ["large-source","list",workspace],{env,encoding:"utf8",windowsHide:true,timeout:10000}));
      await page.locator("#source-field").fill(input);
      await page.locator("#large-directory").check();
      await page.locator("#ingest").click();
      const stage=page.locator("#large-scan-stage");
      await stage.filter({hasText:/已完成 [1-9]/}).waitFor({timeout:60000});
      const published=status()[0].published;
      await page.click("#large-pause");
      await stage.filter({hasText:"已暂停"}).waitFor({timeout:10000});
      assert.ok(status()[0].paused && status()[0].published>=published && status()[0].remaining>0);
      await page.click("#large-pause");
      await stage.filter({hasNotText:"已暂停"}).waitFor({timeout:10000});
      await page.click("#large-scan-background");
      await clickNav("library");
      await page.locator("#compute-device").selectOption("cpu");
      await page.waitForFunction(()=>!document.getElementById("compute-device").disabled);
      assert.equal(await page.locator("#compute-device").inputValue(),"cpu");
      await clickNav("sources");
      await row(input).locator("[data-batch-summary]").filter({hasText:/正在/}).waitFor({timeout:12000});
      const action = name=>row(input).getByRole("button",{name,exact:true}).click();
      await action("停用");
      await waitIdle();
      assert.equal(status()[0].enabled,false);
      assert.ok(status()[0].published>=published && status()[0].remaining>0);
      await action("启用");
      await waitIdle();
      await row(input).locator("[data-batch-summary]").filter({hasText:/正在/}).waitFor({timeout:12000});
      await action("移除索引");
      await page.locator("#remove-dialog").getByRole("button",{name:"移除索引"}).click();
      await row(input).waitFor({state:"detached",timeout:12000});
      assert.equal(status().length,0);
      assert.equal((await fs.readdir(input)).length,1024);
      assert.ok(!await page.evaluate(()=>JSON.parse(localStorage.getItem("hetero-kb.settings.v03.large-scans")||"[]").length));
      assert.deepEqual(errors,[]);
      console.log("PASS interrupt, pause, resume, disable, re-enable, remove, preserve originals");
      return;
    }
    if (process.argv.includes("--scan-queue")) {
      await clickNav("library");
      await page.locator("#workspace-field").fill(workspace);
      await page.locator("#model-field").fill("");
      await page.locator("#test-model").check();
      await page.locator("#save-settings").click();
      await waitIdle();
      await clickNav("sources");
      await page.locator("#watch-field").uncheck();
      const large = path.join(scratch, "large");
      await fs.mkdir(large);
      for (let i = 0; i < 2048; i += 64) {
        await Promise.all(Array.from({length:64}, (_, n) => fs.writeFile(path.join(large,(i+n)+".txt"), "Synthetic article " + (i+n))));
      }
      await page.evaluate(async () => {
        window.phases = [];
        window.batches = [];
        await window.__TAURI__.event.listen("large-scan-progress", ({payload}) => window.phases.push(payload.stage));
        await window.__TAURI__.event.listen("large-scan-status", ({payload}) => window.batches.push([payload.root,payload.published,payload.remaining,payload.files]));
      });
      async function addBatch(root) {
        await page.locator("#source-field").fill(root);
        await page.locator("#large-directory").check();
        await page.locator("#ingest").click();
        await waitIdle();
        await page.locator("#large-scan-dialog[open]").waitFor({timeout:10000});
      }
      await addBatch(large);
      await page.locator("#large-scan-background").click();
      await addBatch(beta);
      const stage = page.locator("#large-scan-stage");
      await stage.filter({hasText:"扫描完成"}).waitFor({timeout:120000});
      assert.match(await stage.innerText(), /1 个文件已入库/);
      const {phases, batches} = await page.evaluate(() => ({phases:window.phases,batches:window.batches}));
      assert.ok(phases.includes("embed") && phases.includes("graph") && phases.includes("commit"));
      const checkpoints = batches.filter(([root]) => root === large);
      assert.equal(checkpoints.find(([,published]) => published === 1)[3], 32);
      assert.ok(checkpoints.every(([, , remaining]) => remaining > 0), "small folder should finish before large folder");
      await page.locator("#large-scan-background").click();
      await clickNav("search");
      await page.locator("#retrieval-mode").selectOption("lexical");
      await search("BETA_DOCUMENT");
      await page.locator(".evidence-item").filter({hasText:"eight retries"}).first().waitFor();
      assert.deepEqual(errors, []);
      console.log("PASS searchable small folder between large-folder batches", checkpoints.at(-1).slice(1));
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
      await page.locator("#large-scan-stage").filter({ hasText: /已完成 [1-9]\d* \/ \d+ 批/ }).waitFor();
      assert.ok(await page.locator("#large-scan-meter").evaluate(m=>m.value>0 && m.value<m.max));
      await page.locator("#large-pause").click();
      await page.locator("#large-scan-stage").filter({hasText:"已暂停"}).waitFor({timeout:25000});
      await page.locator("#large-scan-background").filter({hasText:"关闭"}).waitFor({timeout:25000});
      await page.locator("#large-pause").click();
      await page.locator("#large-scan-stage").filter({hasNotText:"已暂停"}).waitFor({timeout:25000});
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
      await row(large).getByText(/扫描完成.*已发布 13 批/).waitFor({timeout:180000});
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
      // skip.xyz creates a separately watched format snapshot alongside alpha and the large source.
      assert.equal(kb("sources","--data-dir",workspace).sources.filter(s=>s.enabled).length,3);
      await page.locator("#watch-status").filter({ hasText: "监控 3 个来源" }).waitFor({timeout:15000});
      await fs.writeFile(file(502),"WATCHEDBULK changed by the source directory watcher.");
      await row(large).getByRole("button", {name:"扫描进度"}).click();
      await page.locator("#large-scan-result").getByText(/本轮读取 1 个变化文件/).waitFor({timeout:30000});
      await page.locator("#large-scan-background").click();
      assert.equal(status().report.read_files,1);
      await clickNav("search");
      await page.locator("#search-source").selectOption({ label:large });
      assert.match(await openPreview("WATCHEDBULK",path.basename(file(502)),"source directory watcher"),/版本 2/);
      assert.deepEqual(errors,[]);
      console.log(JSON.stringify({status:"PASS", files:count, checkpoint:stopped.published, resumed_partitions:stopped.remaining,
        searched_while_running:true, background_changed_files:final.report.read_files, watched_changed_files:1, citation_version:2}));
      return;
    }
    if (onlineFirst) {
      assert.equal(modelRequests, 0);
      await page.evaluate(() => {
        const panel = document.querySelector("#scan-dialog .model-transfers");
        window.modelProgressSeen = false;
        new MutationObserver(() => {
          const bar = panel.querySelector("progress");
          if (bar?.getClientRects().length && bar.value > 0 && bar.value < bar.max &&
              panel.textContent.includes("E5") && panel.textContent.includes("%")) window.modelProgressSeen = true;
        }).observe(panel,{childList:true,subtree:true});
      });
      assert.equal(await page.locator("#model-field").inputValue(), "");
      await page.locator("#source-field").fill(alpha);
      await page.locator("#preview-source").click(); await waitIdle();
      assert.equal(modelRequests, 0);
      await page.locator("#ingest").click();
      await finishScan("search", 120000);
      await waitIdle();
      assert.ok(modelRequests > 1);
      assert.equal(await page.evaluate(() => window.modelProgressSeen), true, "E5 byte progress must be visible during first import");
      assert.ok(await page.locator("#model-downloads").isHidden());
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
      await page.locator("#host-revoke").click(); await page.locator("#project-confirm-accept").click(); await result("已暂停"); await waitIdle();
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
      assert.deepEqual(errors,[]);
      console.log("PASS agent defaults, local revoke, watched sources, derived evidence");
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
      await page.locator("#collapse").click();
      assert.equal(await page.locator("#tree .node-select").count(),1);
      await page.locator("#expand").click();
      await graph.nth(1).waitFor();
      await graph.first().evaluate(el => { window.previousOperator = el; });
      await graph.first().click();
      assert.ok(await graph.first().evaluate(el => window.previousOperator===el));
      assert.equal(await page.locator("#tree .node-select[aria-pressed=true]").count(),1);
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
      ["数据源管理", "添加目录", "添加 Git 仓库", "添加聊天记录", "添加数据库"]);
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
    assert.equal(await page.locator("#project-panel,#rail-projects,#rail-add").count(),0);
    assert.equal(await page.locator("#search-source").inputValue(),"");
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
    await page.locator("#project-confirm-accept").click();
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

    if (imInbox?.exitCode === null) imInbox.kill();
    await close();
    if (modelServer) await new Promise(resolve => modelServer.close(resolve));
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });

// Offline smoke test for the unified search page. No shared server, real
// model, desktop profile or external network is used.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");

async function testUpdateDuringBatch(page) {
  const order = await page.evaluate(async () => {
    const core = window.__TAURI__.core, invoke = core.invoke;
    const log = [], root = "C:\\batch", id = "mock-scan";
    let active, fail = true;
    const el = id => document.getElementById(id);
    core.invoke = async (name, args = {}) => {
      if (name === "software_update") {
        if (args.action === "check") return {version:"9.9.9",newer:true,bytes:1};
        log.push(args.action);
        if (args.action === "install" && fail) {
          fail = false;
          throw Error("simulated installer failure");
        }
        return;
      }
      if (name === "perform") {
        if (args.request.action === "large_register") return {source_id:id};
        if (args.request.action === "sources") return {sources:[{source_id:id,root,enabled:true,sharded:true}]};
        if (args.request.action === "large_sources") return [{id,root,enabled:true,phase:"building",
          remaining:2,total_parts:3,published:1,files:32,objects:32}];
      }
      if (name === "scan_large_source") {
        log.push("scan");
        return new Promise(resolve => { active = {ticket:args.ticket,resolve}; });
      }
      if (name === "cancel_large_scan") {
        if (!active || active.ticket !== args.ticket) throw Error("wrong ticket");
        log.push("cancel");
        active.resolve({interrupted:true});
        active = null;
        return true;
      }
      return invoke(name,args);
    };
    el("source-field").value = root;
    el("large-directory").checked = true;
    el("ingest").click();
    for (let i=0; !active && i<100; ++i) await new Promise(r=>setTimeout(r,10));
    if (!active) throw Error("scan never started");
    el("large-scan-background").click();
    await el("update-check").onclick();
    await el("update-install").onclick();
    await el("update-install").onclick();
    const saved = JSON.parse(localStorage.getItem("hetero-kb.settings.v03.large-scans"));
    if (saved.some(job=>job.id===id)) log.push("persisted");
    return log;
  });
  assert.deepEqual(order,["scan","download","cancel","install","scan","download","cancel","install","persisted"]);
}

async function testBusyUpdate(page, english) {
  await page.addInitScript(en => {
    localStorage.setItem("hetero-kb.ui.language", en ? "en" : "zh-CN");
  }, english);
  await page.goto("http://localhost/index.html");
  await page.waitForSelector('body[data-ready="true"]');
  await page.evaluate(async () => {
    const core = window.__TAURI__.core, invoke = core.invoke;
    window.updates = [];
    core.invoke = async (name, args = {}) => {
      if (name === "software_update") {
        if (args.action === "check") return {version:"9.9.9",newer:true,bytes:1,source:"github"};
        updates.push(args.action);
        return;
      }
      if (name === "perform" && args.request.action === "preview") {
        return new Promise((_,reject) => { window.endScan = () => reject(Error("mock scan stopped")); });
      }
      if (name === "knowledge_links" && args.request.action === "search") {
        window.pendingSearch = args.request.progress_id;
        await new Promise(resolve => { window.endSearch = resolve; });
      }
      if (name === "cancel_enrichment") updates.push(name);
      return invoke(name,args);
    };
    await document.getElementById("update-check").onclick();
  });
  await page.click('[data-page="sources"]');
  await page.fill("#source-field", "C:\\fixture\\reports");
  await page.uncheck("#large-directory");
  await page.click("#ingest");
  await page.locator("#notice").filter({hasText:"不能相同"}).waitFor();
  assert.match(await page.innerText("#notice"),/must not overlap/);
  assert.equal(await page.evaluate(()=>!!window.endScan),false);
  await page.fill("#source-field", "C:\\documents\\reports");
  await page.click("#ingest");
  await page.click("#scan-close");
  await page.click('[data-page="search"]');
  await page.fill("#question", "evidence");
  await page.click("#search-form button[type=submit]");
  await page.waitForFunction(()=>!!window.pendingSearch);
  assert.equal(await page.isVisible("#evidence"),false);
  await page.evaluate(()=>{
    const send=(library,stage,id=window.pendingSearch)=>window.searchEvent({payload:{library,stage,id}});
    send("local","searching");send("team","searching");send("team","done");send("local","done","stale");
  });
  assert.match(await page.innerText("#search-phase"),english?/1 of 2/:/1 \/ 2/);
  assert.match(await page.innerText("#search-libraries"),english?/Local · Local\s+Searching/:/本机 · Local\s+检索中/);
  const button = page.locator("#update-quick"), tasks = page.locator("#update-summary");
  assert.equal(await button.innerText(), english ? "Update to 9.9.9" : "更新至 9.9.9");
  assert.equal(await page.isVisible("#update-notice"), false);
  await button.click();
  assert.equal(await page.isVisible("#search-page"), true);
  await tasks.waitFor();
  assert.equal(await button.isDisabled(), true);
  assert.match(await tasks.innerText(), /C:\\documents\\reports/);
  assert.match(await tasks.innerText(), english ? /Searching libraries/ : /正在分别检索/);
  await page.evaluate(() => window.endScan());
  await page.waitForFunction(() => !document.getElementById("update-tasks").textContent.includes("reports"));
  assert.equal(await button.isDisabled(), true);
  await page.evaluate(() => window.endSearch());
  await tasks.waitFor({state:"hidden"});
  assert.equal(await page.isVisible("#search-progress"),false);
  await page.click("#search-timings summary");
  assert.match(await page.innerText("#search-timings"),english?/Total time excludes answer generation/:/总时间不含综合回答/);
  assert.equal(await button.innerText(), english ? "Install and restart" : "安装并重启");
  assert.deepEqual(await page.evaluate(() => window.updates), ["download"]);
  await button.click();
  await page.waitForFunction(() => window.updates.includes("install"));
  assert.deepEqual(await page.evaluate(() => window.updates), ["download","cancel_enrichment","install"]);
}

async function setup(page) {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.origin !== "http://localhost" || !/^\/[\w.-]+\.(html|css|js)$/.test(url.pathname))
      return route.abort();
    return route.fulfill({path:path.join(__dirname, "../ui", path.basename(url.pathname))});
  });
  await page.addInitScript(() => {
    const libraries = [
      {id:"local",name:"Local",path:"C:\\fixture",enabled:true,local:true},
      {id:"team",name:"Team",username:"person",server_id:"server",enabled:true,write:true}
    ];
    const hit = lib => ({library:lib.id,name:lib.name,file_name:"note.txt",
      object_id:"same",file_version:1,excerpt:lib.name+" evidence",
      ...(lib.id==="origin"?{visual:{type:"video_subtitle",start_ms:1000,end_ms:3000}}:{})});
    window.calls = [];
    window.addFederation=()=>{
      libraries[1].center=true;
      libraries.push({id:"person",name:"Personal",server_id:"server",username:"person",personal:true,center:true,write:true,enabled:true},
        {id:"origin",name:"Remote",server_id:"server",username:"person",center:true,federated:"origin",parent_id:"team",enabled:true,status:"synced",same_workspace_as:"local"});
    };
    localStorage.setItem("hetero-kb.settings.v03", JSON.stringify({workspace:"C:\\fixture",watch:false,testModel:true,model:""}));
    window.__TAURI__ = {window:{getCurrentWindow:()=>({onCloseRequested:async()=>{}})},
      event:{listen:async(name,fn)=>{if(name==="library-search-progress")window.searchEvent=fn}},core:{invoke:async (name,params={})=>{
      const r = params.request || {};
      window.calls.push([name,r]);
      if(name==="explorer_target")return null;
      if(localStorage.holdStartup && name==="defaults")await new Promise(done=>window.resumeDefaults=done);
      if(localStorage.holdStartup && r.action==="llm_config")await new Promise(done=>window.resumeConfig=done);
      if(localStorage.holdStartup && name==="agent_connection")await new Promise(done=>window.resumeHost=done);
      if(name==="software_update" && params.action==="channel")return {current:"1.0.0",store:false};
      if(name==="defaults")return {workspace:"C:\\fixture",version:"test",model:"C:\\model",fraud:""};
      if(name==="perform"){
        if(r.action==="workspace_init" && r.workspace==="C:\\documents")throw Error("refusing to use a nonempty directory without a knowledge workspace marker");
        if(r.action==="status")return {active_generation:1,files:1,objects:1};
        if(r.action==="sources")return {sources:[]};
        if(r.action==="related")return {matches:[{object_id:"only-local",excerpt:"Local evidence",source:{path:"note.txt",version:1},depth:0,relation:"MATCH"}],related:[],generation:1};
        if(r.action==="llm_config")return {protocol:"openai",has_key:true,model:"test",api_url:"http://localhost"};
        if(r.action==="grounded_answer")return {claims:[{
          statement:"Combined.",status:"supported",evidence:r.hits.map(([object_id,file_version])=>{
            const [library]=JSON.parse(object_id.slice("linked:".length));
            return {object_id,file_version,quote:hit(libraries.find(l=>l.id===library)).excerpt};
          })
        }]};
      }
      if(name==="knowledge_links"){
        if(r.action==="discover")return {federation:1,workspaces:[{name:"Team",workspace_id:"shared",write:false}]};
        if(r.action==="center-management" && r.request.action==="pause-replica")window.paused=r.request.paused;
        if(r.action==="center-management")return {admin_user:"person",connected:true,used:1048576,cached:0,free:1073741824,cold:3,history:1,
          replica_dir:"/data1/hkb",
          failed:true,draining:true,archived:3,archive_failed:1,
          archive_error:{file:"123456789abc",stage:"上传归档块",method:"PUT",status:403,
            reason:"请检查 OSS 凭据和桶权限",offset:0,bytes:3145756},
          replicas:[{workspace_id:"origin",name:"Remote",sync:"on",status:"syncing",center_paused:!!window.paused,
            progress:{stage:"传输文件",done:3,total:5,received:2097152,blocked:2,
              error:"来源原件不存在，请核对文件并重新索引 · demo.txt",retry_at:Date.now()/1000+60}},
                    {workspace_id:"live",name:"Live",sync:"off",status:"live"}],
          policy:r.request.policy||{enabled:true,capacity_mib:20480,cache_mib:1024,high:80,low:60},
          devices:[{device_id:"adminDevice",username:"person",workspace_id:"Team",admin:true,current:true},
            {device_id:"otherDevice",username:"person",workspace_id:"Team",admin:true,current:false}]};
        if(r.action==="devices")return {workspaces:[],devices:[]};
        if(r.action==="libraries")return {libraries:structuredClone(libraries)};
        if(r.action==="versions")return {versions:{team:{state:"compatible",version:"1.8.4",api:1}}};
        if(r.action==="toggle")libraries.find(l=>l.id===r.library).enabled=r.enabled;
        if(r.action==="search")return {citations:libraries.filter(l=>l.enabled).map(hit),warnings:{},unavailable:[]};
        if(r.action==="evidence")return hit(libraries.find(lib=>lib.id===r.library));
      }
      return {};
    }}};
  });
  page.setDefaultTimeout(5000);
  return errors;
}

async function test(page) {
  const errors = await setup(page);
  const calls = action => page.evaluate(a=>window.calls.filter(([,r])=>r.action===a).map(([,r])=>r), action);
  try {
    await page.goto("http://localhost/index.html");
    await page.waitForSelector('body[data-ready="true"]');
    await page.locator('.nav-item[data-page="library"]').click();
    await page.fill("#workspace-field","C:\\documents");
    await page.click("#save-settings");
    await page.locator("#workspace-error").filter({hasText:"请选择空目录"}).waitFor();
    assert.match(await page.innerText("#workspace-error"),/nonempty directory/);
    assert.equal(await page.evaluate(()=>JSON.parse(localStorage.getItem("hetero-kb.settings.v03")).workspace),"C:\\fixture");
    await page.fill("#workspace-field","C:\\fixture");
    await page.locator('.nav-item[data-page="search"]').click();
    await page.locator("#link-summary").filter({hasText:"Team"}).waitFor();
    assert.equal(await page.locator("#link-scope").count(),0);
    await page.fill("#question","evidence");
    await page.click("#search-form button[type=submit]");
    await page.locator("#evidence article").nth(1).waitFor({state:"attached"});
    assert.deepEqual((await calls("search")).at(-1).libraries,["local","team"]);
    assert.equal(await page.locator("#graph-node-picker option:not([data-role=answer])").count(),2);
    assert.ok(await page.locator("#answer-auto").isChecked());
    await page.locator("#answer-output").filter({hasText:"Combined."}).waitFor();
    assert.equal((await calls("grounded_answer")).length,1);
    const answer = (await calls("grounded_answer")).at(-1);
    assert.deepEqual(answer.hits,[['linked:["local","same"]',1],['linked:["team","same"]',1]]);
    assert.equal(answer.learn,false);
    assert.equal(answer.use_procedures,false);
    assert.equal(await page.locator("#graph-node-picker option[data-role=answer]").count(),1);
    await page.locator(".cite-chip").nth(1).click();
    await page.locator("#evidence-text").filter({hasText:"Team evidence"}).waitFor();
    assert.equal((await calls("evidence")).at(-1).library,"team");
    await page.locator("#evidence-dialog button[autofocus]").click();
    await page.click("#link-manage");
    await page.locator('#link-list input[value=local]').uncheck();
    await page.waitForFunction(()=>document.querySelector("#synthesis").hidden);
    await page.locator("#answer-panel > summary").click();
    await page.locator("#answer-auto").uncheck();
    await page.locator("#answer-panel > summary").click();
    await page.click("#search-form button[type=submit]");
    await page.locator("#evidence article").first().waitFor();
    assert.deepEqual((await calls("search")).at(-1).libraries,["team"]);
    assert.equal(await page.locator("#evidence article").count(),1);
    assert.equal(await page.locator("#graph-node-picker option").count(),1);
    assert.equal((await calls("grounded_answer")).length,1);
    await page.click("#answer-go");
    await page.locator("#answer-output").filter({hasText:"Combined."}).waitFor();
    assert.equal((await calls("grounded_answer")).length,2);
    await page.locator('#link-list input[value=team]').uncheck();
    await page.waitForFunction(()=>!document.querySelector("#evidence article"));
    const count=(await calls("search")).length;
    await page.click("#search-form button[type=submit]");
    assert.equal((await calls("search")).length,count);
    assert.equal((await calls("related")).length,0);
    await page.locator('#link-list input[value=local]').check();
    await page.waitForFunction(()=>!document.querySelector("#scope-control").hidden);
    assert.ok(await page.locator("#answer-auto").isChecked());
    await page.click("#search-form button[type=submit]");
    await page.locator("#evidence article").filter({hasText:"Local evidence"}).waitFor({state:"attached"});
    assert.equal((await calls("related")).length,1);
    assert.equal((await calls("search")).length,count);
    await page.evaluate(()=>window.addFederation());
    await page.locator('.nav-item[data-page="remote"]').click();
    await page.locator("#link-connections").filter({hasText:"Remote"}).waitFor();
    for(const id of ["link-connections","link-list"]) {
      const peer=page.locator("#"+id+' [data-replica="true"]');
      await peer.filter({hasText:"中心版本 · HKB 1.8.4 · 协议 1 兼容"}).waitFor({state:"attached"});
      assert.match(await page.textContent("#"+id),/本机库的联邦副本/);
    }
    await page.locator("#link-form").evaluate(form=>form.dispatchEvent(new Event("submit",{cancelable:true})));
    await page.waitForFunction(()=>document.getElementById("link-provide").checked);
    await page.fill("#link-user","bad/name");
    await page.click("#link-join");
    assert.equal((await calls("enroll")).length,0);
    assert.equal(await page.isVisible("#link-user-error"),true);
    await page.fill("#link-user","Wu Jie");
    await page.click("#link-join");
    assert.equal((await calls("enroll")).at(-1).username,"Wu Jie");
    await page.locator('.nav-item[data-page="search"]').click();
    await page.locator('#link-list input[value=team]').check();
    await page.locator("#link-summary").filter({hasText:"Team"}).waitFor();
    await page.locator("#answer-panel > summary").click();
    await page.locator("#answer-auto").uncheck();
    await page.locator("#answer-panel > summary").click();
    await page.click("#search-form button[type=submit]");
    const add=page.getByRole("button",{name:"添加关联记忆"});
    await page.getByText(/1000–3000 ms/).first().waitFor();
    await add.click();
    assert.equal(await page.locator("#link-info select").first().inputValue(),"person");
    assert.equal(await page.locator("#link-info select").first().locator('option[value="origin"]').count(),0);
    await page.locator("#link-info select").first().selectOption("team");
    await page.locator("#link-info select").last().selectOption("correct");
    await page.fill("#link-info input","Update");
    await page.fill("#link-info textarea","sample correction");
    await page.click("#link-ok");
    assert.equal((await calls("contribute")).length,0);
    await page.click("#link-ok");
    await page.waitForFunction(()=>window.calls.some(([,r])=>r.action==="contribute"));
    const saved=(await calls("contribute")).at(-1);
    assert.deepEqual([saved.library,saved.target,saved.relation,saved.shared],["team","origin","correct",true]);
    await page.locator('.nav-item[data-page="library"]').click();
    await page.click("#center-panel > summary");
    await page.locator("#center-fields").waitFor();
    assert.match(await page.textContent("#center-sources"),/Remote/);
    assert.match(await page.textContent("#center-sources"),/中心共享库 · Team/);
    assert.match(await page.textContent("#center-sources"),/成员共享的知识库（2）/);
    assert.match(await page.textContent("#center-directory"),/\/data1\/hkb/);
    assert.match(await page.textContent("#center-status"),
      /已归档 3 个文件，失败 1 个.*123456789abc.*上传归档块.*PUT HTTP 403.*桶权限.*偏移 0 字节.*3145756 字节.*自动重试/);
    assert.match(await page.textContent("#center-sources"),/已校验 3 \/ 5 个文件.*2 MiB.*2 个文件待重试/);
    assert.match(await page.textContent("#center-sources"),/上次失败.*demo.txt.*计划重试/);
    assert.equal(await page.locator("#center-sources progress").evaluate(p=>p.position),0.6);
    assert.equal(await page.locator("#center-sources button").count(),1);
    for(const paused of [true,false]) {
      await page.locator("#center-sources button").filter({hasText:paused?"暂停接收":"恢复接收"}).click();
      await page.click("#link-ok");
      await page.locator("#center-sources button").filter({hasText:paused?"恢复接收":"暂停接收"}).waitFor();
      assert.deepEqual((await calls("center-management")).at(-1).request,
        {action:"pause-replica",workspace_id:"origin",paused});
    }
    assert.match(await page.textContent("#center-devices"),/中心管理员 · person/);
    assert.equal(await page.locator("#center-devices button").count(),1);
    assert.equal(await page.inputValue("#center-capacity"),"20");
    await page.fill("#center-low","90");
    await page.click("#center-save");
    assert.match(await page.textContent("#center-status"),/低水位/);
    await page.fill("#center-low","55");
    await page.click("#center-save");
    assert.equal((await calls("center-management")).at(-1).request.policy.low,55);
    assert.equal((await calls("cloud_admin")).length,0);
    await testUpdateDuringBatch(page);
    assert.deepEqual(errors,[]);
    console.log("Unified search, graph, answer, citation verification and scope reset passed.");
  } catch (error) {
    console.error(errors,await page.locator("#notice").textContent(),await page.evaluate(()=>window.calls.map(([n,r])=>r.action||n)));
    throw error;
  }
}

(async()=>{
  const browser=await chromium.launch({headless:true,channel:process.platform==="win32"?"msedge":undefined});
  try {
    await test(await browser.newPage());
    const startup=await browser.newPage();
    const startupErrors=await setup(startup);
    await startup.goto("http://localhost/index.html");
    await startup.waitForSelector('body[data-ready="true"]');
    assert.equal(await startup.locator(".nav-item.active").getAttribute("data-page"),"search",await startup.textContent("#notice"));
    await startup.locator("#link-summary").filter({hasText:"Team"}).waitFor();
    for(const enabled of [false,true]) {
      await startup.locator("#answer-panel > summary").click();
      await startup.locator("#answer-auto").setChecked(enabled);
      await startup.evaluate(()=>localStorage.holdStartup="1");
      await startup.reload();
      await startup.waitForFunction(()=>!!window.resumeDefaults);
      assert.equal(await startup.locator("#answer-auto").isChecked(),enabled);
      await startup.evaluate(()=>window.resumeDefaults());
      await startup.waitForFunction(()=>!!window.resumeConfig);
      assert.equal(await startup.locator("#answer-auto").isChecked(),enabled);
      assert.ok(await startup.locator("#answer-auto").isDisabled());
      await startup.evaluate(()=>window.resumeConfig());
      await startup.waitForSelector('body[data-ready="true"]');
      await startup.waitForFunction(()=>!!window.resumeHost);
      await startup.evaluate(()=>window.resumeHost());
      await startup.locator("#link-summary").filter({hasText:"Team"}).waitFor();
      assert.equal(await startup.locator("#answer-auto").isChecked(),enabled);
      assert.equal(await startup.evaluate(()=>window.calls.filter(([,r])=>r.action==="libraries").length),1);
    }
    assert.deepEqual(startupErrors,[]);
    await startup.close();
    for (const english of [false,true]) {
      const page = await browser.newPage({viewport:{width:900,height:760}});
      const errors = await setup(page);
      await testBusyUpdate(page,english);
      assert.deepEqual(errors,[]);
      await page.close();
    }
    console.log("Busy update download and manual restart passed in Chinese and English.");
  }
  finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});

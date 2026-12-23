const {execFileSync,spawn}=require("node:child_process");
const path=require("node:path");
const fs=require("node:fs/promises");
const assert=require("node:assert/strict");

module.exports=async function verifyLinks(page,scratch,runtime,env){
  const cli=path.join(runtime,"kb.exe"), profile=path.join(env.LOCALAPPDATA,"com.heterokb.desktop");
  const state=path.join(scratch,"isolated-state","mcp-server","access");
  const run=(...args)=>execFileSync(cli,args,{encoding:"utf8",env,windowsHide:true,timeout:50000});
  const admin=(action,...args)=>JSON.parse(run("remote",action,"--state",state,...args));
  for(const id of ["personal","engineering","support"]){
    const src=path.join(scratch,id+"-src"),db=path.join(scratch,id+"-db");
    await fs.mkdir(src);
    await fs.writeFile(path.join(src,"note.md"),"SAPPHIRE421 details "+id+".");
    run("ingest","--root",src,"--data-dir",db,"--embedding","test");
    if(id==="personal"){
      await fs.mkdir(profile,{recursive:true});
      await fs.writeFile(path.join(profile,"agent-connection.json"),JSON.stringify({
        version:1,data_dir:db,kb_path:cli,workspace_id:"desktop",scope_id:"desktop",principal_id:"local-user",
        whole_workspace:true,allow_memory:true,allow_write:true,allow_excerpts:true
      }));
    } else admin("share","--workspace-id",id,"--name",id,"--data-dir",db,"--write","yes");
  }
  const info=admin("join-code");
  const home=path.join(scratch,"isolated-state");
  const server=spawn(path.join(runtime,"link","kb-link.exe"),["serve","--home",home,"--managed","--port","38765"],{env,windowsHide:true});
  page.setDefaultTimeout(32000);
  async function snapshot(name){
    const folder=path.resolve(__dirname,"../../../.local/links-after");
    await fs.mkdir(folder,{recursive:true});
    await page.screenshot({path:path.join(folder,name+".png"),mask:[page.locator("#link-code"),page.locator("#link-proof")]});
  }
  const click=id=>page.locator("#link-"+id).click();
  try{
    let status;
    for(let n=0;n<75;n++){
      await page.waitForTimeout(250);
      try{status=JSON.parse(await fs.readFile(path.join(home,"sharing-status.json")));}catch{}
      if(status?.online)break;
    }
    assert.ok(status?.online,"real gateway");
    await page.locator('.nav-item[data-page="remote"]').click();
    await click("offer");
    await page.locator("#link-choices input").first().check();
    await click("publish");
    await click("ok");
    await page.locator("#link-info:visible").filter({hasText:"服务器 ID"}).waitFor();
    assert.match(await page.locator("#link-info").innerText(),/服务器 ID \d{4} \d{4} \d{4}\r?\n加入码 (?:[A-Z2-9]{4} ){3}[A-Z2-9]{4}/);
    const [,server_id,code]=(await page.locator("#link-info").innerText()).match(/服务器 ID (.+)\r?\n加入码 (.+)/);
    await click("cancel");
    const helper=path.join(runtime,"link","kb-link.exe");
    const visitor=(action,args={})=>JSON.parse(execFileSync(helper,["desktop","--home",path.join(scratch,"visitor")],
      {input:JSON.stringify({action,server_id,code,...args}),env,windowsHide:true,timeout:45000}));
    const shared=visitor("discover").workspaces[0];
    visitor("enroll",{ids:[shared.workspace_id],username:"BookReader"});
    await click("receive");await click("offer");
    const group=page.locator("#link-devices details").filter({hasText:"bookreader"});
    await group.locator("summary").waitFor();
    assert.equal(await group.locator("button:visible").count(),0);
    await group.locator("summary").click();
    assert.equal(await group.locator("button").count(),2);
    await snapshot("sharing");
    await click("receive");
    for(const [field,text] of Object.entries({host:status.server_id,code:info.join_code})){
      await page.locator("#link-"+field).fill(text);
    }
    await click("discover");
    await page.locator("#link-user").fill("ScreenTester");
    assert.equal(await page.locator("#link-user-label").innerText(),"创建用户名");
    await page.click("#link-existing summary");
    await page.locator("#link-user-label").getByText("用户名",{exact:true}).or(page.locator("#link-user-label:text-is('用户名')")).first().waitFor();
    await page.click("#link-existing summary");
    assert.equal(await page.locator("#link-space input:checked").count(),2);
    await click("join");
    await click("cancel");
    await page.waitForFunction(()=>document.querySelectorAll("#link-list input:checked").length===4);
    await page.waitForFunction(() => {
      const peers = [...document.querySelectorAll("#link-connections [data-peer]")];
      return peers.length === 3 && peers.every(e => /^HKB [0-9.]+ · 协议 1 兼容$/.test(e.textContent));
    }, null, {timeout:30000}).catch(async error => {
      console.log(await page.locator("#link-connections [data-peer]").allTextContents());
      throw error;
    });
    await click("offer");
    assert.equal(await page.locator("#link-choices input").count(),0,"no remote resharing");
    await page.locator("#link-devices button").filter({hasText:"停止共享"}).first().click();
    await click("ok");
    await page.locator("#link-choices input").first().waitFor();
    await page.locator('.nav-item[data-page="plugins"]').click();
    assert.equal(await page.locator("#plugins-page #link-list").count(),0);
    await snapshot("plugins");
    await page.locator('.nav-item[data-page="search"]').click();
    await click("manage");
    await snapshot("connected");
    const enabled=page.locator("#link-list input");
    assert.equal(await enabled.count(),4);
    await enabled.nth(2).uncheck();
    await page.waitForFunction(()=>document.querySelectorAll("#link-list input:checked").length===3 && !document.querySelectorAll("#link-list input")[2].disabled);
    await enabled.nth(2).check();
    await page.waitForFunction(()=>document.querySelectorAll("#link-list input:checked").length===4 && !document.querySelectorAll("#link-list input")[2].disabled);
    await page.locator('.nav-item[data-page="remote"]').click();
    await click("search");
    await page.fill("#question","SAPPHIRE421");
    await page.click("#search-form button[type=submit]");
    for (const term of ["engineering","personal","support"]) await page.locator("#evidence p").filter({hasText:term}).first().waitFor();
    assert.equal(await page.locator("#link-scope").count(),0);
    assert.ok(await page.locator("#answer-go").isVisible());
    assert.ok(await page.locator("#graph-node-picker option").count()>=3);
    await snapshot("federated");
    await page.locator("#evidence button").filter({hasText:"核对原文"}).first().click();
    await page.locator("#evidence-text").filter({hasText:"SAPPHIRE421"}).waitFor();
    await page.locator("#evidence-dialog button[autofocus]").click();
    await page.locator("#evidence button").filter({hasText:"提取共享记忆"}).first().click();
    const quote=await page.locator("#link-info:visible").innerText();
    assert.match(quote,/engineering|support/);
    assert.ok(!quote.includes("personal"));
    await click("ok");
    await page.locator("#link-summary").filter({hasText:"已保存共享记忆"}).waitFor();
    await page.locator('.nav-item[data-page="library"]').click();
    await click("new");
    await page.fill("#link-label","UI_LAB");
    await page.fill("#link-parent",path.join(scratch,"chosen"));
    await snapshot("create");
    await click("confirm-new");
    await page.locator("#link-libraries .link-row").filter({hasText:"UI_LAB"}).filter({hasText:"当前"}).waitFor();
    assert.match(await page.locator("#library-current").textContent(),/UI_LAB/);
    await fs.access(path.join(scratch,"chosen","UI_LAB","catalog.db"));
    await page.locator("#link-libraries .link-row").filter({hasText:"UI_LAB"}).getByText("重命名").click();
    await page.fill("#link-info input","UI_STUDIO");
    await click("ok");
    await page.locator("#library-current").filter({hasText:"UI_STUDIO"}).waitFor();
    await page.click("#scope-home");
    assert.equal(await page.locator("#scope-list .current").count(),1);
    assert.match(await page.locator("#scope-list .current").textContent(),/UI_STUDIO/);
    await page.keyboard.press("Escape");
    await snapshot("named");
    console.log("PASS named library, switch, rename, agent selection");
    console.log("PASS WebView2 share, multi-join, three-source search, original evidence, public-only preview and publish");
  }catch(e){
    console.error("links",await page.locator("#link-library-status").textContent(),await page.locator("#link-status").textContent(),await page.locator("#link-summary").textContent());
    throw e;
  }finally{server.stdin.end();}
};

// Use only with a disposable DSH web profile containing the packaged plugin.
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const fs=require("node:fs");
async function test(){
  const login=fs.readFileSync(process.env.KB_DSH_TEST_LOG,"utf8").match(/http:\/\/127\.0\.0\.1:\d+\/\?token=[\w-]+/)[0];
  const fixture=JSON.parse(fs.readFileSync(0,"utf8"));
  const b=await chromium.launch({channel:"msedge"});
  try{
    const p=await b.newPage({viewport:{width:1300,height:900}});
    p.setDefaultTimeout(28000);
    await p.goto(login);
    await p.waitForTimeout(1800);
    const label=text=>p.getByText(text,{exact:true}).first();
    for(const name of ["继续","添加 API Key","稍后配置"]){
      if(await label(name).isVisible()){await label(name).click();await p.waitForTimeout(400)}
    }
    await p.getByRole("button",{name:"账号菜单"}).click();
    await label("设置").click();
    // Reproduce the desktop Host forwarding contract with DSH's own authenticated session.
    // The renderer sends its desktop header. Electron strips Origin and Sec-Fetch-Site.
    await p.route("**/api/heterokb/settings", async route=>{
      const req=route.request();
      const headers={...await req.allHeaders(), origin:undefined, "sec-fetch-site":undefined,"x-heterokb":"desktop-settings"};
      const response=await p.request.post(req.url(),{headers,data:req.postData()});
      await route.fulfill({response});
    });
    await label("知识库").click();
    await label("保存设置").waitFor();
    const panel=p.locator(".hkb-panel");
    assert.equal(await panel.locator("input:checked").count(),2);
    await label("＋ 加入服务器").click();
    await panel.getByLabel(/服务器 ID/).fill(fixture.server_id);
    await panel.getByLabel("加入码").fill(fixture.code);
    await label("自建网关").click();
    await panel.getByLabel("网关地址").fill(fixture.gateway);
    await label("查看共享知识库").click();
    await panel.getByLabel("创建用户名").fill("DemoUser");
    await panel.getByLabel("使用已有身份").check();
    await panel.getByLabel("身份密钥").waitFor();
    await panel.getByLabel("使用已有身份").uncheck();
    await label("加入所选知识库").click();
    await label("已保存").click();
    await panel.getByText(/仅自己可见/).waitFor();
    await panel.getByLabel("检索相关记忆").uncheck();
    await panel.getByText(/未保存的更改/).waitFor();
    await label("刷新").click();
    await panel.getByText(/已保留未保存/).waitFor();
    assert.equal(await panel.getByLabel("检索相关记忆").isChecked(),false);
    await panel.getByLabel("检索相关记忆").check();
    await label("保存设置").click();
    await panel.getByText(/已保存。工具/).waitFor();
    await label("刷新").click();
    await p.waitForTimeout(850);
    assert.equal(await panel.locator("input:checked").count(),5);
    assert.equal(await panel.locator("code").count(),0);
    await label("English").click();
    await label("Save settings").waitFor();
    await label("简体中文").click();
    await p.screenshot({path:".local/links-after/dsh-joined.png"});
    const endpoint=new URL("/api/heterokb/settings",p.url()).href;
    const send=(marker,origin)=>p.request.post(endpoint,{headers:{"x-heterokb":marker,...(origin?{origin}:{})},data:{action:"load"}});
    assert.equal((await send("settings",new URL(endpoint).origin)).status(),200);
    for(const marker of ["desktop-settings","settings"])
      assert.equal((await send(marker,"https://example.org")).status(),403);
    assert.equal((await send("settings")).status(),403);
    console.log("PASS packaged DSH web and simulated desktop proxy settings, defaults, enrollment, personal and two shared, save + refresh");
  }finally{await b.close()}
}
test().catch(e=>{console.error(e.message.replace(/token=[^ ]+/g,"token=..."));process.exitCode=1});

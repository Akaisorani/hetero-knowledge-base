// Use first-library.cjs --connectors with a freshly packaged kb-link.
const http = require("node:http");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const path = require("node:path");

module.exports = async ({page,workspace,clickNav,waitIdle,secret})=>{
  const mock=http.createServer((req,res)=>{
    if (req.url==="/guide/") {
      res.writeHead(200,{"Content-Type":"text/html; charset=utf-8"});
      return res.end("<title>Handbook</title><main>CardinalPoint has three stages.</main>");
    }
    const page={id:"1",revision:"42",title:"Online",url:"/page/1",excerpt:"CardinalPoint summary"};
    res.writeHead(200,{"Content-Type":"application/json"});
    res.end(JSON.stringify(req.url.startsWith("/api/search")?{results:[page]}:{...page,text:"Verified original"}));
  });
  await new Promise(resolve=>mock.listen(0,"127.0.0.1",resolve));
  const origin="http://127.0.0.1:"+mock.address().port;
  try {
    await page.evaluate(workspace=>localStorage.setItem("hetero-kb.settings.v03",JSON.stringify({workspace,testModel:true})),workspace);
    await page.reload();
    await page.waitForSelector('body[data-ready="true"]');
    await waitIdle();
    await clickNav("sources");
    await page.click("#connectors > summary");
    const preview=async name=>{
      await page.fill("#connector-name",name);
      await page.click("#connector-preview");
      await page.waitForSelector("#connector-add:enabled",{timeout:15000});
      await page.click("#connector-add");
      await page.waitForFunction(name=>document.querySelector("#connector-list").textContent.includes(name),name);
    };
    await page.check("#connector-local");
    await page.fill("#connector-description","Sync "+origin+"/guide/");
    await page.click("#connector-plan");
    await page.waitForFunction(origin=>document.querySelector("#connector-config").value.includes(origin),origin);
    await preview("handbook");
    await page.waitForFunction(()=>document.querySelector("#connector-list").textContent.includes("代际"));
    await page.selectOption("#connector-template","wiki.rest");
    await page.fill("#connector-config",JSON.stringify({template:"wiki.rest",endpoint:origin+"/api"}));
    await preview("remote");
    await clickNav("search");
    await page.click("#wiki-search > summary");
    await page.check("#wiki-choices input");
    await page.fill("#question","CardinalPoint");
    await page.click("#wiki-run");
    await page.waitForSelector("#wiki-results article button");
    const results=await page.innerText("#wiki-results");
    assert.match(results,/three stages/);
    assert.match(results,/CardinalPoint summary/);
    await page.click("#wiki-results article button");
    await page.waitForFunction(()=>document.querySelector("#wiki-results").textContent.includes("Verified original"));
    await clickNav("sources");
    await page.click("#connector-handoff > summary");
    await page.click("#connector-export");
    await page.waitForFunction(()=>document.querySelector("#connector-report").textContent.includes("TASK.md"));
    const invoke=request=>page.evaluate(({workspace,request})=>window.__TAURI__.core.invoke("connector",
      {workspace,model:null,testModel:true,request}),{workspace,request});
    for(const provider of ["wechat","qq"]){
      await page.fill("#connector-description",provider+" 实时聊天采集");
      await page.click("#connector-plan");
      await page.waitForFunction(provider=>document.querySelector("#connector-report").textContent.includes(provider),provider);
      assert.equal(await page.inputValue("#connector-capability"),"push");
      const result=await invoke({op:"install-im",package:path.resolve("integrations/connectors/packages",provider+".zip")});
      assert.equal(result.provider,provider);
      const config=result.config;
      config.senders[0].source.account_id="test-bot";
      config.senders[0].conversations[0].id="test-room";
      if(provider==="wechat"){
        assert.equal((await invoke({op:"preview",config})).mode,"listener");
        continue;
      }
      config.port=0;
      await page.fill("#connector-config",JSON.stringify(config));
      await preview("qqfixture");
      const status=async()=>(await invoke({op:"list"})).instances.find(r=>r.name==="qqfixture");
      let row=await status();
      for(let n=0;n<30 && !row.url && !row.listen_error;n++){
        await new Promise(r=>setTimeout(r,250)); row=await status();
      }
      assert.ok(row.url,row.listen_error||"QQ listener not ready");
      const timestamp=String(Math.floor(Date.now()/1000));
      const body=JSON.stringify({op:0,t:"GROUP_AT_MESSAGE_CREATE",d:{group_openid:"test-room",id:"qa-42",
        author:{member_openid:"qa-author"},timestamp:new Date().toISOString(),content:"MarigoldDesk"}});
      const key=crypto.createPrivateKey({format:"der",type:"pkcs8",key:Buffer.concat([
        Buffer.from("302e020100300506032b657004220420","hex"),Buffer.from(secret)])});
      const signature=crypto.sign(null,Buffer.from(timestamp+body),key).toString("hex");
      const response=await fetch(row.url,{method:"POST",body,headers:{"content-type":"application/json",
        "X-Signature-Ed25519":signature,"X-Signature-Timestamp":timestamp}});
      assert.equal(response.status,200);
      for(let n=0;n<120 && row.published!==1 && !row.error;n++){
        await new Promise(r=>setTimeout(r,500)); row=await status();
      }
      assert.equal(row.published,1,row.error);
      assert.ok(row.generation);
      console.log("PASS packaged QQ webhook, automatic indexing and WeChat adapter preview");
    }
    console.log("PASS WebView2 connector plan, preview, scheduled publish, federated search, read and task export");
  } catch (err) {
    console.error(await page.locator("#connector-report,#connector-list,#wiki-results").allTextContents());
    throw err;
  } finally {
    mock.close();
  }
};

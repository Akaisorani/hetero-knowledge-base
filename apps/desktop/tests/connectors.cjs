// Use first-library.cjs --connectors with a freshly packaged kb-link.
const http = require("node:http");
const assert = require("node:assert/strict");

module.exports = async ({page,workspace,clickNav,waitIdle})=>{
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
    console.log("PASS WebView2 connector plan, preview, scheduled publish, federated search, read and task export");
  } catch (err) {
    console.error(await page.locator("#connector-report,#connector-list,#wiki-results").allTextContents());
    throw err;
  } finally {
    mock.close();
  }
};

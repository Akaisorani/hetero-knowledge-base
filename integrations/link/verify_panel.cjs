// A minimal MCP Apps host harness, with the production stdio process behind tools/call.
const {chromium}=require("playwright");
const {execFileSync}=require("node:child_process");
const {mkdtempSync,rmSync}=require("node:fs");
const {tmpdir}=require("node:os");
const {join}=require("node:path");
const assert=require("node:assert/strict");
async function verify(){
  const home=mkdtempSync(join(tmpdir(),"hkb-panel-"));
  const browser=await chromium.launch({channel:"msedge"});
  try{
    for(const agent of ["codex","claude"]){
      function rpc(method,params={}){
        const input=JSON.stringify({jsonrpc:"2.0",id:1,method,params})+"\n";
        const r=JSON.parse(execFileSync(process.argv[2],["mcp","--home",home,"--agent",agent],{input,windowsHide:true}));
        assert(!r.error,JSON.stringify(r.error));
        return r.result;
      }
      const item=rpc("tools/list").tools.find(t=>t.name==="knowledge_settings");
      const html=rpc("resources/read",{uri:item._meta.ui.resourceUri}).contents[0].text;
      const p=await browser.newPage({viewport:{width:480,height:700}});
      await p.exposeFunction("requestTool",args=>rpc("tools/call",args));
      await p.route("http://fixture.test/",route=>route.fulfill({contentType:"text/html",body:"<!doctype html>"}));
      await p.goto("http://fixture.test/");
      await p.setContent('<iframe style="width:100%;height:660px;border:0" sandbox="allow-scripts"></iframe>');
      await p.evaluate(text=>{
        const frame=document.querySelector("iframe");
        addEventListener("message",async({data,source})=>{
          if(source!==frame.contentWindow||!data.id)return;
          const result=data.method==="ui/initialize"?{protocolVersion:"2026-01-26",hostCapabilities:{},hostContext:{}}:await window.requestTool(data.params);
          source.postMessage({jsonrpc:"2.0",id:data.id,result},"*");
        });
        frame.srcdoc=text;
      },html);
      const frame=p.frameLocator("iframe");
      assert.equal(await frame.locator('input[type="number"]').count(),0);
      assert.equal(await frame.locator('input:checked').count(),2);
      await frame.locator("select").selectOption("lexical");
      await frame.getByText(/未保存的更改/).waitFor();
      await frame.locator("#save").click();
      await frame.getByText("已保存",{exact:true}).waitFor();
      const settings=rpc("tools/call",{name:"read_settings",arguments:{}}).structuredContent;
      assert.equal(settings.values.limit,undefined);assert.equal(settings.values.mode,"lexical");
      await p.screenshot({path:".local/links-after/"+agent+"-panel-test.png"});
      console.log("PASS",agent,"MCP Apps harness init, render, update, stdio readback");
      await p.close();
    }
  }finally{await browser.close();rmSync(home,{force:true,recursive:true})}
}
verify().catch(err=>{console.error(err);process.exitCode=1});

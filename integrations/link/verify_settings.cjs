const {chromium}=require("playwright");
const {spawn}=require("node:child_process");
const {once}=require("node:events");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const [exe,home,runtime]=process.argv.slice(2);
const invite=JSON.parse(fs.readFileSync(0,"utf8"));
async function main(){
  const browser=await chromium.launch({channel:"msedge",headless:true});
  try{
    for(const agent of ["codex","claude","dsh","codeagent"]){
      const child=spawn(exe,["configure","--no-browser","--agent",agent,"--home",home,"--runtime",runtime],{windowsHide:true});
      try{
        const page=await browser.newPage({viewport:{width:960,height:920}});
        page.setDefaultTimeout(14000);
        const url=String((await once(child.stdout,"data"))[0]).trim();
        const {origin,hash}=new URL(url);
        for(const [source,token] of [[origin,"wrong"],["http://example.invalid",hash.slice(1)]]){
          const reply=await fetch(origin+"/config",{method:"POST",headers:{Origin:source,"X-Settings":token},body:'{"action":"load"}'});
          assert.equal(reply.status,403);
        }
        await page.goto(url);
        await page.locator("#save:enabled").waitFor();
        await page.click("#lang");
        assert.equal(await page.innerText("#save"),"Save settings");
        await page.click("#lang");
        assert.equal(page.url(),origin+"/");
        assert.equal(await page.locator("#libraries input:checked").count(),1);
        if(agent==="codeagent"){
          assert.match(await page.innerText("#title"),/CodeAgent/);
          assert.equal(await page.isVisible("#capture"),false);
          assert.equal(await page.isVisible("#cac"),true);
          assert.equal(await page.isChecked("#auto"),false);
          await page.check("#auto");
          await page.fill("#project",home);
          await page.selectOption("#destination","local");
          await page.click("#save");
          await page.locator("#msg").filter({hasText:"已保存"}).waitFor();
          await page.uncheck("#notes");
          assert.equal(await page.isChecked("#auto"),false);
          await page.click("#save");
          await page.locator("#msg").filter({hasText:"已保存"}).waitFor();
        }
        if(agent==="codex"){
          await page.click("#expand");
          await page.fill("#sid",invite.server_id);
          await page.fill("#code",invite.code);
          await page.click("#advanced summary");
          await page.fill("#gateway",invite.gateway);
          await page.click("#discover");
          await page.waitForSelector("#spaces input");
          assert.equal(await page.locator("#spaces input").count(),2);
          await page.locator("#spaces input").last().uncheck();
          await page.fill("#user","Fixture");
          await page.click("#enroll");
          await page.waitForSelector("#key[open]");
          assert.equal((await page.inputValue("#secret")).length,64);
          await page.click("#close");
          await page.waitForSelector("#libraries label:nth-child(3)");
          await page.locator("#libraries input").first().uncheck();
          await page.locator("#libraries label").filter({hasText:"仅自己可见"}).locator("input").uncheck();
          await page.uncheck("#recall");await page.uncheck("#notes");
          await page.click("#save");
          await page.locator("#msg").filter({hasText:"已保存"}).waitFor();
          await page.screenshot({path:".local/links-after/settings.png"});
        }
        const closed=once(child,"close");
        await page.close();
        await Promise.race([closed,new Promise(resolve=>setTimeout(resolve,2500))]);
        console.log("PASS browser",agent);
      }finally{child.kill()}
    }
  }finally{await browser.close()}
}
main().catch(e=>{console.error(e.message);process.exitCode=1});

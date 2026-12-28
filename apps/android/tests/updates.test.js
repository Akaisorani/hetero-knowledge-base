const assert=require("node:assert/strict");
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const events={},sent=[],nodes={"#updatePanel":{},"#toast":{}};
const overlay={
  set innerHTML(html){
    this.html=html;
    for(const id of ["updateDetails","updateSource","updateCurrent"]) nodes["#"+id]={};
  },
  get innerHTML(){return this.html+nodes["#updateDetails"].innerHTML;}
};
const page=vm.createContext({
  document:{
    querySelector:s=>s==="#overlay"?overlay:nodes[s],
    addEventListener:(type,fn)=>{events[type]=fn;}
  },
  speechPanel:{},dictation:null,Mobile:{updateApp:op=>sent.push(op)}
});
vm.runInContext(fs.readFileSync(path.join(__dirname,"../assets/app.js"),"utf8"),page);
(async()=>{
  page.updateState({source:"auto",phase:"checking"});
  const select=nodes["#updateSource"];
  assert.match(overlay.innerHTML,/<select id="updateSource">/);
  assert.equal(select.value,"auto");
  for(const key of ["sas207","github","auto"]){
    assert.match(overlay.innerHTML,new RegExp('<option value="'+key+'">'));
    assert.equal(select.disabled,false);
    select.value=key;
    select.onchange({target:select});
    page.updateState({source:key,phase:"checking"});
    assert.equal(nodes["#updateSource"],select);
    assert.equal(select.value,key);
  }
  assert.deepEqual(sent,["sas207","github","auto"]);
  page.updateState({source:"auto",via:"github",version:"0.8.0",phase:"current"});
  assert.match(overlay.innerHTML,/无法连接 sas207/);
  assert.match(overlay.innerHTML,/GitHub 提供 0\.8\.0/);
  assert.doesNotMatch(overlay.innerHTML,/已是最新版本/);
  page.updateState({source:"sas207",via:"sas207",version:"0.8.2",phase:"current",cached:true});
  assert.match(overlay.innerHTML,/上次检查 · sas207 提供 0\.8\.2/);
  assert.doesNotMatch(overlay.innerHTML,/已改用 GitHub/);
  assert.equal(select.value,"sas207");
  page.updateState({source:"sas207",phase:"downloading",percent:12});
  assert.equal(select.disabled,true);
  page.updateState({source:"sas207",phase:"failed"});
  assert.equal(select.disabled,false);
  page.updateState({source:"sas207",phase:"lowSpace",meta:{name:"1.0",bytes:12000000}});
  assert.match(overlay.innerHTML,/存储空间不足/);
  assert.match(overlay.innerHTML,/update:download/);
  assert.equal(select.disabled,false);
  console.log("PASS source selection during checks, fallback attribution and cache label");
})().catch(error=>{console.error(error);process.exitCode=1;});

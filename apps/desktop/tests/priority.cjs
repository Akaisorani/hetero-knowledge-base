// Called by first-library.cjs after the isolated format fixture has been indexed.
const assert=require("node:assert/strict");
const fs=require("node:fs/promises");
const path=require("node:path");
const {performance}=require("node:perf_hooks");
const sleep=ms=>new Promise(r=>setTimeout(r,ms));

module.exports=async function priority({page,clickNav,waitIdle,scratch,workspace,source,entry,pid}) {
  const invoke=(command,params)=>page.evaluate(([c,p])=>window.__TAURI__.core.invoke(c,p),[command,params]);
  const get=()=>invoke("resource_policy",{mode:null});
  const perform=request=>invoke("perform",{request});
  const mode=async value=>{
    await clickNav("library");
    await page.locator("#resource-mode").selectOption(value);
    await page.waitForFunction(()=>!document.querySelector("#resource-mode").disabled);
    assert.equal((await get()).mode,value);
  };
  assert.equal((await get()).mode,"balanced");
  const root=path.join(scratch,"background");
  await fs.mkdir(root);
  const bytes=Buffer.alloc(65536,255);
  for(let i=0;i<192;i++) await fs.writeFile(path.join(root,i+".bdata"),bytes);
  const catalog=async()=>invoke("object_storage",{request:{action:"metadata_catalog",root,scope:"synthetic",discover:true,refresh:true}});
  const answer=async ({query,needle,real})=>{
    const dir=real?process.env.KB_BENCH_WORKSPACE:workspace;
    const start=performance.now();
    const reply=await perform({action:"search",query,workspace:dir,top_k:5,hops:0,retrieval_mode:real?"hybrid":"lexical"});
    const ms=Math.round(performance.now()-start);
    for (const [i,hit] of reply.evidence.entries()){
      const evidence=await perform({action:"evidence",workspace:dir,object_id:hit.object_id,file_version:hit.source.version});
      assert.equal(evidence.status,"current");
      if(evidence.text.toLowerCase().includes(needle.toLowerCase()))return {rank:i+1,ms};
    }
    return {rank:null,ms};
  };
  const real=process.env.KB_BENCH_CASES?JSON.parse(await fs.readFile(process.env.KB_BENCH_CASES,"utf8")).map(x=>({...x,real:true})):[];
  const fake=["MAGNOLIA","JUNIPER","MAGNOLIA","JUNIPER","MAGNOLIA"].map(query=>({query,needle:query}));
  const result={};
  const median=values=>values.slice().sort((a,b)=>a-b)[Math.floor(values.length/2)];
  const group=async cases=>{
    const rows=[];
    for(const item of cases)rows.push(await answer(item));
    return {ranks:rows.map(x=>x.rank),search_ms:rows.map(x=>x.ms),median_ms:median(rows.map(x=>x.ms))};
  };
  // Warm-up, then repeat identical queries in every mode. No user content in the report.
  await answer(fake[0]);
  if(real.length) result.firstModelSearch=await answer(real[0]);
  assert.ok((await get()).model_worker);
  await sleep(1200);
  for(let tries=0;tries<50 && (await get()).workers;tries++)await sleep(100);
  assert.equal((await get()).workers,0);
  for(const name of ["idle","balanced","eco","performance"]){
    let stop=false,loops=0,yielded=0,peak=0;
    if(name!=="idle")await mode(name);
    const before=await get();
    const concurrent=async()=>{
      while(!stop){
        const data=await catalog();
        assert.equal(data.cards,192);
        peak=Math.max(peak,data.resources.peak_job_bytes||0);
        loops++;
        yielded+=Number(data.resources.yielded);
      }
    };
    const solo=name==="idle"?null:(await catalog()).resources;
    const work=name==="idle"?null:concurrent();
    if(work)await sleep(350);
    let synthetic,research;
    try {
      synthetic=await group(fake);
      if(real.length)research=await group(real);
    } finally {
      stop=true;
      await work;
    }
    const after=await get();
    const record={synthetic,research,standalone_ms:solo?.elapsed_ms,background_loops:loops,job_yields:after.yields-before.yields,io_yields:yielded,peak_commit:peak};
    console.log(name,JSON.stringify(record));
    if(work) {
      assert.ok(record.job_yields>0);
      assert.ok(record.io_yields>0);
      assert.deepEqual(synthetic.ranks,result.idle.synthetic.ranks);
      assert.deepEqual(research?.ranks,result.idle.research?.ranks);
    }
    assert.equal(synthetic.ranks.filter(Boolean).length,5);
    result[name]=record;
  }
  const usage = require("node:child_process").execFileSync("powershell.exe",["-NoProfile","-Command",
    "(Get-CimInstance Win32_Process -Filter 'ParentProcessId="+Number(pid)+"' | Where-Object { $_.Name -eq 'kb.exe' -and $_.CommandLine -like '*__desktop-read*' } | Select-Object -First 1).WorkingSetSize"],
    {encoding:"utf8",windowsHide:true});
  result.reader_working_set=Number(usage.trim())||null;
  await mode("balanced");
  await page.locator("#release-reader").click({timeout:4000});
  assert.equal((await get()).model_worker,false);
  await clickNav("sources");
  for(let i=0;i<120;i++)await fs.writeFile(path.join(source,i+".bdata"),bytes);
  await entry.getByRole("button",{name:"扫描",exact:true}).click();
  await page.locator("#scan-close").click();
  await clickNav("search");
  await page.locator("#question").fill("JUNIPER");
  const submit=page.locator("#search-form [type=submit]");
  assert.equal(await submit.isEnabled(),true);
  assert.ok((await get()).workers>0);
  await submit.click();
  const hit=page.locator(".evidence-item").filter({hasText:"JUNIPER"}).first();
  await hit.waitFor({timeout:12000});
  assert.ok((await get()).workers>0);
  await hit.getByRole("button",{name:"核对原文"}).click();
  await page.locator("#evidence-dialog[open]").waitFor({timeout:12000});
  assert.match(await page.locator("#evidence-text").innerText(),/JUNIPER/);
  await page.locator("#evidence-dialog").getByRole("button",{name:"关闭"}).click();
  await waitIdle();
  const prompt={action:"search",workspace,query:"MAGNOLIA",top_k:5,hops:0,retrieval_mode:"lexical"};
  const known=(await perform(prompt)).evidence[0];
  const rows=(await perform({action:"sources",workspace})).sources;
  const catalogSource=rows.find(s=>s.root.toLowerCase().endsWith("cards"));
  assert.ok(catalogSource && known);
  const source_id=catalogSource.source_id;
  await perform({action:"source_set",workspace,source_id,enabled:false});
  const disabled=await perform(prompt);
  assert.ok(!disabled.evidence.some(x=>x.object_id===known.object_id));
  await assert.rejects(()=>perform({...prompt,source_id}));
  await perform({action:"source_set",workspace,source_id,enabled:true});
  assert.ok((await perform(prompt)).evidence.some(x=>x.object_id===known.object_id));
  const file=known.source.path;
  assert.ok(path.toNamespacedPath(file).toLowerCase().startsWith(path.toNamespacedPath(scratch).toLowerCase()+path.sep));
  await fs.appendFile(file,"\nSTALE_CHECK");
  const stale=await perform(prompt);
  assert.ok(!stale.evidence.some(x=>x.object_id===known.object_id));
  assert.ok(stale.stale_sources.length);
  assert.ok((await get()).model_worker);
  await mode("eco");
  for(let tries=0;tries<32 && (await get()).model_worker;tries++)await sleep(500);
  assert.equal((await get()).model_worker,false);
  result.checks={permission_refresh:true,stale_blocked:true,eco_idle_exit:true};
  if(process.env.KB_RESOURCE_REPORT) await fs.writeFile(process.env.KB_RESOURCE_REPORT,JSON.stringify(result,null,2)+"\n");
  console.log("PASS: foreground search and citation while indexing");
};

// Exercise the regular native writer on the SAME workspace as the foreground reader.
module.exports.publishTrial=async function({page,scratch,workspace}) {
  const api=(cmd,args)=>page.evaluate(([cmd,args])=>window.__TAURI__.core.invoke(cmd,args),[cmd,args]);
  const request=body=>api("perform",{request:{workspace,...body}});
  const policy=()=>api("resource_policy",{mode:null});
  const lookup=query=>request({action:"search",query,top_k:5,hops:0,retrieval_mode:"lexical"});
  const root=path.join(scratch,"native-ingest");
  await fs.mkdir(root);
  for(let i=0;i<300;i++)await fs.writeFile(path.join(root,i+".txt"),"NATIVEPUBLISH"+i+" "+i+" acceptance run\n");
  const old=await lookup("JUNIPER");
  assert.ok(old.evidence.length>0);
  const start=performance.now();
  const write=request({action:"ingest",root,test_model:false,extensions:"txt"});
  let done=false;
  write.then(()=>done=true,()=>done=true);
  for(let i=0;i<40 && !(await policy()).workers;i++)await sleep(10);
  const concurrent=[];
  while(!done && concurrent.length<15) {
    const t=performance.now();
    const hit=await lookup("JUNIPER");
    assert.equal(hit.evidence[0].object_id,old.evidence[0].object_id);
    if(!done && hit.generation===old.generation) concurrent.push(Math.round(performance.now()-t));
    await sleep(65);
  }
  const published=await write;
  const latest=await lookup("NATIVEPUBLISH299");
  assert.ok(latest.evidence[0].excerpt.includes("NATIVEPUBLISH299"));
  assert.ok(concurrent.length>0);
  assert.ok(latest.generation>old.generation && latest.generation===published.generation);
  const report={elapsed_ms:Math.round(performance.now()-start),added:published.scan.added,
    concurrent_ms:concurrent,old:old.generation,new:latest.generation};
  console.log("PASS: native index publication",JSON.stringify(report));
  if(process.env.KB_RESOURCE_REPORT)await fs.writeFile(process.env.KB_RESOURCE_REPORT,JSON.stringify(report,null,2)+"\n");
};

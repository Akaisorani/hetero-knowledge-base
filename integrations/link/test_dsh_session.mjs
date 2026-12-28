// Exercise DSH's real tool adapter against a local stdio fixture.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { rm } from "node:fs/promises";
import { mkdtempSync, writeFileSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { apply } from "../dsh/index.js";

const root=mkdtempSync(join(tmpdir(),"dsh-session-"));
const cwd=process.cwd();
const dispose=[];
try {
  process.chdir(root);
  for(const k of Object.keys(process.env)) if(k.startsWith("HETEROKB_")) delete process.env[k];
  process.env.LOCALAPPDATA=root;
  process.env.HETEROKB_LINK=process.execPath;
  writeFileSync("mcp",`
    const fs=require("node:fs");
    const input=require("node:readline").createInterface({input:process.stdin});
    let initialized=false;
    input.on("line",line=>{
      const {method,id,params}=JSON.parse(line);
      if(method==="initialize"){
        if(initialized) process.exit(1);
        initialized=true;
        return console.log(JSON.stringify({id,result:{}}));
      }
      if(!initialized) process.exit(1);
      if(method==="notifications/initialized")return;
      if(method==="tools/list")return console.log(JSON.stringify({id,result:{tools:[{name:"test"}]}}));
      const value=params.arguments.value;
      fs.appendFileSync("events",value+" ");
      if(value==="lost")process.exit(1);
      if(value==="bad")return console.log(JSON.stringify({id,error:{message:"fixture"}}));
      const text=JSON.stringify({pid:process.pid,value});
      console.log(JSON.stringify({id,result:{content:[{type:"text",text}]}}));
    });
  `);
  let execute;
  apply({tools:{register(tool){execute=tool.execute;}},effect(start){dispose.push(start());}});
  const call=async value=>JSON.parse(await execute({value}));
  const rows=await Promise.all([call(1),call(2),call(3)]);
  assert.deepEqual(rows.map(row=>row.value),[1,2,3]);
  assert.equal(new Set(rows.map(row=>row.pid)).size,1);
  await assert.rejects(call("bad"),/fixture/);
  assert.equal((await call(4)).pid,rows[0].pid);
  await assert.rejects(call("lost"));
  assert.notEqual((await call(5)).pid,rows[0].pid);
  assert.equal(readFileSync("events","utf8"),"1 2 3 bad 4 lost 5 ");
  dispose.pop()();
  await assert.rejects(call(6),/停止/);
  // A single-command CLI may exit without explicitly disposing its plugin.
  const entry = new URL("../dsh/index.js",import.meta.url).href;
  const cli=spawnSync(process.execPath,["--input-type=module","-e",`
    import {apply} from ${JSON.stringify(entry)};
    let execute;
    apply({tools:{register(tool){execute=tool.execute;}},effect(start){start();}});
    await execute({value:"short"});
  `],{timeout:5000,windowsHide:true,encoding:"utf8"});
  assert.equal(cli.status,0,cli.error?.message || cli.stderr);
  assert.equal(readFileSync("events","utf8"),"1 2 3 bad 4 lost 5 short ");
  console.log("PASS DSH session reuse, isolated replies, no write replay, reconnect, disposal and CLI exit");
} finally {
  for(const release of dispose)release();
  process.chdir(cwd);
  await rm(root,{recursive:true,force:true,maxRetries:15,retryDelay:100});
}

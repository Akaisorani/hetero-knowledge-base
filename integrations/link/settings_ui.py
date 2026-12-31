PAGE=r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hetero KB · 插件设置</title>
<style>
*{box-sizing:border-box}body{background:#f5f7fc;color:#182b47;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif;margin:auto;padding:32px 16px;max-width:780px}
header,.line,.bar,label{display:flex;align-items:center;gap:12px}header,.bar{justify-content:space-between;flex-wrap:wrap}
b{color:#4054ce}h1{margin:6px 0;font-size:25px}h2,summary{font-size:18px;font-weight:650;margin:0}p,small{color:#536880;margin:4px 0 12px}
section,dialog,footer{background:white;border:1px solid #dde4f1;border-radius:16px;margin:16px 0;padding:22px}
dialog{margin:auto;max-width:min(94%,500px)}dialog::backdrop{background:#10294d66}
button,input,select{border:1px solid #ccd7ed;background:white;border-radius:8px;font:inherit;color:inherit;padding:8px 12px;min-width:0}
button,summary{cursor:pointer;color:#354dd3}button:hover{background:#eff3ff}button:disabled{opacity:.55;cursor:wait}
input:not([type=checkbox]),select{width:100%;margin:5px 0 12px}
input[type=checkbox]{accent-color:#4057dd;width:17px;height:17px;flex-shrink:0}
.primary{background:#4057dd;color:white;border-color:#4057dd}.primary:hover{background:#3042c2}
label{padding:10px 0;border-bottom:1px solid #edf0f6}label:last-child{border:none}
small{display:block;margin:0;font-weight:400;overflow-wrap:anywhere}
.line>*{flex:1}.line{align-items:flex-start;flex-wrap:wrap}.line>div{min-width:min(220px,100%)}
footer{position:sticky;bottom:10px;box-shadow:0 6px 24px #19397610;padding:14px 20px}footer span{flex:1}
details[open]>summary{margin-bottom:12px}#existing summary,#advanced summary{font-size:14px;font-weight:500}
</style>
<header><b>Hetero KB</b><small>仅在本机开放 · 闲置 15 分钟后关闭</small><button id="lang">English</button></header>
<h1 id="title">插件设置</h1>
<section><div class="bar"><h2>检索范围</h2><div><button id="refresh">刷新</button> <button id="expand">＋ 加入服务器</button></div></div>
<p>仅向勾选的知识库发送检索词。已在桌面端连接的服务器无需重复加入。</p><div id="libraries"></div></section>
<section id="join" hidden><h2>加入服务器</h2><p>可将完整邀请粘贴到服务器 ID 栏。</p>
<div class="line"><div>服务器 ID<input id="sid" aria-label="服务器 ID" placeholder="0000 0000 0000" autocomplete="off"></div>
<div>加入码<input id="code" aria-label="加入码" type="password" autocomplete="off"></div></div>
<details id="advanced"><summary>使用自建网关</summary><input id="gateway" aria-label="网关" placeholder="hkb.akaisora.tech:38763"></details>
<button id="discover">查看共享知识库</button>
<div id="account" hidden><div id="spaces"></div>
<span id="userlabel">创建用户名</span><input id="user" aria-labelledby="userlabel" autocomplete="off">
<details id="existing"><summary>已在其他设备加入过？使用已有身份</summary>身份密钥<input id="proof" type="password" autocomplete="off"></details>
<p>同时连接你的个人知识库。新用户会获得一份身份密钥。</p><button id="enroll" class="primary">加入所选知识库</button></div>
</section>
<section><h2>检索与记忆</h2>
<label><input type="checkbox" id="recall">检索相关记忆</label>
<label><input type="checkbox" id="notes">允许 Agent 保存个人记忆</label>
<p>只写入选中的当前本机库或自己的远端个人库。不会自动发布到共享库。</p><p id="capture" hidden>本机项目的自动沉淀与手动保存分开管理。可在桌面端「Agent 接入 → 宿主自动沉淀」设置项目目录或关闭。</p>
<div class="line"><div>默认检索方式<select id="mode"><option value="hybrid">混合检索</option><option value="lexical">关键词</option></select></div>
<small>根据问题和命中内容自动调整结果数量</small></div></section>
<section id="cac" hidden><h2>项目自动沉淀</h2>
<label><input type="checkbox" id="auto">在指定项目中自动保存个人记忆</label>
<p>仅处理此目录及其子目录。保存明确的长期偏好、通过的测试摘要及已验证的变更文件名和指纹。选择远端个人库会把这些内容发送到该服务器。</p>
<div id="autoFields" hidden>
<label for="project">项目目录绝对路径</label><input id="project" autocomplete="off">
<label for="destination">写入目标（需在检索范围中勾选）</label>
<select id="destination"><option value="">请选择个人库</option></select></div>
<small id="captureStatus"></small></section>
<footer class="bar"><span id="msg" role="status"></span><button id="save" class="primary" disabled>保存设置</button></footer>
<dialog id="key"><h2>请保存身份密钥</h2><p>仅显示一次。换设备时使用，请勿粘贴到聊天中。</p><input id="secret" readonly><button id="copy">复制密钥</button> <button id="close">已保存</button></dialog>
<script>
const token=location.hash.slice(1), $=id=>document.getElementById(id);
let en=false;
const english={
 "项目自动沉淀":"Automatic project memory",
 "在指定项目中自动保存个人记忆":"Automatically save private memories for this project",
 "仅处理此目录及其子目录。保存明确的长期偏好、通过的测试摘要及已验证的变更文件名和指纹。选择远端个人库会把这些内容发送到该服务器。":"Includes subdirectories. Saves stated preferences, passing test summaries, and verified file names and hashes. A remote personal library sends these items to its server.",
 "项目目录绝对路径":"Absolute project directory",
 "写入目标（需在检索范围中勾选）":"Destination (also select it in search scope)",
 "请选择个人库":"Select a personal library",
 "请检查知识库连接程序": "Check your connection helper",
 "此服务器暂无共享知识库": "This server shares no libraries.",
 "请选择知识库并填写身份信息": "Select libraries and enter your identity.",
 "已加入，请核对检索范围。": "Joined. Review your search scope.",
 "已保存。工具列表有变化时，请重新打开会话。": "Saved. Reopen the chat if tools changed.",
 "刷新": "Refresh",
 "有未保存的更改": "Unsaved changes",
 "保存后将暂停知识库检索": "Saving will pause knowledge retrieval",
 "请保存身份密钥 · 仅显示一次": "Save this identity key · Shown once",
 "复制密钥": "Copy key",
 "已保存": "Saved",
 "检索范围": "Search scope",
 "收起": "Collapse",
 "＋ 加入服务器": "＋ Join server",
 "服务器 ID（可粘贴整段邀请）": "Server ID or full invitation",
 "加入码": "Join code",
 "自建网关": "Custom gateway",
 "网关地址": "Gateway address",
 "共享读写": "Shared read/write",
 "共享只读": "Shared read-only",
 "用户名": "Username",
 "刷新": "Refresh",
 "已刷新检索范围": "Search scope refreshed",
 "创建用户名": "Create username",
 "使用已有身份": "Use existing identity",
 "身份密钥": "Identity key",
 "加入所选知识库": "Join selected libraries",
 "查看共享知识库": "View shared libraries",
 "尚未连接知识库。可直接加入服务器，或在本机建立索引。": "Join a server or index local files to begin.",
 "本机已暂停访问": "Local access paused",
 "本机 · ": "Local · ",
 "仅自己可见": "Private",
 "检索与记忆": "Search & memory",
 "检索相关记忆": "Recall related memories",
 "允许保存个人记忆": "Allow saving personal memories",
 "只写入已选择的当前本机库或自己的个人库。项目自动沉淀由桌面版另行授权。": "Writes only to your selected current local or personal library. Automatic project memory requires separate authorization.",
 "默认检索方式": "Default search",
 "混合检索": "Hybrid",
 "关键词": "Keyword",
 "根据问题和命中内容自动调整结果数量": "Result count adapts to the question and evidence",
 "正在处理…": "Working…",
 "保存设置": "Save settings",
 "知识库": "Knowledge base",
 "Hetero KB · 插件设置": "Hetero KB · Plugin settings",
 "插件设置": "Plugin settings",
 " 插件设置": " settings",
 "仅在本机开放 · 闲置 15 分钟后关闭": "Local only · Closes after 15 minutes idle",
 "仅向勾选的知识库发送检索词。已在桌面端连接的服务器无需重复加入。": "Queries go only to selected libraries. Desktop connections are available automatically.",
 "加入服务器": "Join server",
 "可将完整邀请粘贴到服务器 ID 栏。": "Paste a full invitation into Server ID.",
 "服务器 ID": "Server ID",
 "使用自建网关": "Custom gateway",
 "网关": "Gateway",
 "已在其他设备加入过？使用已有身份": "Already joined? Use existing identity",
 "同时连接你的个人知识库。新用户会获得一份身份密钥。": "Your personal library is included. New users receive an identity key.",
 "允许 Agent 保存个人记忆": "Allow personal memory writes",
 "只写入选中的当前本机库或自己的远端个人库。不会自动发布到共享库。": "Writes only to your selected current local or personal library. No automatic sharing.",
 "本机项目的自动沉淀与手动保存分开管理。可在桌面端「Agent 接入 → 宿主自动沉淀」设置项目目录或关闭。": "Manage automatic project memory separately under Connect agents in the desktop app.",
 "请保存身份密钥": "Save this identity key",
 "仅显示一次。换设备时使用，请勿粘贴到聊天中。": "Shown once. Use on other devices. Keep it out of chats.",
 "暂时没有可选知识库，请先加入服务器或在本机创建知识库。": "Join a server or create a local library first.",
 "已保存。若工具列表有变化，请重新打开会话。": "Saved. Reopen your chat if tools changed.",
 "服务器还没有共享知识库": "No shared libraries.",
 "选择要加入的知识库": "Select libraries to join.",
 "已加入。请核对检索范围并保存。": "Joined. Check scope and save.",
 "已复制": "Copied"
};
const t=key=>en?english[key]||key:key;
const labels=[];
const walker=document.createTreeWalker(document.documentElement,NodeFilter.SHOW_TEXT);
while(walker.nextNode()){
 const node=walker.currentNode, label=node.data.trim();
 if(Object.hasOwn(english,label))labels.push([node,label])
}
const attrs=Array.from(document.querySelectorAll("[aria-label]"),el=>[el,el.getAttribute("aria-label")]);
$("lang").onclick=()=>{
 en=!en;document.documentElement.lang=en?"en":"zh-CN";$("lang").textContent=en?"简体中文":"English";
 for(const [node,label] of labels)node.data=t(label);
 for(const [el,label] of attrs)el.setAttribute("aria-label",t(label));
 $("userlabel").textContent=$("existing").open?t("用户名"):t("创建用户名");
 if(host)$("title").textContent=host+t(" 插件设置");
 for(const el of document.querySelectorAll("small[data-info]"))el.textContent=describe(JSON.parse(el.dataset.info));
};
let host;
history.replaceState(null,"","/");
window.addEventListener("pagehide",()=>fetch("/config",{method:"POST",keepalive:true,
 headers:{"X-Settings":token,"Content-Type":"application/json"},body:JSON.stringify({action:"close"})}).catch(()=>{}));
const msg=text=>$("msg").textContent=text;
async function call(action,data={}){
 const res=await fetch("/config",{method:"POST",headers:{"X-Settings":token,"Content-Type":"application/json"},body:JSON.stringify({action,...data})});
 const result=await res.json();if(!res.ok)throw Error(result.error);return result
}
function run(id,fn){$(id).onclick=async()=>{msg(t("正在处理…"));$(id).disabled=true;
 try{await fn()}catch(e){msg(e.message)}finally{$(id).disabled=false}}}
const describe=item=>{
 if(!en&&item.description&&!item.paused)return item.description+(item.personal?" · 仅自己可见":"");
 if(item.local)return item.paused?t("本机已暂停访问"):t("本机 · ")+item.path;
 return [item.username,item.server_id,item.personal?t("仅自己可见"):item.write?t("共享读写"):t("共享只读")].filter(Boolean).join(" · ")
};
function list(id,items,join=false){
 if(id==="libraries" && host==="CodeAgent"){
   const dest=$("destination"),old=dest.value;
   dest.length=1;
   for(const lib of items)if(!lib.paused&&(lib.id==="local"||lib.personal)){
     dest.add(new Option(lib.name+" · "+(lib.description||lib.path||lib.server_id||lib.username),lib.id));
   }
   dest.value=old;
   if(!old && dest.length===2)dest.selectedIndex=1;
 }
 const box=$(id);box.replaceChildren();
 if(!items.length)box.textContent=t("暂时没有可选知识库，请先加入服务器或在本机创建知识库。");
 for(const item of items){
 const row=document.createElement("label"),check=document.createElement("input"),name=document.createElement("strong"),info=document.createElement("small");
 check.type="checkbox";check.value=item.workspace_id&&join?item.workspace_id:item.id;check.checked=join||item.enabled;check.disabled=!!item.paused;
 name.textContent=item.name;info.dataset.info=JSON.stringify({local:item.local,paused:item.paused,path:item.path,username:item.username,server_id:item.server_id,personal:item.personal,write:item.write,description:item.description});info.textContent=describe(item);
 name.append(info);row.append(check,name);box.append(row)
 }}
const selected=id=>Array.from($(id).querySelectorAll("input:checked"),x=>x.value);
async function load(){
 const {agent,preferences:p,libraries,captureStatus,warning}=await call("load");
 if(warning)msg(warning);
 host=({codex:"Codex",claude:"Claude Code",dsh:"DeepSeek Harness",codeagent:"CodeAgent"})[agent];$("title").textContent=host+t(" 插件设置");
 $("capture").hidden=!["codex","dsh"].includes(agent)||!libraries.some(lib=>lib.local);
 list("libraries",libraries);$("notes").checked=p.notes??true;$("recall").checked=p.recall??true;
 if(agent==="codeagent"){
   $("cac").hidden=false;
   $("auto").checked=!!p.capture;
   $("project").value=p.capture?.root||"";
   if(p.capture)$("destination").value=p.capture.target;
   $("captureStatus").textContent=captureStatus||"";
   updateAuto();
 }
 $("mode").value=p.mode||"hybrid";$("save").disabled=false
}
function updateAuto(){
 $("auto").disabled=!$("notes").checked;
 if($("auto").disabled)$("auto").checked=false;
 $("autoFields").hidden=!$("auto").checked;
}
for(const k of ["libraries","notes","recall","mode","auto","project","destination"])$(k).addEventListener("change",()=>{
 updateAuto();
 msg(t($("libraries").querySelector("input")&&!selected("libraries").length?"保存后将暂停知识库检索":"有未保存的更改"))
});
async function save(){
 const capture=host==="CodeAgent"&&$("auto").checked?{root:$("project").value.trim(),target:$("destination").value}:null;
 await call("save",{ids:selected("libraries"),notes:$("notes").checked,recall:$("recall").checked,mode:$("mode").value,capture});
 $("captureStatus").textContent="";
 msg(t("已保存。若工具列表有变化，请重新打开会话。"))
}
run("save",async()=>{
 const fields=[...document.querySelectorAll("#libraries input:enabled,#notes,#recall,#mode")];
 for(const field of fields)field.disabled=true;
 try{await save()}finally{for(const field of fields)field.disabled=false}
});
$("expand").onclick=()=>{$("join").hidden=!$("join").hidden;if(!$("join").hidden)$("sid").focus()};
$("existing").ontoggle=()=>{$("userlabel").textContent=$("existing").open?t("用户名"):t("创建用户名");$("proof").value=""};
for(const id of ["sid","code","gateway"])$(id).oninput=()=>{$("account").hidden=true;$("discover").hidden=false};
$("sid").onpaste=e=>{
 const m=e.clipboardData.getData("text").trim().match(/^(?:服务器 ID|Server ID) (.+)\r?\n(?:加入码|Join code) (.+)(?:\r?\n(?:网关地址|网关|协调服务器|Gateway) (.+))?$/);
 if(m){e.preventDefault();$("sid").value=m[1];$("code").value=m[2];$("gateway").value=m[3]||"";$("advanced").open=!!m[3];$("sid").oninput()}
};
const value=id=>$(id).value.trim(), login=()=>({server_id:value("sid"),code:value("code"),gateway:$("advanced").open?value("gateway"):""});
run("refresh",async()=>{
 const {libraries,warning}=await call("load");
 const old=new Map(Array.from($("libraries").querySelectorAll("input"),x=>[x.value,x.checked]));
 list("libraries",libraries.map(lib=>({...lib,enabled:old.get(lib.id)??lib.enabled})));
 msg(warning||t("已刷新检索范围"));
});
run("discover",async()=>{
 const {workspaces}=await call("discover",login());if(!workspaces.length)throw Error(t("服务器还没有共享知识库"));
 list("spaces",workspaces,true);$("account").hidden=false;$("discover").hidden=true;msg(t("选择要加入的知识库"))
});
run("enroll",async()=>{
 const ids=selected("spaces"),proof=$("existing").open?value("proof"):"";
 if(!ids.length||!value("user")||($("existing").open&&!proof))throw Error(t("请选择知识库并填写身份信息"));
 const user=value("user").toLowerCase();
 if([...user].length>48||(!proof&&!/^[\p{L}\p{N}_. -]+$/u.test(user)))throw Error("用户名需为 1–48 个字符，可用字母、数字、空格和 - _ . / Use 1–48 letters, numbers, spaces, hyphens, underscores or periods.");
 const before=new Set(selected("libraries")),old=new Set(Array.from($("libraries").querySelectorAll("input"),x=>x.value));
 const result=await call("enroll",{...login(),username:value("user"),ids,proof});
 $("join").hidden=true;$("code").value=$("proof").value=$("user").value=$("sid").value="";$("sid").oninput();$("existing").open=false;
 if(result.recovery_key){$("secret").value=result.recovery_key;$("key").showModal()}
 list("libraries",(await call("load")).libraries);
 for(const x of $("libraries").querySelectorAll("input"))if(old.has(x.value))x.checked=before.has(x.value);
 msg(t("已加入。请核对检索范围并保存。"))
});
$("copy").onclick=async()=>{try{await navigator.clipboard.writeText($("secret").value);$("copy").textContent=t("已复制")}catch{$("secret").select()}};
$("key").oncancel=e=>e.preventDefault();$("close").onclick=()=>{$("secret").value="";$("key").close();$("copy").textContent=t("复制密钥")};
load().catch(e=>msg(e.message));
</script></html>"""

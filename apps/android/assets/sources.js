"use strict";
const phoneKinds={
  calendar:["日历与日程","标题、时间、地点和描述","history"],
  contacts:["联系人","姓名、电话、邮箱和单位","link"],
  images:["照片与截图","文件信息，可识别画面文字","note"],
  videos:["视频","文件信息，可识别首帧与中间帧","graph"],
  notes:["笔记与待办","选定目录中的 Markdown 和文本","check"],
  chat:["聊天记录","选定目录中的聊天文本导出","brain"],
  sms:["短信","选定目录中的短信导出，支持 XML","note"],
  snap:["随手拍","照片和备注","camera"],
  shared:["手动分享","从其他应用分享的文本","link"]
};
const phoneCall=(action,args={})=>request("phone",{action,...args});
const phoneFolder=s=>["notes","chat","sms"].includes(s);
const phoneModes=["关闭","仅本机","本机 + 个人库"];
let phoneTimer,phoneQuery="",phoneFilter="",phoneNext=0,phoneItems=[];
async function phoneRefresh(){
  const detail=$(".srcDetail");
  if(detail){
    const state=await phoneCall("status");
    if(detail.isConnected) phoneDetail(detail.dataset.source,state);
    return;
  }
  const home=$("#phoneHome");
  if(!home) return;
  const state=await phoneCall("status");
  if(home.isConnected) phoneHome(state);
}
document.addEventListener("visibilitychange",()=>{if(!document.hidden) phoneRefresh().catch(e=>toast(e.message));});
function phoneHome(state){
  clearTimeout(phoneTimer);
  const pos=$("#phoneHome")?$(".sheet").scrollTop:0;
  const {modes,access,counts,folders,days,auto,wifi,active,ocr,message,time}=state;
  const count=Object.values(counts).reduce((a,b)=>a+b,0);
  const enabled=Object.values(modes).filter(Boolean).length;
  const messageText=(active?"同步中 · ":time?new Date(time).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hour12:false})+" · ":"")+(message||"开启一个或多个来源，默认只存本机");
  if(active || (ocr>=0 && ocr<100)) phoneTimer=setTimeout(()=>phoneRefresh().catch(e=>toast(e.message)),1400);
  const home=$("#phoneHome");
  if(home){
    // Polls must not recreate the sheet or overwrite unsaved controls.
    const patch=(selector,value)=>{
      const node=home.querySelector(selector);
      if(node.textContent!==String(value)) node.textContent=value;
    };
    patch(".srcHero strong",count);
    patch(".srcHero small",messageText);
    patch(".syncNow",active?"停止":"立即同步");
    const sync=home.querySelector(".syncNow");
    sync.dataset.act=active?"phone:stop":"phone:scan";
    sync.disabled=!active&&!enabled;
    const model=home.querySelector("#ocrControl");
    if(model.dataset.state!==String(ocr)){
      model.dataset.state=String(ocr);
      model.innerHTML=ocrControl(ocr);
    }
    for(const [key,mode] of Object.entries(modes)){
      const node=home.querySelector(`[data-act="phone:detail:${key}"] .srcState`);
      const label=mode&&!access[key]?"需重新授权":phoneModes[mode];
      if(node.textContent!==label) node.innerHTML=(mode?icon("check"):"")+label;
    }
    return;
  }
  const sources=Object.keys(modes).map(s=>{
    const [name,desc,glyph]=phoneKinds[s],mode=modes[s];
    const info=mode&&!access[s]?"需重新授权":phoneModes[mode];
    return `<button class="srcRow" data-act="phone:detail:${s}">
      <span class="tile">${icon(glyph)}</span><span class="fill">${name}
      <small>${esc(folders[s]||desc)}</small></span>
      <span class="srcState ${mode?"enabled":""}">${mode?icon("check"):""}${info}</span>${icon("right")}</button>`;
  }).join("");
  sheet("手机资料",`<div id="phoneHome">
    <div class="srcHero"><button data-act="phone:library"><strong>${count}</strong> 条本机资料 ${icon("right")}</button>
    <button class="syncNow" data-act="phone:${active?"stop":"scan"}" ${!active&&!enabled?"disabled":""}>${active?"停止":"立即同步"}</button>
    <small>${esc(messageText)}</small></div>
    ${row("snap","camera","随手拍","拍照、选图或查找以前的照片")}
    <div class="line"><b>资料来源</b><small>已开启 ${enabled} 项</small></div>
    ${sources}
    <div class="srcBlock"><b>同步设置</b>
      <label class="line">自动同步<input type="checkbox" id="phoneAuto" ${auto?"checked":""}></label>
      <small>约每小时一次，电量低时暂停。实际时间由系统安排。</small>
      <label class="line">仅非计费网络上传<input type="checkbox" id="phoneWifi" ${wifi?"checked":""}></label>
      <div class="line">时间范围<div id="phoneDays" class="dayChoices">${[7,30,365].map(d=>`<button data-days="${d}" aria-pressed="${days===d}">${d} 天</button>`).join("")}</div></div>
      <small>日程向前、向后各取这段时间。图片和视频按最近修改时间。联系人及导出目录不受限。</small>
      <button class="wide" data-act="phone:options">保存同步设置</button></div>
    <div class="srcBlock"><b>画面文字识别</b><small>本机识别中英文。启用后，图片和视频来源下次同步时会补录文字，按各自存储设置处理。原文件不上传。</small>
      <div id="ocrControl" data-state="${ocr}">${ocrControl(ocr)}</div></div>
    <small>本机资料加密保存，可在这里搜索。聊天框可一起检索本机资料。仅云端资料参与综合回答。</small></div>`);
  $(".sheet").scrollTop=pos;
  $("#phoneDays").onclick=e=>{
    const day=e.target.closest("[data-days]");
    if(day) for(const option of day.parentElement.children) option.setAttribute("aria-pressed",option===day);
  };
}
function ocrControl(ocr){
  return ocr===100?'<small class="enabled">已启用 · PP-OCRv4</small>':`<button class="wide" data-act="phone:${ocr>=0?"cancel":"ocr"}">${ocr>=0?"下载中 "+ocr+"% · 取消":ocr===-2?"下载失败，重试":"下载并启用 · 15 MB"}</button>`;
}
function phoneDetail(s,state){
  clearTimeout(phoneTimer);
  const {modes,folders,counts,sent,access}=state;
  const [name,desc]=phoneKinds[s],mode=modes[s],folder=phoneFolder(s);
  const hint=folder?`请选择专用导出目录。自动读取顶层 UTF-8 的 TXT、MD、CSV、TSV，每个文件最多 16 MB，按文本行读取。${s==="sms"?"另支持 SMS Backup & Restore 的 SMS XML。":""}${s!=="notes"?"不会直接访问应用消息，需先导出。常见验证码会尝试跳过，仍请检查导出内容。":""}`:
    s==="calendar"?"包括系统日历中可见的重复日程。":s==="contacts"?"读取通讯录中的全部联系人，不读取备注。":"仅处理系统授权的媒体。可选装画面文字识别，不上传图片或视频原件。";
  sheet(name,`<div class="srcDetail" data-source="${s}"><p>${desc}</p><small>${hint}</small>
    <div class="srcBlock"><b>${access[s]===2?"已授权部分媒体":access[s]?"已授权":"未授权"}</b>
    <small>${esc(folders[s]||"")}</small>
    ${!folder||!mode?`<button class="wide" data-act="phone:grant:${s}">${folder?"选择导出目录":access[s]===2?"重选媒体":access[s]?"管理系统权限":"请求读取权限"}</button>`:""}
    ${folder&&folders[s]&&!mode?`<button class="wide red" data-act="phone:forget:${s}">解除目录授权</button>`:""}</div>
    ${!access[s]&&!folder?"<small>如果系统不再弹出授权提示，请到系统设置中的 Hetero KB 应用权限手动开启。</small>":""}
    <b>存储方式</b>
    ${phoneModes.map((label,m)=>`<button class="srcChoice ${m===mode?"enabled":""}" data-act="phone:mode:${s}:${m}" ${m&&!access[s]?"disabled":""}>${label}${m===mode?icon("check"):""}</button>`).join("")}
    <small>更改立即生效。关闭来源会停止读取。删除原件不会清除已保存的副本，云端保留历史版本。</small>
    ${row("phone:library:"+s,"db","查看本机记录",`${counts[s]||0} 条 · 已上传 ${sent[s]||0} 条`)}
    <button class="wide" data-act="phone">返回全部来源</button></div>`);
}
function phoneSearch(){
  const items=phoneItems.map((x,n)=>row("phone:item:"+n,phoneKinds[x.source][2],x.title,
    (x.sent?"已上传":"本机")+" · "+x.text.slice(0,70))).join("");
  sheet("本机资料",`<div class="line"><input type="search" id="phoneQuery" placeholder="搜索标题和正文" value="${esc(phoneQuery)}">
    <button data-act="phone:search">搜索</button></div>
    <div class="line"><button id="phoneFilter" data-act="phone:choose">${phoneKinds[phoneFilter]?.[0]||"全部来源"} ${icon("down")}</button>
    ${phoneFilter?'<button class="red" data-act="phone:clear">清空此来源</button>':""}</div>
    ${items||"<p>没有匹配的本机资料</p>"}
    ${phoneNext?'<button class="wide" data-act="phone:more">下一页</button>':""}
    <button class="wide" data-act="phone">返回手机资料</button>`);
  $("#phoneQuery").onkeydown=e=>{if(e.key==="Enter") $('[data-act="phone:search"]').click();};
}
async function phoneAction(action,s,k){
  if(action==="grant") return Mobile.grantSource(s);
  if(action==="local"){
    await phoneCall("local",{text:$("#body").value,title:$("#title").value});
    dismiss(); return toast("已保存到本机资料");
  }
  if(action==="mode" && k==="2"){
    if(!profile?.libraries) return toast("请先加入个人知识库");
    return sheet("确认上传"+phoneKinds[s][0]+"？",`<p>同步范围内已有和新增的资料均会写入 ${esc(profile.user)} 的云端个人库，并可用于问答。包括正文、文件名及已启用的画面文字。</p>
      <p>服务器 ${esc(profile.server)}</p><small>关闭或清空本机资料无法撤回已上传内容及在途请求。</small>
      <button class="primary" data-act="phone:confirm:${s}">允许上传</button><button class="wide" data-act="phone:detail:${s}">取消</button>`);
  }
  if(action==="clear") return sheet("清空"+phoneKinds[phoneFilter][0]+"？",`<p>${phoneFilter==="snap"?"会删除全部随手拍照片和文字，无法恢复。已上传的文字仍保留在个人库。":"仅删除本机副本，不删除原始内容或云端记录。已开启的来源会在下次同步时重新读取。"}</p><button class="wide red" data-act="phone:remove:${phoneFilter}">确认清空</button>`);
  if(action==="item"){
    const x=phoneItems[Number(s)];
    if(x.source==="snap") return photoDetail(x);
    return sheet("资料详情",`<small>${phoneKinds[x.source][0]} · ${x.sent?"已上传":"本机副本"}</small><h3>${esc(x.title)}</h3><p class="srcText">${esc(x.text)}</p><button class="wide" data-act="phone:results">返回结果</button>`);
  }
  if(action==="results") return phoneSearch();
  if(action==="choose"){
    phoneQuery=$("#phoneQuery").value;
    return sheet("筛选资料来源",`<div id="sourceChoices">
      ${[["",["全部来源","","db"]],...Object.entries(phoneKinds)].map(([key,[name,,glyph]])=>
        `<button class="srcChoice ${key===phoneFilter?"enabled":""}" aria-pressed="${key===phoneFilter}" data-act="phone:filter:${key}">
          <span class="tile">${icon(glyph)}</span><span class="fill">${name}</span>${key===phoneFilter?icon("check"):""}</button>`).join("")}
      <button class="wide" data-act="phone:results">取消</button></div>`);
  }
  if(["library","search","more","filter"].includes(action)){
    if(action==="library"||action==="filter") phoneFilter=s||"";
    if(action!=="filter") phoneQuery=action==="library"?"":$("#phoneQuery").value;
    let data=await phoneCall("search",{source:phoneFilter,query:phoneQuery,before:action==="more"?phoneNext:undefined});
    phoneItems=data.items; phoneNext=data.next;
    return phoneSearch();
  }
  if(action==="remove"){
    phoneItems=[]; phoneQuery="";
    return phoneHome(await phoneCall("clear",{source:s}));
  }
  if(action==="options"){
    const args={auto:$("#phoneAuto").checked,wifi:$("#phoneWifi").checked,days:Number($("#phoneDays [aria-pressed=true]").dataset.days)};
    phoneHome(await phoneCall("options",args)); return toast("已保存同步设置");
  }
  if(["ocr","cancel"].includes(action)) return phoneHome(await phoneCall("ocr",{stop:action==="cancel"}));
  if(action==="confirm"||action==="mode") return phoneHome(await phoneCall("mode",{source:s,mode:action==="confirm"?2:Number(k)}));
  if(action==="detail"||action==="forget") return phoneDetail(s,await phoneCall(action==="forget"?"forget":"status",{source:s}));
  phoneHome(await phoneCall(action||"status"));
}


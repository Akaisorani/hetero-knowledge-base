"use strict";
const $ = s => document.querySelector(s);
const app = $("#app"), overlay = $("#overlay");
const esc = value => String(value??"").replace(/[&<>"']/g, c =>
  ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const paths = {
  camera:"M3 7h4l2-3h6l2 3h4a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1 M16 13a4 4 0 1 1-8 0 4 4 0 1 1 8 0",
  menu:"M3 6h18M3 12h13M3 18h9", new:"M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M10 15l1-4 9-9 3 3-9 9z",
  down:"m6 9 6 6 6-6", right:"m9 6 6 6-6 6", close:"m6 6 12 12M6 18 18 6",
  db:"M4 6a8 3.5 0 1 0 16 0 8 3.5 0 1 0-16 0v12a8 3.5 0 0 0 16 0V6M4 12a8 3.5 0 0 0 16 0",
  note:"M6 3h12a2 2 0 0 1 2 2v10l-6 6H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2M14 21v-6h6M8 8h8M8 12h4",
  plus:"M5 12h14M12 5v14", send:"M12 20V4m-7 7 7-7 7 7", mic:"M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v4",
  search:"M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0m-2 6 5 5",
  brain:"M12 2 9 9l-7 3 7 3 3 7 3-7 7-3-7-3zM19 2v4m-2-2h4",
  graph:"M9 6a3 3 0 1 0 6 0 3 3 0 1 0-6 0M2 18a3 3 0 1 0 6 0 3 3 0 1 0-6 0M16 18a3 3 0 1 0 6 0 3 3 0 1 0-6 0M10 9l-4 6m8-6 4 6M8 18h8",
  copy:"M9 8h11v13H9zM5 16H4V3h11v1",
  lock:"M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3",
  history:"M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l3 2",
  link:"M9 15l6-6M8 10l-2 2a5 5 0 0 0 7 7l2-2M16 14l2-2a5 5 0 0 0-7-7L9 7",
  check:"M4 12l5 5L20 6", trash:"M3 6h18M9 3h6M6 6l1 15h10l1-15M10 10v7m4-7v7",
};
const icon = name => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
const mark = '<span class="mark"><i></i><i></i><i></i><i></i></span>';
const button = (action, glyph, label) => `<button data-act="${action}" aria-label="${label}">${icon(glyph)}</button>`;
const row = (action,glyph,label,desc="") => `<button class="row" data-act="${action}"><span class="tile">${icon(glyph)}</span>
  <span class="fill">${esc(label)}${desc?`<small>${esc(desc)}</small>`:""}</span>${icon("right")}</button>`;
let seq=0, pending=new Map(), timer;
function request(op,args={}) {
  return new Promise((resolve,reject)=>{
    pending.set(++seq,{resolve,reject});
    Mobile.request(seq,op,JSON.stringify(args));
  });
}
function reply(id,error,data) {
  const p=pending.get(id);
  pending.delete(id);
  if(error) p.reject(new Error(error)); else p.resolve(data);
}
function toast(text) {
  clearTimeout(timer);
  $("#toast").textContent=text;
  timer=setTimeout(()=>$("#toast").textContent="",3500);
}

let includePhone=true;
let profile, historyList=[], thread, scope=[], ai=false, busy=false, invitation, recording, noteId;
const libs = () => profile.libraries;
const personal = () => libs().findIndex(l=>l.personal);
const active = () => !scope.length ? "仅本机资料" :
  includePhone ? (scope.length===libs().length?"全部知识库":"本机 + "+scope.length+" 个库") :
  scope.length===libs().length && scope.length>1 ? "全部云端库" :
  scope.length===1 ? libs()[scope[0]].name : `${scope.length} 个知识库`;
const turn = i => thread.turns[Number(i)];
const title = hit => hit.file_name || hit.title || "未命名记忆";
const ref = ({lib,object_id,file_version}) => ({lib,object_id,file_version});
const saveHistory = () => request("history",{history:historyList}).catch(()=>toast("对话未能保存在此设备"));
function dismiss() {
  if($("#photoEditor")) return closePhoto();
  const query=$("#imageQuery");
  if(query) photoCall("discard",{id:query.dataset.id}).catch(()=>{});
  overlay.replaceChildren();
}
function sheet(name,body) {
  overlay.innerHTML=`<div class="shade" data-act="dismiss"></div><section role="dialog" aria-label="${name}">
    <header><b>${name}</b>${button("dismiss","close","关闭")}</header><div class="sheet">${body}</div></section>`;
}
function back() {
  if(dictation) return stopDictation(true);
  if(speechPanel.firstChild) return meetings.back();
  if(busy) return toast("正在处理，请稍候");
  if($("#sourceChoices")) return phoneSearch();
  if(overlay.firstChild) dismiss();
  else if($("#enroll")) connect();
  else Mobile.closeApp();
}
function connect() {
  invitation=null;
  app.innerHTML=`<div class="join"><strong>${mark} Hetero KB</strong>
    <h1>连接你的知识库</h1><p>使用桌面端「云端知识库」里的邀请，<br>在手机上查资料、问问题、记下新想法。</p>
    <label>服务器 ID<input id="server" autocomplete="off" placeholder="输入 ID 或粘贴完整邀请"></label>
    <label>加入码<input type="password" id="code" autocomplete="off" placeholder="16 位加入码"></label>
    <details><summary>网关设置</summary><input id="gateway" value="hkb.akaisora.tech:38763"></details>
    <button class="primary" data-act="find">获取知识库 ${icon("right")}</button>
    <p class="hint">${icon("lock")} 加密连接 · 凭据仅保存在此设备</p>
    <div id="taskBar"></div><button class="wide" data-act="models">${icon("lock")} 语音模型设置</button>
    <button class="wide" data-act="offline">${icon("mic")} 会议转写与随身采集</button>
    <button class="wide" data-act="scratch">${icon("note")} 离线听写</button>
    <button class="wide" data-act="snap">${icon("camera")} 随手拍</button>
    <button class="wide" data-act="phone">${icon("db")} 手机资料</button><button class="wide" data-act="updates">检查更新</button></div>`;
  refreshTask();updateBanner();
  $("#server").onpaste=e=>{
    const lines=e.clipboardData.getData("text").trim().split(/\r?\n/);
    if(lines.length<2) return;
    e.preventDefault();
    for(const [i,id] of ["server","code","gateway"].entries()) {
      if(lines[i]) $("#"+id).value=lines[i].replace(/^(服务器\s*ID|加入码|网关地址|server\s*id|join\s*code|gateway)\s*[:：]?\s*/i,"").trim();
    }
  };
}
async function discover() {
  const form=Object.fromEntries(["server","code","gateway"].map(k=>[k,$("#"+k).value.trim()]));
  if(!form.code || !form.server) return toast("请填写服务器 ID 和加入码");
  const result=await request("discover",form);
  if(!result.workspaces.length) return toast("服务器暂无共享库，请联系管理员");
  invitation=form;
  app.innerHTML=`<div class="join" id="enroll"><button data-act="connect">‹　返回</button>
    <h1>选择知识库</h1><p>加入后还会获得独立的个人知识库。</p>
    ${result.workspaces.map((s,i)=>`<label class="option"><input type="checkbox" value="${esc(s.workspace_id)}" ${i===0?"checked":""}>${esc(s.name)}</label>`).join("")}
    <label>用户名<input maxlength="48" id="user" placeholder="新建或复用已有身份"></label>
    <label>身份凭据<input type="password" id="proof" autocomplete="off" placeholder="恢复密钥或 pair- 授权码"></label>
    <small>新用户留空，加入后请备份恢复密钥。</small>
    <button class="primary" data-act="join">加入知识库</button></div>`;
}
async function enroll() {
  const ids=[...document.querySelectorAll("input:checked")].map(e=>e.value);
  const user=$("#user").value.trim(),proof=$("#proof").value.trim();
  if(!ids.length || !user) return toast("请选库并填写用户名");
  const data=await request("join",{...invitation,user,proof,ids});
  invitation=null;
  start(data);
  if(!proof && data.hasKey) sheet("已加入知识库",`<p>请备份恢复密钥。换设备时需要它来读取你的个人知识库。</p>
    <button class="primary" data-act="key">查看恢复密钥</button><button class="wide" data-act="dismiss">稍后在侧栏查看</button>`);
}
function start(data) {
  dismiss();
  notes=[]; cursor=null;
  profile=data;
  ai=false;
  historyList=data.history||[];
  for(const chat of historyList) for(const t of chat.turns) {
    if(t.answer && !t.uncited) Object.assign(t,citedEvidence(t.answer,t.hits||[]));
  }
  if(!data.libraries) return connect();
  includePhone=true;
  scope=libs().map((_,i)=>i);
  fresh();
}
function fresh(t={turns:[]}) {
  dismiss();
  thread=t;
  app.innerHTML=`<header>${button("menu","menu","打开菜单")}<button class="scope" data-act="scope"><span>${esc(active())}</span>${icon("down")}</button>
    ${button("new","new","新对话")}</header>
    <div id="taskBar"></div><div id="feed"></div>
    <footer><div id="composer">
      <textarea id="query" rows="1" maxlength="1500" placeholder="向知识库提问" aria-label="问题"></textarea>
      <div class="tools">${button("add","plus","添加与采集")}<button class="pill" data-act="mode"></button><span class="fill"></span>
      ${button("snap:find","camera","以图搜图")}${button("voice","mic","语音输入")}${button("send","send","发送")}</div>
    </div></footer>`;
  refreshTask();updateBanner();
  $("#query").oninput=resize;
  $("#query").onkeydown=e=>{ if(e.key==="Enter" && !e.isComposing && !e.shiftKey){e.preventDefault();ask();} };
  modeLabel();
  feed();
  resize();
}
function resize() {
  const input=$("#query");
  input.style.height="auto";
  input.style.height=input.scrollHeight+"px";
  $('[data-act="send"]').disabled=!input.value.trim()||busy||!!dictation;
}
function modeLabel() {
  const el=$(".pill");
  el.innerHTML=!scope.length?icon("search")+"本机检索":ai?icon("brain")+"综合回答":icon("search")+"仅检索";
  el.classList.toggle("on",ai && !!scope.length);
}
function welcome() {
  return `<div class="welcome"><div class="hero">${mark}</div><h1>今天想了解什么？</h1>
    <p>从你的资料和记忆中寻找答案</p>
    <div class="quick">${row("mode","brain",ai?"综合回答已开启":"开启综合回答","结合多条证据，标注出处")}
      ${row("note","note","记录知识与记忆","保存到个人知识库")}
      ${row("hub","mic","会议与随身采集","转写长录音，整理个人知识")}
      ${row("phone","db","手机资料","选择来源，搜索本机资料")}</div></div>`;
}

function response(t,i) {
  const hits=t.status?[]:t.hits||[], key=`${i}:`;
  const text=t.answer ? esc(t.answer).replace(/\[(\d+)\]/g,(raw,j)=>
    !t.uncited && hits[j-1] && j<=6 ? `<button class="cite" data-act="read:${key}${j-1}">${j}</button>` : raw) :
    t.status || (t.local?.length && !hits.length ? `找到 ${t.local.length} 条本机资料` : t.failed ? "检索未完成" : hits.length ? `找到 ${hits.length} 条相关资料` : "没有找到相关内容，试试更具体的关键词或调整知识库范围。");
  return `<article><div class="bubble">${esc(t.query)}</div>
    <div class="by">${mark} Hetero KB <small>${esc(t.scope)} · ${t.ai?"综合回答":"检索"}</small></div>
    <div class="answer ${t.status?"pending":""}">${text}</div>
    ${(t.notices||[]).map(msg=>`<p class="warn">${esc(msg)}</p>`).join("")}
    ${hits.length?`<div class="evidence"><div class="line"><b>${t.answer&&!t.uncited?"资料来源":"检索结果"} · ${hits.length}</b>
      <button data-act="graph:${i}">${icon("graph")} 图谱</button></div>
      ${hits.slice(0,t.expanded?hits.length:3).map((h,j)=>`<button class="hit" data-act="read:${key}${j}">
        <span class="badge ${h.file_name?"":"mint"}">${j+1}</span><span class="fill"><b>${esc(title(h))}</b>
        <small>${esc(libs()[h.lib].name)} · v${esc(h.file_version)}</small><span class="clip">${esc(h.excerpt)}</span></span>${icon("right")}</button>`).join("")}
      ${hits.length>3?`<button class="wide" data-act="expand:${i}">${t.expanded?"收起":"展开全部来源"}</button>`:""}</div>`:""}
    ${t.local?.length?`<div class="evidence phoneEvidence"><b>本机资料 · ${t.local.length}</b>
      <small>仅在本机检索${t.ai?" · 未参与云端回答":""}</small>
      ${t.local.map((h,j)=>`<button class="hit" data-act="localRead:${i}:${j}">
        <span class="badge mint">${icon("note")}</span><span class="fill"><b>${esc(h.title)}</b>
        <small>${esc(phoneKinds[h.source]?.[0])} · ${h.copy?"已同步":"仅本机"}</small>
        <span class="clip">${esc(h.excerpt)}</span></span>${icon("right")}</button>`).join("")}</div>`:""}
    ${t.status?"":`<div class="actions">${t.answer?button("copy:"+i,"copy","复制回答")+button("keep:"+i,"note","保存到个人库"):""}
      <button data-act="retry:${i}">${icon("history")} 重新提问</button></div>`}</article>`;
}
function feed(scroll=true) {
  const view=$("#feed");
  view.innerHTML=thread.turns.length ? thread.turns.map(response).join("") : welcome();
  if(scroll && thread.turns.length) {
    const last=view.lastElementChild;
    view.scrollTop=last.offsetTop-12;
  }
}
async function ask() {
  const query=$("#query").value.trim();
  if(!query || busy || dictation) return;
  const previous=thread.turns[thread.turns.length-1];
  const selection=(includePhone?"mobile/":"cloud/")+scope.join();
  const context=previous?.selection===selection ? previous.query : "";
  const t={query,ai:ai && !!scope.length,scope:active(),selection,notices:[],status:"正在检索知识库…"};
  busy=true;
  $("#suggestions")?.remove();
  $("#query").value="";
  $("#query").blur();
  resize();
  thread.turns.push(t);
  if(thread.turns.length>20) thread.turns.shift();
  feed();
  try {
    const follow=/^(那|还|再|它|他|她|这|有没|上面|其中|how about|what about)|呢[?？]?$/.test(query);
    const search=context && follow ? query+" "+context.slice(0,100) : query;
    const remote=scope.length?request("search",{query:search,scope,revisions:true}).catch(e=>({hits:[],notices:["云端未完成 · "+e.message],failed:true})):Promise.resolve({hits:[],notices:[]});
    if(includePhone){
      try { t.local=(await phoneCall("recall",{query:search})).items; }
      catch {t.notices.push("本机检索失败，请在手机资料中检查。");}
      if(t.local?.length && scope.length){t.status="已查到本机资料，正在检索云端…";feed();}
    }
    const result=await remote;
    t.notices.push(...result.notices);
    t.failed=!!result.failed;
    let candidates=result.hits;
    const personalHits=candidates.filter(h=>h.lib===personal()).concat(result.overflow||[]);
    if(personalHits.length){
      try {
        const data=await phoneCall("versions",{ids:personalHits.map(h=>h.object_id)});
        const remaining=currentEvidence(personalHits,personal(),data.older,query);
        candidates=candidates.map(h=>h.lib===personal()?remaining.shift():h).filter(Boolean);
      } catch {t.notices.push("未能核对手机历史版本，请核实资料日期。");}
    }
    const anchors=(t.local||[]).map(x=>({lib:-1,object_id:x.id,title:x.title,excerpt:x.excerpt}));
    t.hits=rankEvidence(search,[...candidates,...anchors]).filter(h=>h.lib>=0);
    if(t.ai && t.hits.length) {
      t.status="正在综合证据…";
      feed();
      const refs=t.hits.slice(0,6).map(ref);
      const result=await request("answer",{query,previous:previous?.ai && follow ? context : "",refs,consent:"deepseek-v1"});
      const candidates=t.hits.slice(0,refs.length);
      Object.assign(t,citedEvidence(result.answer,candidates));
      if(!t.hits.length){
        t.uncited=true;
        t.hits=candidates;
        t.notices.push((t.incomplete?"回答末尾的引用不完整。":"未找到有效的引用编号。")+"下方为检索结果，可点开核对。");
      } else if(t.incomplete || t.repaired) t.notices.push("引用格式不完整，已关联可核对的编号。");
    }
  } catch(e) {
    t.notices=[...(t.notices||[]),e.message+(t.hits?.length?"，已保留检索结果。":"")];
    if(!t.hits) t.failed=true;
  } finally {
    delete t.status;
    if(t.local) {
      for(const h of t.hits||[]) if(h.lib===personal()){
        const snap=t.local.find(x=>x.source==="snap" && x.copy && x.copy===h.object_id);
        if(snap) h.photoId=snap.id;
      }
      t.local=distinctPhone(t.local,t.hits||[],personal());
    }
    if(t.answer && !t.uncited) for(const hit of t.hits.slice(0,2)) citation(hit).catch(()=>{});
    busy=false;
    historyList=[thread,...historyList.filter(x=>x!==thread)].slice(0,20);
    while(historyList.length>1 && JSON.stringify(historyList).length>1500000) historyList.pop();
    saveHistory();
    feed();
    resize();
  }
}

let notes=[], cursor;
async function listNotes(more=false) {
  const lib=personal();
  if(lib<0) return toast("未获得个人库授权");
  const data=await request("notes",{lib,before:more?cursor:undefined});
  const page=data.citations.map(h=>({...h,lib}));
  notes=more?[...notes,...page]:page;
  cursor=data.before;
  showNotes();
}
function showNotes() {
  sheet("个人记录",`<div class="line"><small>按云端写入顺序排列</small><button data-act="note">${icon("plus")} 添加记录</button></div>
    ${notes.map((h,j)=>`<button class="hit" data-act="detail:${j}"><span class="tile mint">${icon("note")}</span>
      <span class="fill"><b>${esc(title(h))}</b><span class="clip">${esc(h.excerpt)}</span></span>${icon("right")}</button>`).join("") || "<p>还没有个人记录。</p>"}
    ${cursor?'<button class="wide" data-act="more">加载更多</button>':""}`);
}
async function detail(j) {
  const hit=await request("read",ref(notes[j]));
  sheet("个人记录",`<h3>${esc(hit.title)}</h3><div class="original">${esc(hit.text)}</div>
    <button class="wide" data-act="listBack">返回记录</button>`);
}
function related(h) {
  const rows=[];
  for(const t of historyList) for(const entry of t.turns) {
    if(entry.hits?.some(x=>x.lib===h.lib && x.object_id===h.object_id && x.file_version===h.file_version))
      rows.push({query:entry.query,t:historyList.indexOf(t),i:t.turns.indexOf(entry)});
  }
  if(rows.length<2) return "";
  return `<h4>引用这条资料的对话</h4>${rows.slice(0,8).map(r=>row("linked:"+r.t+":"+r.i,"graph",r.query)).join("")}`;
}

function menu() {
  sheet("Hetero KB",`<div class="account"><b>${esc(profile.user)}</b><small>服务器 · ${esc(profile.server)}</small></div>
    ${currentTask()?row("current","mic",taskLabel(currentTask()),"返回当前任务"):""}
    ${row("new","new","新对话")}${row("hub","history","会议与采集记录")}${row("phone","db","手机资料")}${row("scope","db","知识库",active())}${row("notes","note","个人记录")+row("settings","lock","设置")}
    <div class="line"><b>最近对话</b><button data-act="clear">清空</button></div>
    ${historyList.map((t,i)=>`<div class="line"><button class="past" data-act="open:${i}">${esc(t.turns[0].query)}</button>
      ${button("remove:"+i,"trash","删除对话")}</div>`).join("")||"<p>此设备还没有对话。</p>"}`);
}
let updateInfo={}, updateDismissed=false;
function updateLabel(){
  const u=updateInfo;
  return u.meta?"新版本 "+u.meta.name:"当前版本 "+(u.current||"");
}
function updateState(info){
  updateInfo=info;
  updateBanner();
  if($("#updatePanel")) updatePanel();
}
function updateBanner(){
  $("#updateNotice")?.remove();
  if(!updateInfo.meta || updateDismissed || !$("#taskBar")) return;
  $("#taskBar").insertAdjacentHTML("beforebegin",`<div id="updateNotice">
    <button class="fill" data-act="updates">${esc(updateLabel())} 可用　查看更新 ${icon("right")}</button>
    ${button("hideUpdate","close","稍后提醒")}</div>`);
}
function updatePanel(){
  const {current,phase,meta,percent,source="auto",via,version,cached}=updateInfo;
  const running=phase==="downloading", checking=phase==="checking";
  const sources={auto:"自动",sas207:"sas207",github:"GitHub"};
  const fallback=source==="auto" && via==="github";
  const result=via?`${cached?"上次检查 · ":""}${sources[via]} 提供 ${version}`:"";
  const label={checking:source==="auto"?"正在检查 sas207，连接失败时尝试 GitHub…":`正在检查 ${sources[source]}…`,
    current:fallback?"GitHub 未发现更高版本，暂时无法确认 sas207 的版本。":"此更新源未发现更高版本。",
    test:"隔离测试包不接收更新",unreachable:source==="auto"?"两个更新源都未能完成检查，请检查网络后重试。":`${sources[source]} 检查失败，请切换更新源或重试。`,
    lowSpace:"存储空间不足，请释放空间后继续下载。",
    available:"发现新版本",downloading:"正在下载并校验",ready:"已验证安装包",permission:"请允许 Hetero KB 安装应用后返回",failed:"更新失败，请检查网络和可用空间后重试"};
  if(running && $("#updateProgress")){
    $("#updateProgress").value=percent;
    $("#updatePercent").textContent=percent+"%";
    return;
  }
  // Keep the native WebView picker attached while a check completes.
  if(!$("#updateDetails")){
    sheet("应用更新",`<div id="updatePanel" class="modelCard"><b id="updateCurrent"></b>
      <label class="line" for="updateSource"><b>更新源</b>
        <select id="updateSource"><option value="auto">自动（优先 sas207）</option>
          <option value="sas207">sas207</option><option value="github">GitHub</option></select>
      </label><div id="updateDetails"></div></div>`);
    $("#updateSource").onchange=event=>{
      updateDismissed=false;
      Mobile.updateApp(event.target.value);
    };
  }
  $("#updateCurrent").textContent="Hetero KB "+(current||"");
  const select=$("#updateSource");
  if(select.value!==source) select.value=source;
  select.disabled=running;
  $("#updateDetails").innerHTML=`
    ${fallback?'<small class="warn">本次无法连接 sas207，已改用 GitHub。</small>':""}
    ${result?`<small>${esc(result)}</small>`:""}
    <p role="status">${label[phase]||"启动和返回前台时自动检查，每六小时一次。"}</p>
    ${meta?`<b>${esc(meta.name)} · ${(meta.bytes/1e6).toFixed(1)} MB</b>
      <p>${esc(meta.notes||"")}</p>
      ${running?`<progress id="updateProgress" max="100" value="${percent}"></progress><small id="updatePercent">${percent}%</small>
        <button class="wide" data-act="update:cancel">暂停下载</button>`:
        `<small>通过 ${meta.source==="github"?"GitHub":"sas207"} 下载，保留现有数据。首次需允许安装应用，并在系统界面确认。</small>
        <button class="primary" data-act="update:download" ${phase==="checking"?"disabled":""}>${["ready","permission"].includes(phase)?"继续安装":"下载并安装"}</button>`}`:""}
    ${running?"":`<button class="wide" data-act="update:check" ${checking?"disabled":""}>${checking?"正在检查…":"检查更新"}</button>`}`;
}
function peerLabels() {
  const elements=Array.from(overlay.querySelectorAll(".peer-version"));
  if(!elements.length) return;
  request("version").then(peer=>{
    const name=peer.version?"HKB "+peer.version:"远端未报告软件版本";
    const state=peer.incompatible?"无法连接，远端协议 "+peer.api+" 与本机协议 1 不兼容，请更新较旧的一端":
      peer.api?"协议 "+peer.api+" 兼容":"协议未知";
    for(const el of elements) {
      el.textContent=name+" · "+state;
      el.classList.toggle("red",peer.incompatible);
    }
  }).catch(()=>elements.forEach(el=>el.textContent="暂时无法核对远端版本，请检查网络和服务器身份"));
}
function settings() {
  sheet("设置",`${row("updates","history","应用更新",updateLabel())}${row("models","mic","语音模型","五语识别与英语会议精转")}
    <div class="line"><b>身份与连接</b></div><b>${esc(profile.user)}</b><p>服务器 ID　${esc(profile.server)}</p>
    ${libs().map(l=>`<p>${esc(l.name)}<small>设备授权　${esc(l.device)}</small><small class="peer-version">正在核对远端版本…</small></p>`).join("")}
    ${profile.hasKey?row("key","lock","恢复密钥"):""}
    <p>对话仅保存在此设备，最多 20 个对话，每个保留最近 20 轮。断开会清除本机凭据、对话和所有本机会议记录。服务器上的个人记录和设备授权仍保留。</p>
    <button class="wide red" data-act="disconnect">断开连接</button>`);
  peerLabels();
}
function ranges() {
  sheet("检索范围",`<p>勾选云端库时，问题会发到服务器。本机资料只在手机上检索，独立展示，不参与云端综合回答。</p>
    <label class="option"><input type="checkbox" value="-1" ${includePhone?"checked":""}>
    <span>本机资料<small>离线可用 · 已上传的同一副本只列一次</small></span></label>${libs().map((l,i)=>`
    <label class="option"><input type="checkbox" value="${i}" ${scope.includes(i)?"checked":""}>
    <span>${esc(l.name)}<small>${l.personal?"个人 · 可记录":"共享 · 资料与记忆"}</small><small class="peer-version">正在核对远端版本…</small></span></label>`).join("")}
    <button class="primary" data-act="apply">应用范围</button>`);
  peerLabels();
}
function mode() {
  sheet("回答方式",`${row("off","search","仅检索","查看原文片段，不调用大模型")}
    ${row("on","brain","综合回答","由云端 DeepSeek 生成答案")}
    <p>开启后，本次使用期间每次提问会将问题、追问所需的上一个问题和最多 6 条候选片段发送给 DeepSeek，可能包括个人记忆，并产生模型费用。可随时切回仅检索。</p>`);
}
function note(text="") {
  noteId=Mobile.uuid();
  sheet("记录知识与记忆",`
    <label>标题<input id="title" maxlength="200" placeholder="可选，默认取正文开头"></label>
    <textarea rows="6" id="body" maxlength="16000" placeholder="写下值得记住的事…">${esc(text)}</textarea>
    <div class="line"><small>${icon("lock")} 自动分类 · 仅写入云端个人库</small>${button("dictate","mic","语音记录")}</div>
    <button class="primary" data-act="save">保存记录</button>`);
  $(".sheet").oninput=()=>noteId=Mobile.uuid();
}
async function save() {
  const text=$("#body").value.trim(), lib=personal();
  if(!text) return toast("请填写正文");
  if(lib<0) return toast("未获得个人库授权");
  const title=$("#title").value.trim()||Array.from(text).slice(0,32).join("");
  let result;
  try { result=await request("save",{id:noteId,lib,title,text,autoKind:true}); }
  catch(e) { return toast(e.message+"。如未确认保存，请原样重试"); }
  let hit;
  try { hit=await request("read",{lib,...result}); }
  catch { return toast("已收到保存回执，回读失败，请原样重试"); }
  if(hit.text!==text) return toast("内容核对失败，请先检索确认");
  dismiss();
  toast("已保存并回读个人记录");
}

function graph(i,page=0) {
  const {query,hits}=turn(i);
  const nodes=hits.slice(page*6,page*6+6).map((hit,j,all)=>{
    const angle=j*2*Math.PI/all.length-Math.PI/2;
    return {x:50+34*Math.cos(angle),y:50+35*Math.sin(angle),hit,j:page*6+j};
  });
  sheet("证据图谱",`<p>${esc(query)}</p><div class="graph">
    <svg viewBox="0 0 100 100">${nodes.map(n=>`<line x1="50" y1="50" x2="${n.x}" y2="${n.y}"/>`).join("")}</svg>
    <div class="node center">${mark}问题</div>
    ${nodes.map(n=>`<button data-act="read:${i}:${n.j}:${page}" class="node" style="left:${n.x}%;top:${n.y}%">
      <span class="badge ${n.hit.file_name?"":"mint"}">${n.j+1}</span><span>${esc(title(n.hit))}</span></button>`).join("")}
    </div><div class="legend">文档　<span>记忆</span>　点节点查看原文</div>
    ${hits.length>6?`<button class="wide" data-act="graph:${i}:${(page+1)%Math.ceil(hits.length/6)}">下一组 · ${page+1}/${Math.ceil(hits.length/6)}</button>`:""}`);
}
// Keep only a short, in-memory window of authorized evidence. No full text in history.
const originals=new Map();
document.addEventListener("visibilitychange",()=>{if(document.hidden) originals.clear();});
function citation(h){
  const key=JSON.stringify([profile.server,libs()[h.lib].device,ref(h)]);
  const cached=originals.get(key);
  if(cached && performance.now()-cached.at<45000) return cached.promise;
  const promise=request("citation",ref(h));
  originals.set(key,{at:performance.now(),promise});
  if(originals.size>6) originals.delete(originals.keys().next().value);
  promise.catch(()=>{if(originals.get(key)?.promise===promise) originals.delete(key);});
  setTimeout(()=>{if(originals.get(key)?.promise===promise) originals.delete(key);},45000);
  return promise;
}
async function read(i,j,page) {
  const h=turn(i).hits[j];
  sheet("核对原文",`<h3>${esc(title(h))}</h3><small>${esc(libs()[h.lib].name)} · 版本 ${esc(h.file_version)}</small>
    ${h.photoId?photoImage(h.photoId):""}
    <p id="reading" role="status">正在读取完整原文…</p><div class="original">${esc(h.excerpt)}</div>
    <details><summary>对象 ID</summary><small>${esc(h.object_id)}</small></details>${related(h)}
    <button class="wide" data-act="graph:${i}:${page??Math.floor(j/6)}">${icon("graph")} 查看图谱</button>`);
  const status=$("#reading"), body=$(".original");
  try {
    const item=await citation(h);
    if(!status.isConnected) return;
    body.textContent=item.text;
    status.remove();
  } catch(e) {
    if(!status.isConnected) return;
    status.textContent="仅展示检索时的片段 · "+e.message;
    status.insertAdjacentHTML("beforeend",`<button class="wide" data-act="read:${i}:${j}">重新读取</button>`);
  }
}

document.addEventListener("click",async event=>{
  const el=event.target.closest("[data-act]");
  if(!el) return;
  const [op,i,j,k]=el.dataset.act.split(":");
  if(speechPanel.firstChild) return speechAction(op,i,j);
  if(op==="voice" || op==="dictate") return busy?toast("正在处理，请稍候"):voiceClick(el);
  if(op==="cancelVoice") return stopDictation(true);
  if(dictation) return;
  if(op==="current") {
    if($("#addMenu") || $(".account")) dismiss();
    return showCurrentTask();
  }
  if(op==="localRead"){
    const h=turn(i).local[j];
    sheet("本机资料",`<h3>${esc(h.title)}</h3><div class="original">正在核对版本…</div>`);
    const box=$(".original");
    try {
      box.textContent=(await phoneCall("original",{id:h.id,version:h.version})).text;
      if(h.source==="snap") box.insertAdjacentHTML("beforebegin",photoImage(h.id));
    }
    catch(e){box.textContent=e.message;}
    return;
  }
  if(op==="dismiss" && $(".original")){dismiss();return;}
  if(busy) {
    toast("正在处理，请稍候");
    return;
  }
  $("#toast").textContent="";
  const run=async fn=>{
    busy=true;
    const fields=[...document.querySelectorAll('input,textarea')];
    fields.forEach(f=>f.disabled=true);
    el.classList.add("loading");
    try { await fn(); }
    finally { fields.forEach(f=>f.disabled=false); busy=false; el.classList.remove("loading"); if($("#query")) resize(); }
  };
  try {
    if(op==="snap") return await run(()=>photoAction(i,j));
    if(op==="phone") {
      await run(()=>phoneAction(i,j,k));
      if(i==="remove"){
        if(j==="snap") forgetPhoto();
        else for(const chat of historyList) for(const t of chat.turns) if(t.local) t.local=t.local.filter(h=>h.source!==j);
        saveHistory();
        if($("#feed")) feed(false);
      }
      return;
    }
    switch(op) {
      case "updates": updatePanel(); Mobile.updateApp("status");break;
      case "hideUpdate": updateDismissed=true;updateBanner();break;
      case "update":
        if(i==="download" && currentTask()) return toast("请先完成转写或停止采集，再安装更新");
        updateDismissed=false;
        Mobile.updateApp(i);break;
      case "connect": connect(); break;
      case "find": await run(discover); break;
      case "join": await run(enroll); break;
      case "dismiss": dismiss(); break;
      case "menu": menu(); break;
      case "notes": case "more": await run(()=>listNotes(op==="more")); break;
      case "listBack": showNotes(); break;
      case "detail": await run(()=>detail(i)); break;
      case "linked":
        fresh(historyList[i]);
        $("#feed").scrollTop=$("#feed").children[j].offsetTop;
        break;
      case "new": fresh(); break;
      case "open": fresh(historyList[i]); break;
      case "remove":
        if(thread===historyList[i]) fresh();
        historyList.splice(i,1); saveHistory(); menu(); break;
      case "clear": sheet("清空此设备的对话？",'<button class="wide red" data-act="confirm">确认清空</button>'); break;
      case "confirm": historyList=[]; saveHistory(); fresh(); break;
      case "settings": settings(); break;
      case "disconnect": sheet("断开并清除本机数据？",'<p>本机对话、录音转写、手机资料与同步设置都会删除。请先导出需要的文字并备份恢复密钥。</p><button class="wide red" data-act="erase">确认断开</button>'); break;
      case "erase": originals.clear();await request("erase"); phoneItems=[]; savedPhoto=null; phoneQuery=""; thread=null; start({}); break;
      case "key": {
        const key=await request("key");
        sheet("恢复密钥",`<p>凭此密钥可访问你的个人知识库，请妥善保管。</p>
          <code>${esc(key.key)}</code><button class="primary" data-act="copyKey">复制密钥</button>`);
        break;
      }
      case "copyKey": Mobile.copy($("code").textContent); dismiss(); break;
      case "scope": ranges(); break;
      case "apply": {
        const next=[...overlay.querySelectorAll("input:checked")].map(el=>Number(el.value));
        if(!next.length) return toast("请至少选一个知识库");
        includePhone=next.includes(-1);
        scope=next.filter(i=>i>=0);
        $(".scope span").textContent=active();
        modeLabel();if(!thread.turns.length) feed();
        dismiss();
        break;
      }
      case "mode": if(scope.length) mode();else ranges(); break;
      case "on": case "off": ai=op==="on"; modeLabel(); dismiss(); if(!thread.turns.length) feed(); break;
      case "send": await ask(); break;
      case "note": note(); break;
      case "save": await run(save); break;
      case "add": additions(); break;
      case "scratch":
        sheet("离线听写",`<textarea id="body" rows="5" maxlength="16000" placeholder="点按麦克风说话，或按住说完松开"></textarea>
          <div class="line"><button data-act="copyDraft">${icon("copy")}复制文字</button>${button("dictate","mic","语音输入")}</div>
          <button data-act="phone:local" class="primary">保存到本机资料</button>`);break;
      case "copyDraft": Mobile.copy($("#body").value);toast("已复制");break;
      case "copyVoice": Mobile.copy($("#overflowVoice").value);$("#voiceOverflow").remove();toast("已复制");break;
      case "models": openSpeech(); meetings.models(); break;
      case "hub": case "offline": case "import": case "live":
        dismiss();
        openSpeech(profile?.libraries?"#query":null);
        if(op==="import") meetings.importScreen();
        else if(op==="live") await meetings.perform("setupLive");
        else await run(()=>meetings.library());
        break;
      case "keep": note(turn(i).answer); break;
      case "copy": Mobile.copy(turn(i).answer); toast("已复制"); break;
      case "retry": $("#query").value=turn(i).query; resize(); $("#query").focus(); break;
      case "graph": graph(i,Number(j||0)); break;
      case "read": await read(i,j,k); break;
      case "expand": turn(i).expanded=!turn(i).expanded; feed(false); break;
    }
  } catch(e) { toast(e.message); }
});
function shareText(text) {
  if(busy || dictation || overlay.firstChild || speechPanel.firstChild) return toast("请完成当前操作后重新分享");
  if(text.length>16000) return toast("分享文本超过 16000 字，请分段分享");
  note(text);
  $("section header b").textContent="保存分享的文本？";
  $(".sheet small").textContent="确认后才会保存";
  const remote=$('[data-act="save"]');
  remote.textContent="上传到个人库";
  remote.insertAdjacentHTML("beforebegin",'<button class="primary" data-act="phone:local">仅保存到本机</button>');
  if(!profile?.libraries) remote.remove();
  else remote.className="wide";
}
document.addEventListener("DOMContentLoaded",()=>request("profile").then(data=>{start(data); Mobile.ready();}).catch(()=>{
  sheet("本机数据无法读取",'<p>请确认备份后再清除本机数据。</p><button class="wide red" data-act="disconnect">重置</button>');
}));

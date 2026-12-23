"use strict";
// The glossary never changes a transcript without an explicit choice.
function termCandidates(text, glossary) {
  const compact=s=>s.toLowerCase().replace(/[^a-z0-9]/g,"");
  const tokens=[...text.matchAll(/[a-z0-9]+/gi)].slice(0,300);
  const result=[];
  function distance(a,b) {
    const costs=Array.from({length:b.length+1},(_,i)=>i);
    for(let i=1;i<=a.length;i++) {
      let prev=costs[0]++;
      for(let j=1;j<=b.length;j++) {
        const next=costs[j];
        costs[j]=Math.min(costs[j]+1,costs[j-1]+1,prev+(a[i-1]===b[j-1]?0:1));
        prev=next;
      }
    }
    return costs[b.length];
  }
  const words=new Set(glossary.split(/[,，;；\n]/).map(t=>t.trim()).filter(t=>/^[a-z0-9][a-z0-9 .+/-]{2,39}$/i.test(t)));
  for(const word of [...words].slice(0,60)) {
    const goal=compact(word);
    const acronym=/^[A-Z0-9]{3,7}$/.test(word);
    if(goal.length<5 && !acronym) continue;
    const limit=acronym?1:Math.min(4,Math.floor(goal.length/4));
    let best=null;
    for(let i=0;i<tokens.length;i++) {
      const start=tokens[i].index;
      for(let j=i;j<Math.min(i+6,tokens.length);j++) {
        const t=tokens[j], end=t.index+t[0].length;
        const from=text.slice(start,end);
        if(/[^a-z0-9 .-]/i.test(from) || /\.\s/.test(from)) break;
        const source=compact(from);
        if(source.length>goal.length+limit) break;
        if(source.length<goal.length-limit || source[0]!==goal[0]) continue;
        if(acronym && /[a-z]/.test(from)) continue;
        const d=distance(goal,source);
        if(d>limit || (best && d>=best.d)) continue;
        if(!d && from.toLowerCase()===word.toLowerCase()) break;
        best={start,end,from,to:word,d};
      }
    }
    if(best && !text.toLowerCase().includes(word.toLowerCase())) result.push(best);
  }
  return result.sort((a,b)=>a.d-b.d).slice(0,5);
}

function relatedTerms(hits,query) {
  const counts=new Map();
  for(const h of hits) {
    const text=[h.title,h.excerpt].filter(Boolean).join(" ").slice(0,1800);
    for(const m of text.matchAll(/\b[A-Za-z][A-Za-z0-9+#-]{1,27}\b|[《“「]([\u3400-\u9fff]{2,14})[》”」]/g)) {
      const t=m[1]||m[0];
      if(!m[1] && (!/[A-Z]/.test(t.slice(1)) || /^(?:https?|token|password|secret|key|sk-|api[-_]?key)/i.test(t))) continue;
      if(/\d{5}/.test(t) || query.toLowerCase().includes(t.toLowerCase())) continue;
      counts.set(t,(counts.get(t)||0)+1);
    }
  }
  return [...counts].sort((a,b)=>b[1]-a[1]).slice(0,12).map(pair=>pair[0]);
}

document.addEventListener("change",event=>{
  const id=event.target.id;
  if(id==="gpu" && event.target.checked) $("#review").checked=true;
  if(id==="review" && !event.target.checked)
    for(const key of ["gpu","proofread","far"]) $("#"+key).checked=false;
  if((id==="proofread" || id==="far") && event.target.checked && !$("#review").checked) {
    event.target.checked=false;
    toast("请先开启云端复核");
  }
});

function clipState(serial,state) {
  const el=$("#preview");
  if(!el || el.dataset.token!==String(serial)) return;
  el.dataset.playing=state==="playing"?"yes":"no";
  el.textContent=state==="playing"?"停止播放":"▶ 回听原音";
  if(state==="error") toast("无法播放，请重新选择对应录音");
  if(state==="ready") toast("已选择录音，请点回听");
}
// Meeting screens share the voice sheet. The foreground service owns the job.
const meetings=(()=>{
  let levels=[];
  let serial=0, timer, meter, selected, lines=[], filter="all", page=0, saving=false;
  const size=32;
  let glossary="", termTimer, clipToken=0;
  function updateTerms() {
    clearTimeout(termTimer);
    const list=$("#corrections");
    if(!list) return;
    const text=$("#transcript").value;
    list.replaceChildren();
    for(const c of termCandidates(text,$("#glossary")?.value||$("#glossary")?.dataset.terms||"")) {
      const item=document.createElement("button");
      item.type="button";
      item.textContent=c.from+" → "+c.to;
      item.onclick=()=>{
        const field=$("#transcript");
        if(field.value!==text) return updateTerms();
        field.setRangeText(c.to,c.start,c.end,"select");
        updateTerms();
      };
      list.appendChild(item);
    }
  }
  const labels={zh:"中文",en:"英语",ja:"日语",ko:"韩语",yue:"粤语",jp:"日语"};
  const states={complete:"已完成",stopped:"已停止",failed:"未完成，请检查音频、权限和空间",interrupted:"已中断，已保留完成的片段"};
  const clock=ms=>[Math.floor(ms/3600000),Math.floor(ms/60000)%60,Math.floor(ms/1000)%60].map(x=>String(x).padStart(2,"0")).join(":");
  const date=t=>new Date(t).toLocaleString("zh-CN",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",hour12:false});
  const speaker=v=>selected.names[v]||(v?"讲话人 "+v:"未分配");
  const label=s=>s.names.title||(s.live?"随身采集":"会议记录")+" · "+date(s.created);
  const studio=()=>$("#studio");
  function clear() {
    if($("#preview")) Mobile.stopPreview();
    clearTimeout(termTimer);
    ++serial;
    clearTimeout(timer);
    clearInterval(meter);
  }
  function close() {
    clear(); selected=null;lines=[];glossary="";returnForm=null;
  }
  function screen(body,head="会议与采集") {
    clear();
    $("#speech header b").textContent=head;
    studio().innerHTML=body;
    studio().scrollTop=0;
  }
  function reviewOptions(live=false) {
    return `<details><summary>${live?"采集":"导入录音"} · 领域与复核设置</summary>
      <small>根据最近的发言匹配领域。可补充本场专有名词，以逗号分隔。</small>
      <textarea id="hints" rows="2" maxlength="600" placeholder="项目名、缩写、专业术语"></textarea>
      ${live?"":`<label class="option"><input type="checkbox" id="dialogue"><span>多人快问快答<small>英语精转时按较短的停顿分段，减少跨人合并。长篇报告建议关闭。</small></span></label>`}
      ${profile?.libraries?`<button class="wide" data-act="kbTerms">从当前知识库查找相关术语</button><div id="kbTerms"></div>
      <label class="option"><input type="checkbox" id="review"><span>云端复核疑难段<small>将选中的音频与热词发往已连接的知识库服务器，可能包含普通对话。失败时保留本机结果。</small></span></label>
      <label class="option"><input type="checkbox" id="gpu"><span>优先用电脑 GPU 复核<small>包含云端复核。服务器比较两版初稿，将疑难段音频与热词送至其连接的电脑。电脑离线时使用服务器模型。文件保留原稿，采集只给建议。</small></span></label>
      <label class="option"><input type="checkbox" id="proofread"><span>用 DeepSeek 校对<small>需开启复核。发送该段候选文字与术语，可能产生费用。文件保留初稿，采集只给建议。</small></span></label>
      <label class="option"><input type="checkbox" id="far"><span>云端减弱远场混响<small>需开启复核。只建议在回声明显时尝试。</small></span></label>`:"<small>加入知识库后可用云端复核。离线术语用于核对建议。</small>"}
      </details>`;
  }
  let returnForm=null;
  function models(){
    const card=en=>{
      const state=Mobile.modelStatus(en), key=en?"en":"base";
      return `<div class="modelCard"><b>${en?"英语会议精转":"五语识别"}</b>
        <small>${en?"Parakeet · 661 MB · 英语长录音":"SenseVoice · 240 MB · 中英日韩粤"}</small>
        <p>${en?"适合英文会议，保留更长上下文。NVIDIA CC BY 4.0，k2-fsa 转换。":"用于语音输入、随身采集和多语录音转写。"}</p>
        ${state===100?`<span class="ready">${icon("check")} 已就绪</span>`:
          state>=0?`<progress max="100" value="${state}"></progress><div class="line"><small>下载与校验中 · ${state}%</small><button data-act="pauseModel:${key}">暂停</button></div>`:
          `${state===-2?'<small class="warn">下载失败，请检查网络和空间</small>':""}<button class="wide" data-act="getModel:${key}">下载模型</button>`}
        </div>`;
    };
    const top=studio().scrollTop;
    const wasModels=!!$("#modelList");
    screen(`<div id="modelList">${card(false)}${card(true)}
      <small>建议连接 Wi-Fi。模型来自 HF 镜像或 Hugging Face，支持断点续传。关闭页面不影响下载。</small>
      <button class="wide" data-act="modelBack">返回</button></div>`,"语音模型");
    if(wasModels) studio().scrollTop=top;
    if($("#modelList progress")) timer=setTimeout(models,1000);
  }
  function model(en) {
    const form=$("#importForm")||$("#libraryTasks");
    if(form) returnForm={form,title:$("#speech header b").textContent,scroll:studio().scrollTop};
    models();
    if(en) studio().lastElementChild.querySelector(".modelCard:last-of-type")?.scrollIntoView();
  }
  function bindOptions(live){
    const saved=profile?.speech?.[live?"live":"file"]||{};
    const flags={selective:"selective",autoCloud:"auto",review:"review",gpu:"gpu",proofread:"proofread",far:"far",dialogue:"dialogue"};
    for(const [id,key] of Object.entries(flags)){
      const field=$("#"+id);
      if(!field) continue;
      if(key in saved) field.checked=saved[key];
      field.onchange=()=>{
        if(id==="review" && !field.checked) {
          for(const name of ["gpu","proofread","far"]) $("#"+name).checked=false;
        }
        if(["gpu","proofread","far"].includes(id) && field.checked) $("#review").checked=true;
        summary();
      };
    }
    function summary(){
      const active=[["autoCloud","自动入库"],["review","云端复核"],["gpu","电脑 GPU"],["proofread","DeepSeek 校对（可能计费）"],["far","远场处理"],["dialogue","快问快答"]]
        .filter(([id])=>$("#"+id)?.checked).map(([,name])=>name);
      $("#voiceSummary").textContent=active.length?"已选 · "+active.join("、"):"仅在本机处理";
      $("#voiceSummary").classList.toggle("shared",!!($("#review")?.checked||$("#autoCloud")?.checked));
    }
    summary();
  }
  function options(){
    Mobile.meetingOptions(!!$("#review")?.checked,!!$("#far")?.checked,!!$("#proofread")?.checked,
      $("#hints")?.value||"",!!$("#gpu")?.checked,!!$("#dialogue")?.checked);
  }
  function importScreen(){
    if(currentTask()) return showCurrentTask();
    screen(`<div id="importForm">
      <small>沿用上次导入设置。专有名词仅用于本场。</small>
      ${reviewOptions()}
      <div id="voiceSummary"></div>
      ${row("audioFile","note","五语录音转写",Mobile.modelStatus(false)===100?"自动识别语言 · 讲话人分组":"需先在设置下载五语模型")}
      ${row("conference","note","英语会议精转",Mobile.modelStatus(true)===100?"仅英语 · 适合长篇报告":"需先在设置下载英语模型")}
      <button class="wide" data-act="meetings">查看转写记录</button>
    </div>`,"导入录音");
    bindOptions(false);
  }
  function setup() {
    if(currentTask()) return showCurrentTask();
    screen(`<div id="liveForm">
      <p>仅在相关人员知情同意后开启。锁屏后继续采集，关闭此页不会停止。可从首页或通知栏返回。</p>
      <label class="option"><input type="checkbox" id="selective">
      <span>精简重点<small>全文始终加密保留在本机。重点由本机小模型和规则标记，开启后略过把握较低的短句。</small></span></label>
      ${profile?.libraries?`<label class="option"><input type="checkbox" id="autoCloud">
      <span>自动写入云端个人库<small>仅上传命中提醒、偏好、决定等规则的原句。普通对话仅在本机标记。</small></span></label>`:""}
      ${reviewOptions(true)}
      <small>沿用上次采集设置。专有名词仅用于本场。</small>
      <div id="voiceSummary"></div>
      <button class="primary" data-act="startLive">已获同意，开始采集</button>
      <button class="wide" data-act="exitSpeech">取消</button></div>`,"随身采集");
    bindOptions(true);
  }
  function back(){
    if($("#modelList") && returnForm){
      const {form,title,scroll}=returnForm;
      returnForm=null;
      if(form.id==="libraryTasks") return library().catch(e=>toast(e.message));
      screen("",title);
      studio().append(form);
      studio().scrollTop=scroll;
      return;
    }
    if($("#studio [data-act='returnMeeting']") && selected) return open(selected.id,true).catch(e=>toast(e.message));
    if($("#stats") || $("#importForm") || $("#liveForm")) return library().catch(e=>toast(e.message));
    endSpeech();
  }
  function running(s) {
    return s.status==="running"?(s.live?"正在采集":"正在转写"):states[s.status];
  }
  async function library() {
    clear();
    const token=serial;
    const d=await request("sessions");
    if(serial!==token || !studio()) return;
    const list=d.sessions.filter(s=>s.id!==d.current);
    const task=currentTask();
    screen(`<div id="libraryTasks">${task?row("current","mic",taskLabel(task),"返回当前任务 · 查看进度或停止"):
      row("importForm","note","导入录音","五语转写或英语会议精转")+row("setupLive","mic","随身采集","可在后台运行，随时停止")}
      <div class="line"><b>本机记录</b><small>${list.length} 场</small></div>
      ${list.map(s=>row("session:"+s.id,s.live?"mic":"note",label(s),clock(s.elapsed)+"　"+s.count+" 段 · "+running(s))).join("") ||
        '<p>完成的采集和转写会显示在这里。</p>'}</div>`);
    refreshTask();
  }
  function captureInfo(s){
    const a=s.input;
    if(!a) return s.live?'<small>续录仅在本机处理，请先取得在场人员同意</small>':"";
    const active=s.status==="running";
    let hint="";
    if(active && a.silenced) hint="系统已静音麦克风，请检查麦克风总开关或其他录音应用。";
    else if(active && a.detecting) hint="听到人声，停顿后开始转写…";
    else if(active && a.windows>a.completed+s.dropped) hint="正在识别刚才的发言…";
    else if(active && !a.signalAt && s.elapsed>=5000) hint="未收到明显声音，请检查麦克风权限、系统开关和蓝牙输入设备。";
    else if(!s.count && !active && a.filtered) hint="此记录的发言已被旧版筛掉，无法恢复。";
    else if(!s.count && a.windows && !a.decoded) hint="检测到人声，未识别出文字。请靠近麦克风再试。";
    else if(!active && !s.count) hint="这次未识别出发言。";
    else if(!s.count && a.signalAt) hint="有声音，正在等待清晰的人声。";
    else if(active) hint="全文保存在本机";
    const counts=`已识别 ${a.decoded} 句 · 重点 ${lines.filter(l=>l.kind).length} 句 · 重复 ${a.duplicates} 句`;
    const prefs=a.options||{};
    const flags=[prefs.auto&&"自动入库",prefs.review&&"云端复核",prefs.gpu&&"电脑 GPU",prefs.proofread&&"DeepSeek 校对",prefs.far&&"远场处理"].filter(Boolean);
    return `<div class="inputInfo">
      ${active?'<canvas class="wave" aria-label="麦克风音量"></canvas>':""}
      <small class="counts">${counts}</small><small class="signal" ${hint?"":"hidden"}>${hint}</small>
      ${!active?`<small>继续采集 · ${flags.join("、")||"仅本机"} · 请先取得在场人员同意</small>`:""}
      ${active&&a.selective?'<button data-act="keepAll">放宽后续重点筛选</button>':""}
    </div>`;
  }
  function watchLevel(){
    const wave=$("#stats canvas");
    if(wave && !document.hidden) waveFrame(wave,Mobile.micLevel(),levels);
  }

  function stats() {
    const s=selected;
    const asked=lines.filter(r=>r.requested).length, reviewed=lines.filter(r=>r.heard).length;
    const gpu=lines.filter(r=>r.gpu).length;
    const fraction=s.duration?Math.min(100,100*s.elapsed/s.duration):0;
    return `<div class="line"><b>${clock(s.elapsed)}</b>${s.live && s.status!=="running" && !currentTask()?'<button class="resume" data-act="resumeLive">继续采集</button>':`<small>${running(s)}</small>`}</div>
      ${s.status==="running" && !s.live ? `<progress value="${fraction}" max="100"></progress>`:""}
      <small>${s.count} 段 · ${new Set(lines.map(l=>l.voice).filter(Boolean)).size} 个讲话人分组 · ${s.saved} 段已入库${asked?" · 云端复核 "+reviewed+"/"+asked:""}${gpu?" · GPU "+gpu:""}${s.dropped?" · 处理积压丢失 "+s.dropped+" 段":""}</small>${captureInfo(s)}`;
  }
  function lineText(r) {
    return `[${clock(r.start)}] ${speaker(r.voice)}　${r.text}`;
  }
  function display(reset=false) {
    const feed=$("#utterances");
    if(!feed) return;
    const query=$("#meetingSearch").value.trim().toLowerCase();
    const matched=lines.filter(r=>(filter==="all" || r.kind) &&
      (!query || (speaker(r.voice)+r.text).toLowerCase().includes(query)));
    const pages=Math.max(1,Math.ceil(matched.length/size));
    page=Math.max(0,Math.min(page,pages-1));
    const items=matched.slice(page*size,(page+1)*size);
    const markup=items.map(r=>`<button class="utterance" data-act="editLine:${r.pos}">
      <span class="who"><i style="background:hsl(${(r.voice*127+124)%360} 53% 47%)"></i>${esc(speaker(r.voice))}
      <small>${clock(r.start)} · ${esc(labels[r.lang]||r.lang||"自动")}${r.requested&&!r.heard?" · 未复核":r.initial?" · 已校对":r.heard?" · 可对照":r.end-r.start<1800?" · 待核对":""}</small></span>
      <span>${esc(r.text)}</span>
      ${r.kind||r.state!=="local"?`<small>${esc(r.kind)} ${r.state==="saved"?"已入个人库":r.chapter?"章节待重试":r.state==="pending"?"待重试":""}</small>`:""}</button>`).join("")||
      `<p>${query?"没有匹配的片段":filter==="key"?"尚未标记重点，全部发言在「全文」中。":selected.status==="running"?"正在等待发言…":!lines.length?"这次没有保留下来的发言。":"没有匹配的片段"}</p>`;
    if(feed.lastMarkup!==markup){feed.lastMarkup=markup;feed.innerHTML=markup;}
    $("#turnPages").innerHTML=pages>1?`<button data-act="prevPage" ${page===0?"disabled":""}>上一页</button>${page+1} / ${pages}<button data-act="nextPage" ${page+1>=pages?"disabled":""}>下一页</button>`:"";

    const statsBox=$("#stats");
    const html=stats();
    if(statsBox.lastMarkup!==html){
      statsBox.lastMarkup=html;
      if(statsBox.querySelector("canvas")){
        // Preserve the canvas and touch targets while the numbers change.
        const next=document.createElement("div");
        next.innerHTML=html;
        for(const selector of [".line b",":scope > small",".counts",".signal"]){
          const node=statsBox.querySelector(selector), fresh=next.querySelector(selector);
          if(node && fresh){
            if(node.textContent!==fresh.textContent) node.textContent=fresh.textContent;
            node.hidden=fresh.hidden;
          }
        }
      } else statsBox.innerHTML=html;
    }
    if(reset) studio().scrollTop=0;
  }
  function detail() {
    const live=selected.status==="running";
    const search=$("#meetingSearch")?.value||"";
    const useful=lines.some(l=>filter==="all" || l.kind);
    screen(`<div class="line"><button data-act="meetings">‹ 全部记录</button>
        <button data-act="renameAll">${icon("new")} 名称</button>
        ${!live?button("deleteMeeting","trash","删除本机记录"):""}</div>
      <div class="measure" id="stats">${stats()}</div>
      ${live?`<button class="wide red" data-act="stopSession">停止${selected.live?"采集":"转写"}并保留已完成片段</button>`:""}
      ${lines.length?`<div class="line"><button data-act="exportMeeting">${icon("note")} 导出全文</button>
      ${profile?.libraries && !live && (individual().length || (filter==="all" && chapters().length))?'<button data-act="saveMeeting">批量入库</button>':""}
      ${recording && useful?'<button data-act="fillMeeting">填入草稿</button>':""}</div>`:""}
      <div class="segment"><button data-act="fullText" class="${filter==="all"?"chosen":""}">全文</button>
        <button data-act="keyText" class="${filter==="key"?"chosen":""}">重点</button></div>
      <input type="search" id="meetingSearch" placeholder="搜索发言或讲话人">
      <div class="line" id="turnPages"></div><div id="utterances"></div>`, "转写详情");
    $("#speech header b").textContent=label(selected);
    $("#meetingSearch").value=search;
    $("#meetingSearch").hidden=!lines.length;
    $("#studio .segment").hidden=!lines.length && !selected.live;
    $("#meetingSearch").oninput=()=>{page=0;display();};
    display();
    if(live && selected.live) { watchLevel(); meter=setInterval(watchLevel,125); }
    if(live) schedule();
  }
  function schedule() {
    const version=serial;
    timer=setTimeout(async()=>{
      if(version!==serial || !studio()) return;
      if(document.hidden) return schedule();
      try {
        const data=await request("sessions",{session:selected.id,after:Math.max(0,lines.length-10)});
        if(version!==serial) return;
        const s=data.sessions[0];
        if(!s) return library();
        selected=s;
        for(const r of data.rows) lines[r.pos-1]=r;
        if(s.status!=="running" || s.count>lines.length || (lines.length && !$('[data-act="exportMeeting"]'))) return open(s.id,true);
        display();
        schedule();
      } catch { if(version===serial) toast("无法刷新，请重新打开记录"); }
    },selected.live?1100:2200);
  }
  async function open(id,keep=false) {
    clear();
    const token=serial;
    const loaded=[];
    let s;
    do {
      const data=await request("sessions",{session:id,after:loaded.length});
      if(serial!==token || !studio()) return;
      s=data.sessions[0];
      if(!s) return library();
      loaded.push(...data.rows);
      if(!data.rows.length) break;
    } while(loaded.length<s.count);
    lines=loaded;selected=s;
    if(!keep) {levels=[];filter="all";page=0;glossary="";}
    detail();
  }
  function rename() {
    const voices=[...new Set(lines.map(l=>l.voice))].sort((a,b)=>a-b);
    screen(`<label>记录标题<input id="subject" maxlength="50" value="${esc(label(selected))}"></label>
      ${voices.map(v=>`<label>${v?"讲话人 "+v:"未分配"}<input data-voice="${v}" maxlength="24" value="${esc(speaker(v))}"></label>`).join("")}
      <button class="primary" data-act="nameSave">保存到本机</button><button class="wide" data-act="returnMeeting">返回</button>`,"编辑名称");
  }
  function edit(pos) {
    const r=lines[pos-1], local=r.state==="local" && selected.status!=="running";
    const voices=[...new Set([0,...lines.map(l=>l.voice)])].sort((a,b)=>a-b);
    const extra=Array.from({length:24},(_,j)=>j+1).find(v=>!voices.includes(v));
    if(extra && selected.status!=="running") voices.push(extra);
    screen(`<p>${clock(r.start)} — ${clock(r.end)} · ${esc(labels[r.lang]||"自动")}</p>
      ${!selected.live?`<div class="line"><button id="preview" data-act="preview:${pos}">▶ 回听原音</button>
      <button data-act="bindAudio:${pos}">选择原录音</button></div>`:""}
      ${r.domain?`<small>检测到${esc(r.domain)}领域</small>`:""}
      ${r.heard?`<details><summary>查看${selected.live?"本段发言":"转写"}对照</summary>
        ${r.initial?`<p>本机初稿　${esc(r.initial)}</p>`:""}
        <p>${r.gpu?"电脑 GPU":"云端"}听写　${esc(r.heard)}</p>
        ${r.revision?`<p>校对建议　${esc(r.revision)}</p>`:""}
        ${local && !selected.live?`<button data-act="restoreDraft:${pos}">${r.initial?"恢复初稿":"试用云端听写"}</button>`:""}</details>`:""}
      ${local?`<label>讲话人<select id="lineVoice">${voices.map(v=>`<option value="${v}" ${v===r.voice?"selected":""}>${v===extra?"新增 · ":""}${esc(speaker(v))}</option>`).join("")}</select></label>`:esc(speaker(r.voice))}
      <textarea id="transcript" rows="5" ${local?"":"readonly"}>${esc(r.text)}</textarea>
      ${local?`<div id="corrections"></div><details><summary>英文术语核对</summary>
        <small>粘贴本场术语和缩写，用逗号或换行分隔。最多 60 个，仅本次打开记录有效。建议需逐个确认，保存后生效。</small>
        <textarea id="glossary" rows="2" maxlength="2400" placeholder="添加英文术语" data-terms="${esc(r.terms||"")}">${esc(glossary)}</textarea></details>`:""}
      <div class="line"><button data-act="copyText">复制</button>${local?`<button data-act="revise:${pos}">本机保存</button>`:""}</div>
      ${selected.status!=="running" && profile?.libraries && r.state!=="saved"?`<div class="line">
      ${local?`<button data-act="post:${pos}:知识">保存为个人知识</button><button data-act="post:${pos}:记忆">保存为个人记忆</button>`:`<button data-act="post:${pos}">${r.chapter?"重试原始整章写入":"重试原始写入"}</button>`}</div>`:""}
      <button class="wide" data-act="returnMeeting">返回记录</button>`,"核对片段");
    if(local) {
      $("#transcript").oninput=$("#glossary").oninput=()=>{
        glossary=$("#glossary").value;
        clearTimeout(termTimer);termTimer=setTimeout(updateTerms,180);
      };
      updateTerms();
    }
  }

  function chapters() {
    const groups=[];
    const pending=new Set();
    let group;
    for(const r of lines) {
      if(r.state!=="local" || r.text.length>15000) {
        group=null;
        if(r.state==="saved" || pending.has(r.chapter)) continue;
        if(r.chapter) {
          pending.add(r.chapter);
          groups.push({retry:r.chapter});
        } else groups.push({single:r});
        continue;
      }
      const length=lineText(r).length+2;
      if(!group || group.length+length>6500 || r.start-group.start>=300000 || r.pos-group.first>=99) {
        group={first:r.pos,start:r.start,length:0,title:label(selected)+" · "+clock(r.start)};
        groups.push(group);
      }
      group.last=r.pos;
      group.length+=length;
    }
    return groups;
  }
  function individual() {
    return lines.filter(l=>l.state!=="saved" && !l.chapter && (filter==="all" || l.kind));
  }
  function batch() {
    const todo=individual(), groups=filter==="all"?chapters():[];
    if(!todo.length && !groups.length) return toast("没有独立待写入的片段");
    screen(`<p>范围为${filter==="all"?"全文":"重点"}，搜索框不限制上传范围。请确认有权将这些发言写入云端个人库。已经写入的片段会跳过。</p>
      ${groups.length?`<p>按约 5 分钟分章，保留标题、时间和讲话人，存为知识。待重试的内容按原请求发送。</p>
      <button class="primary" data-act="batchGo:chapters">按章节写入 · ${groups.length} 条</button>`:""}
      ${todo.length?`<p>逐条保存沿用已标记的分类，未标记的片段存为知识。跳过待重试的整章。</p>
      <button class="wide" data-act="batchGo">逐条写入 · ${todo.length} 条</button>`:""}
      <button class="wide" data-act="returnMeeting">返回</button>`,"批量写入个人库");
  }
  async function perform(op,i,k) {
    if(saving) {if(op==="haltBatch") saving=false; return;}
    switch(op) {
      case "kbTerms": {
        const box=$("#kbTerms"), field=$("#hints");
        const query=field.value.trim();
        if(!query) return toast("请先在上方填写主题或术语");
        box.textContent="正在查找术语…";
        try {
          const result=await request("search",{scope,query});
          if(!box.isConnected) return;
          const found=relatedTerms(result.hits,query);
          box.textContent=found.length?"点按加入本场词表，复核时会随音频发送":"没有找到相关术语";
          for(const word of found) {
            const btn=document.createElement("button");
            btn.textContent=word;
            btn.onclick=()=>{
              const next=[field.value.trim(),word].filter(Boolean).join(", ");
              const terms=next.split(/[,，;；\n]/).map(t=>t.trim()).filter(Boolean);
              if(terms.length>20 || terms.join("").length>165) return toast("本场词表已满");
              field.value=next;
              btn.remove();
            };
            box.appendChild(btn);
          }
        } catch(e) {box.textContent="术语检索失败";throw e;}
        break;
      }
      case "current": return showCurrentTask();
      case "importForm": return importScreen();
      case "meetings": return library();
      case "session": return open(i);
      case "returnMeeting": return open(selected.id,true);
      case "modelBack": return back();
      case "model": return model(i==="en");
      case "pauseModel": case "getModel":
        Mobile.fetchModel(i==="en",op==="pauseModel");return models();
      case "setupLive": return Mobile.modelStatus(false)===100?setup():model(false);
      case "startLive":
        if(currentTask()) return showCurrentTask();
        $('[data-act="startLive"]').disabled=true;
        options();
        Mobile.listen(!!$("#autoCloud")?.checked,$("#selective").checked,"");
        break;
      case "resumeLive": {
        if(currentTask()) return showCurrentTask();
        if(!selected?.live) return;
        if(Mobile.modelStatus(false)!==100) return model(false);
        const flags=selected.input?.options||{};
        $('[data-act="resumeLive"]').disabled=true;
        Mobile.meetingOptions(!!flags.review,!!flags.far,!!flags.proofread,"",!!flags.gpu,false);
        Mobile.listen(!!flags.auto,!!selected.input?.selective,selected.id);
        break;
      }
      case "keepAll": {
        const session=selected.id;
        profile.speech=await request("keepAll",{session});
        if(selected?.id===session && selected.input && $("#stats")){
          selected.input.selective=false;
          $('[data-act="keepAll"]')?.remove();
          display();
        }
        toast("已放宽重点筛选，自动上传范围不变");
        break;
      }
      case "stopSession":
        Mobile.stopSession();
        $('[data-act="stopSession"]').disabled=true;
        $('[data-act="stopSession"]').textContent="正在完成剩余片段…";
        break;
      case "renameAll": return rename();
      case "nameSave": {
        const names={title:$("#subject").value.trim()};
        studio().querySelectorAll("[data-voice]").forEach(el=>names[el.dataset.voice]=el.value.trim());
        await request("renameSession",{id:selected.id,names});
        return open(selected.id,true);
      }
      case "prevPage": page--;display(true);break;
      case "nextPage": page++;display(true);break;
      case "fullText": case "keyText": filter=op==="fullText"?"all":"key";page=0;detail();break;
      case "restoreDraft": {
        const row=lines[+i-1];$("#transcript").value=row.initial||row.heard;updateTerms();break;
      }
      case "editLine": edit(+i);break;
      case "preview": case "bindAudio": {
        const el=$("#preview"),r=lines[i-1];
        if(op==="preview" && el.dataset.playing==="yes") { Mobile.stopPreview();break; }
        el.dataset.token=String(++clipToken);
        Mobile.preview(selected.id,clipToken,r.start,r.end,op==="bindAudio");
        break;
      }
      case "post": case "revise": {
        const r=lines[i-1], text=$("#transcript").value.trim();
        if(!text || text.length>16000) return toast("请填写 1 至 16000 字");
        const voice=Number($("#lineVoice")?.value??r.voice);
        if(text!==r.text || voice!==r.voice) await request("reviseLine",{id:r.id,text,voice});
        if(op==="post") {
          if(r.chapter) await request("uploadChapter",{session:selected.id,retry:r.chapter});
          else await request("uploadLine",{id:r.id,kind:k});
          toast("已写入并回读");
        }
        return open(selected.id,true);
      }
      case "saveMeeting": return batch();
      case "batchGo": {
        const task=i==="chapters"?chapters():individual().map(single=>({single}));
        const id=selected.id;
        screen('<p id="sync"></p><button class="wide" data-act="haltBatch">完成本条后停止</button>',"写入个人库");
        const token=serial;
        saving=true;
        let n=0;
        try {
          for(const r of task) {
            if(!saving || token!==serial) break;
            $("#sync").textContent=`正在写入 ${n+1} / ${task.length}`;
            if(r.single) await request("uploadLine",{id:r.single.id,kind:r.single.kind||"知识"});
            else await request("uploadChapter",{session:id,...r});
            n++;
          }
        } finally {
          saving=false;
          if(token===serial) {toast(`已完成 ${n} / ${task.length}`);await open(id,true);}
        }
        break;
      }
      case "exportMeeting": Mobile.exportSession(selected.id);break;
      case "fillMeeting": {
        const text=lines.filter(l=>filter==="all" || l.kind).map(l=>l.text).join("\n");
        if(!text) return toast("没有文字可填入");
        if($(recording).value.length+text.length>$(recording).maxLength) return toast("内容过长，请使用导出或批量入库");
        $(recording).value+=text;
        $(recording).dispatchEvent(new Event("input",{bubbles:true}));
        endSpeech();break;
      }
      case "deleteMeeting": screen(`<p>删除此记录的本机文字与名称。已经入库的片段仍会保留。</p>
        <button class="wide red" data-act="removeMeeting">确认删除</button><button class="wide" data-act="returnMeeting">返回</button>`,"删除本机记录？");break;
      case "removeMeeting": await request("removeSession",{id:selected.id});return library();
    }
  }
  return {perform,close,library,open,importScreen,model,models,options,back};
})();
function meetingStarted(id,error) {
  if(error) toast(error);
  if(!id){
    const start=$('[data-act="startLive"],[data-act="resumeLive"]');
    if(start) start.disabled=false;
    refreshTask();
    return;
  }
  const studio=$("#studio");
  refreshTask();
  if(studio) studio.innerHTML='<p class="hint">正在准备转写…</p>';
  setTimeout(()=>{
    refreshTask();
    if(studio?.isConnected && studio.querySelector(".hint"))
      meetings.open(id).catch(e=>toast(e.message));
  },400);
}

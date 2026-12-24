"use strict";

const speechPanel=$("#speech");
let speechSerial=0, dictation=null, taskTimer, lastTask="";
const currentTask=()=>Mobile.currentTask();
function taskLabel(task) {
  return task.startsWith("live:")?"随身采集中":"录音转写中";
}
function refreshTask(){
  clearTimeout(taskTimer);
  const task=currentTask(), host=$("#taskBar");
  if(host && host.dataset.task!==task){
    host.dataset.task=task;
    host.innerHTML=task?`<button class="taskLink" data-act="current"><i></i>${taskLabel(task)}<span class="fill"></span>查看任务 ${icon("right")}</button>`:"";
  }
  if(lastTask && !task && $("#libraryTasks")) meetings.library().catch(e=>toast(e.message));
  if(lastTask && !task && $("#addMenu")) additions();
  lastTask=task;
  if(task && !document.hidden) taskTimer=setTimeout(refreshTask,1600);
}
document.addEventListener("visibilitychange",()=>{if(!document.hidden) refreshTask();});
function additions(){
  const task=currentTask();
  sheet("添加",`<div id="addMenu">
    ${task?row("current","mic",taskLabel(task),"返回当前任务"):""}
    ${row("snap","camera","添加照片记录","拍照或选图，自动填写备注")}
    ${row("note","note","记录知识与记忆","保存到个人知识库")}
    ${task?"":row("import","note","导入录音","五语转写或英语会议精转")+row("live","mic","随身采集","在后台听取人声，提取重点")}
    ${row("hub","history","会议与采集记录","查看、搜索和整理本机转写")}
    ${row("phone","db","手机资料","选择来源与同步方式")}
  </div>`);
}
function endSpeech(){
  meetings.close();
  speechSerial++;
  speechPanel.replaceChildren();
  recording=null;
  refreshTask();
}
function openSpeech(target=null){
  document.activeElement?.blur();
  recording=target;
  speechPanel.innerHTML=`<div class="shade" data-act="exitSpeech"></div>
    <section role="dialog" aria-label="会议与采集">
      <header><b>会议与采集</b>${button("exitSpeech","close","关闭")}</header>
      <div class="sheet" id="studio"></div>
    </section>`;
}
async function showCurrentTask(){
  if(dictation) return toast("请先完成本次语音输入");
  const task=currentTask();
  if(!task){refreshTask();return toast("任务已结束，可在会议与采集记录中查看");}
  if($("#studio")) endSpeech();
  openSpeech(profile?.libraries && !overlay.firstChild?"#query":null);
  try { await meetings.open(task.split(":")[1]); }
  catch(e){endSpeech();toast(e.message);}
}

// Push real input levels at the right edge. Keep a fixed history through UI refreshes.
function waveFrame(canvas,value,levels) {
  if(!canvas || document.hidden) return;
  const width=canvas.clientWidth, height=canvas.clientHeight;
  if(!width || !height) return;
  levels.push(Math.max(0,Math.min(100,value)));
  if(levels.length>180) levels.shift();
  const scale=window.devicePixelRatio||1;
  if(canvas.width!==Math.round(width*scale) || canvas.height!==Math.round(height*scale)){
    canvas.width=Math.round(width*scale);
    canvas.height=Math.round(height*scale);
  }
  const ctx=canvas.getContext("2d");
  ctx.setTransform(scale,0,0,scale,0,0);
  ctx.clearRect(0,0,width,height);
  ctx.strokeStyle=getComputedStyle(canvas).color;
  ctx.lineWidth=2.4; ctx.lineCap="round";
  ctx.beginPath();
  for(let x=width-2,i=levels.length-1;x>0;x-=5,i--){
    const half=Math.max(.1,(height/2-2)*(levels[i]||0)/100);
    ctx.moveTo(x,height/2-half);
    ctx.lineTo(x,height/2+half);
  }
  ctx.stroke();
}
function dictationButton(el){
  return el?.closest('[data-act="voice"],[data-act="dictate"]');
}
function stopDictation(cancel=false){
  const d=dictation;
  if(!d) return;
  if(cancel){
    Mobile.stopVoice(true);
    resetDictation();
  } else if(!d.finishing){
    d.finishing=true;
    d.label.textContent="正在转写…";
    Mobile.stopVoice(false);
  }
}
function resetDictation(){
  const d=dictation;
  if(!d) return;
  dictation=null;
  d.button.parentNode.classList.remove("capturing");
  d.button.innerHTML=icon("mic");
  d.button.classList.remove("listening");
  d.button.setAttribute("aria-label",d.accessible);
  d.field.readOnly=false;
  d.bar.remove();
  if($("#query")) resize();
}
function beginDictation(el){
  if(dictation) return stopDictation();
  if(busy || speechPanel.firstChild) return;
  if(Mobile.modelStatus(false)!==100){
    openSpeech();
    return meetings.model(false);
  }
  const field=$(el.dataset.act==="voice"?"#query":"#body");
  if(!field) return;
  $("#suggestions")?.remove();
  const bar=document.createElement("div");
  bar.className="dictation";
  bar.innerHTML=`${button("cancelVoice","close","取消听写")}<canvas class="wave" aria-label="麦克风音量"></canvas>
    <span class="timer" role="status">准备中</span>`;
  el.parentNode.classList.add("capturing");
  el.before(bar);
  const id=++speechSerial;
  dictation={id,button:el,accessible:el.getAttribute("aria-label"),field,bar,levels:[],label:bar.querySelector(".timer"),
    start:field.selectionStart,end:field.selectionEnd,shared:currentTask().startsWith("live:")};
  field.readOnly=true;
  el.innerHTML='<span class="stopSquare"></span>';
  el.classList.add("listening");
  el.setAttribute("aria-label","结束语音输入");
  if($("#query")) resize();
  Mobile.transcribe(id,false,false);
}

// A short press toggles. Holding captures from touch-down, release commits.
// Capture the pointer so lifting outside the icon cannot leave the microphone on.
let press=null, suppressed=null;
document.addEventListener("pointerdown",e=>{
  const el=dictationButton(e.target);
  if(!el || !e.isPrimary || e.button!==0 || busy || speechPanel.firstChild) return;
  suppressed=null;
  if(dictation || Mobile.modelStatus(false)!==100) return;
  $("#toast").textContent="";
  el.setPointerCapture(e.pointerId);
  beginDictation(el);
  if(!dictation) return;
  const d=dictation;
  press={el,id:e.pointerId,d,down:e.timeStamp,timer:setTimeout(()=>{
    if(dictation===d) d.held=true;
  },600)};
});
function releasePress(e){
  if(!press || press.id!==e.pointerId) return;
  const {el,d,timer,down}=press;
  clearTimeout(timer);
  press=null;
  suppressed=el;
  setTimeout(()=>{if(suppressed===el) suppressed=null;},600);
  if(dictation!==d) return;
  if(e.type==="pointercancel") stopDictation(true);
  else if(e.timeStamp-down>=600) stopDictation();
  else d.held=false;
}
document.addEventListener("pointerup",releasePress);
document.addEventListener("pointercancel",releasePress);
document.addEventListener("contextmenu",e=>{if(dictationButton(e.target)) e.preventDefault();});
function voiceClick(el){
  if(suppressed===el) {suppressed=null;return;}
  beginDictation(el);
}

async function offerTerms(field,text){
  if(!profile?.libraries || !text || text.length>1500) return;
  const names=scope.map(i=>libs()[i].name).join("\n");
  const recent=historyList.slice(0,4).flatMap(t=>t.turns.slice(-2)).flatMap(t=>t.hits||[])
    .filter(h=>scope.includes(h.lib)).map(h=>h.excerpt?.replace(/\s+/g,"")).join("\n").slice(0,6500);
  const {choices}=await request("terms",{text,context:names+"\n"+recent});
  if(!field.isConnected || field.value!==text || !choices.length || dictation) return;
  const list=document.createElement("div");
  list.id="suggestions";
  for(const {from,to} of choices){
    const btn=document.createElement("button");
    const count=text.split(from).length-1;
    btn.textContent=from+" → "+to+(count>1?"（全部 "+count+" 处）":"");
    btn.onclick=()=>{
      const next=field.value.split(from).join(to);
      if(next.length>field.maxLength) return toast("超出字数限制");
      field.value=next;
      field.dispatchEvent(new Event("input",{bubbles:true}));
    };
    list.append(btn);
  }
  field.before(list);
  field.addEventListener("input",()=>list.remove(),{once:true});
}
function speechEvent(id,state,text,value=0){
  const d=dictation;
  if(!d || d.id!==id) {
    if(state==="error" && id===speechSerial && $("#studio")) meetingStarted(null,text);
    return;
  }
  if(state==="recording"){
    if(!d.finishing) {
      d.label.textContent=(d.held?"松开填入 · ":"")+text+" 秒";
      waveFrame(d.bar.querySelector("canvas"),value,d.levels);
    }
    return;
  }
  if(state==="working"){d.finishing=true;d.label.textContent=text;return;}
  resetDictation();
  if(state!=="done") return toast(text||"语音输入已取消");
  const field=d.field;
  if(!field.isConnected) return;
  const result=text.trim();
  if(field.value.length-d.end+d.start+result.length>field.maxLength){
    $("#voiceOverflow")?.remove();
    field.insertAdjacentHTML("beforebegin",`<div id="voiceOverflow"><small>听写内容超出字数，原稿已保留</small><textarea id="overflowVoice" readonly rows="3">${esc(result)}</textarea>
      <button class="wide" data-act="copyVoice">复制听写内容</button></div>`);
    return;
  }
  field.setRangeText(result,d.start,d.end,"end");
  field.dispatchEvent(new Event("input",{bubbles:true}));
  field.scrollTop=field.scrollHeight;
  offerTerms(field,field.value).catch(()=>{});
}
function speechAction(op,i,k){
  if(op==="exitSpeech") return endSpeech();
  if(op==="copyText"){Mobile.copy($("#transcript").value);return toast("已复制");}
  if(op==="audioFile" || op==="conference"){
    if(currentTask()) return showCurrentTask();
    if(Mobile.modelStatus(op==="conference")!==100) return meetings.model(op==="conference");
    meetings.options();
    Mobile.transcribe(++speechSerial,true,op==="conference");
    return;
  }
  meetings.perform(op,i,k).catch(e=>toast(e.message));
}

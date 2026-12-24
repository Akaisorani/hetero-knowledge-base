"use strict";
const photoCall=(action,args={})=>request("photo",{action,...args});
const photoImage=id=>`<button class="photoView" data-act="snap:zoom" aria-label="切换照片大小"><img alt="随手拍照片" src="photo/${esc(id)}"></button>`;
let savedPhoto;

function forgetPhoto(id){
  savedPhoto=null;
  for(const chat of historyList) for(const t of chat.turns){
    if(t.local) t.local=t.local.filter(h=>h.source!=="snap" || (id && h.id!==id));
    for(const h of t.hits||[]) if(!id || id===h.photoId) delete h.photoId;
  }
}
function photoHome(){
  sheet("随手拍",`<p>拍下想记住的内容，识别结果会自动填入备注。</p>
    <button class="primary" data-act="snap:camera">${icon("camera")} 拍一张</button>
    <button class="wide" data-act="snap:pick">从相册或文件选择</button>
    ${row("snap:find","search","以图搜图","用照片查找相似记录")}
    ${row("phone:library:snap","history","查找随手拍","搜索物品、位置或画面文字")}
    <small>照片压缩后加密保存在本机。可单独把文字上传到个人库。</small>`);
}

function imageHome(){
  sheet("以图搜图",`<div id="imageHome"><p>找回本机随手拍里的相似照片和备注。</p>
    <div id="imageActions" role="status">正在检查搜图模型…</div>
    <small>只在本机比对。查询照片不会保存到知识库，也不会上传。</small></div>`);
  imageModel($("#imageHome"));
}

async function imageModel(box,action){
  clearTimeout(box.timer);
  const ticket=box.ticket=(box.ticket||0)+1;
  try {
    const {progress:p}=await photoCall("visual",action?{stop:action==="stop"}:{});
    if(!box.isConnected || box.ticket!==ticket) return;
    const panel=$("#imageActions");
    if(p===100){
      panel.innerHTML=`<button class="primary" data-act="snap:camera:search">${icon("camera")} 拍照搜索</button>
        <button class="wide" data-act="snap:pick:search">从相册或文件选择</button>`;
      return;
    }
    panel.innerHTML=p>=0?`<button class="wide" data-act="snap:visual:stop">下载中 ${p}% · 暂停</button>`:
      `<button class="primary" data-act="snap:visual:start">${p===-2?"重试下载":"下载搜图模型"} · 约 25 MB</button>
       <small>${p===-2?"下载未完成，请检查网络和存储空间。":""}下载后可离线使用，首次搜索会为旧照片建立索引。</small>`;
    if(p>=0) box.timer=setTimeout(()=>imageModel(box),1000);
  } catch(e) { if(box.isConnected) toast(e.message); }
}

function imageProgress(id,n,total){
  const panel=$("#imageQuery");
  if(panel?.dataset.id===id) panel.textContent="正在为已有照片建立索引 · "+n+" / "+total;
}

async function imageSearch(id){
  sheet("以图搜图",`<p id="imageQuery" data-id="${esc(id)}" role="status">正在本机比对照片…</p>
    <button class="wide" data-act="dismiss">取消搜索</button>`);
  const box=$("#imageQuery");
  try {
    const results=await request("analyzePhoto",{action:"similar",id});
    if(box.isConnected) imageResults(results);
  } catch(e) {
    if(box.isConnected) { imageHome(); toast(e.message); }
  }
}

function imageResults(results){
  const {items,searched,skipped}=results;
  const hint=items.length?"已比对 "+searched+" 张照片，按相似度排序。请核对原图和备注。":
    searched?"没有找到明显相似的照片，试试靠近物品再拍。":
    skipped?"暂时没有可比对的照片。":"还没有本机照片。先添加一条随手拍记录再来搜索。";
  sheet("以图搜图",`<div id="imageResults"><p>${hint}</p>
    ${skipped?`<small>${skipped} 张未能建立索引，下次搜索会重试。</small>`:""}
    ${items.map((x,i)=>`<button class="imageMatch" data-act="snap:match:${i}">
      <img loading="lazy" src="photo/${esc(x.id)}" alt="">
      <span class="fill">${esc(x.text.slice(0,180))}</span>${icon("right")}</button>`).join("")}
    <button class="wide" data-act="snap:find">${icon("camera")} 再搜一张</button></div>`);
  $("#imageResults").results=results;
}

function photoReady(id,search=false){
  if(search) return imageSearch(id);
  sheet("随手拍",`<div id="photoEditor">
    ${photoImage(id)}
    <div class="line"><label for="body">备注</label>${button("dictate","mic","语音输入备注")}</div>
    <textarea id="body" rows="6" maxlength="15940" placeholder="写下地点、物品或想记住的事…"></textarea>
    <small id="photoState" role="status"></small>
    <div id="photoModels"></div>
    <div id="photoDiscard" hidden><p>照片和备注还没有保存。</p>
      <button class="wide red" data-act="snap:discard">放弃这张照片</button>
      <button class="wide" data-act="snap:resume">继续编辑</button></div>
    </div>`);
  const editor=$("#photoEditor");
  editor.closest("section").insertAdjacentHTML("beforeend",
    '<div class="photoSave"><button class="primary" data-act="snap:save">保存到本机</button></div>');
  editor.draft={id,when:new Date().toLocaleString("zh-CN",{hour12:false}),poll:0,run:0,auto:"",seen:new Set()};
  $("#body").addEventListener("input",()=>{editor.draft.edited=true;});
  updatePhoto(editor);
}

function closePhoto(){
  const box=$("#photoDiscard");
  box.hidden=false;
  box.scrollIntoView({block:"end"});
}

// The visible note is the only source of saved text. Preserve edits, deletions and the caret.
function fillPhotoNote(field,d,result){
  const parts=["objects","ocr"].filter(k=>result[k]);
  const unchanged=field.value===d.auto && !d.edited;
  const extra=parts.filter(k=>unchanged || !d.seen.has(k)).map(k=>result[k]).join("\n");
  if(!extra) return true;
  const start=unchanged?0:field.value.length;
  const text=(start && !field.value.endsWith("\n")?"\n":"")+extra;
  if(start+text.length>field.maxLength) return false;
  field.setRangeText(text,start,field.value.length,"preserve");
  if(unchanged) d.auto=field.value;
  for(const k of parts) d.seen.add(k);
  return true;
}

async function updatePhoto(editor,model){
  const d=editor.draft;
  clearTimeout(d.timer);
  const ticket=++d.poll;
  const status=$("#photoState"),save=$('[data-act="snap:save"]');
  try {
    const state=model?await photoCall("download",{stop:model==="stop"}):await photoCall("status");
    if(!editor.isConnected || ticket!==d.poll) return;
    const sizes={objects:13.8,scene:15.3,ocr:14.9,detector:4.8};
    const missing=Object.keys(sizes).filter(k=>state[k]!==100);
    const active=missing.filter(k=>state[k]>=0);
    const mb=Math.ceil(missing.reduce((sum,k)=>sum+sizes[k],0));
    const progress=Math.floor(Object.values(state).reduce((sum,n)=>sum+Math.max(0,n),0)/4);
    const label=active.length?"下载中 "+progress+"% · 暂停":
      (missing.some(k=>state[k]===-2)?"重试下载":"下载离线识别模型")+" · 约 "+mb+" MB";
    $("#photoModels").innerHTML=missing.length?`<button class="wide" data-act="snap:model:${active.length?"stop":"start"}">${label}</button>`:"";
    if(active.length) {
      d.timer=setTimeout(()=>updatePhoto(editor),1000);
      status.textContent="下载完成后自动识别，照片保留在本机。";
      return;
    }
    const key=Object.keys(sizes).filter(k=>state[k]===100).join();
    if(!key || (state.ocr!==100 && state.objects!==100 && state.scene!==100)){
      status.textContent="可直接保存。下载模型后，识别内容会自动填入备注。";
      return;
    }
    if(d.last===key && !model) {
      if(d.message) status.textContent=d.message;
      return;
    }
    d.last=key;
    const run=++d.run;
    status.textContent="正在本机识别，可以先写备注。";
    save.textContent="跳过识别，直接保存";
    const result=await request("analyzePhoto",{action:"analyze",id:d.id});
    if(!editor.isConnected || run!==d.run) return;
    const ok=fillPhotoNote($("#body"),d,result);
    const warnings=[];
    if(result.objectError || result.sceneError || result.ocrError || result.detectorError) warnings.push("部分识别未完成");
    if(!ok) warnings.push("备注空间不足，已保留你的输入");
    else if(!result.objects && !result.ocr) warnings.push("没有识别到清晰内容，可手动备注");
    else warnings.push(result.ocr && result.uncertain?"部分小字不清晰，请核对备注":"识别内容可直接修改");
    status.textContent=d.message=warnings.join(" · ");
    save.textContent="保存到本机";
  } catch(e) {
    if(editor.isConnected && ticket===d.poll){
      status.textContent="识别未完成，仍可手动记录。";
      save.textContent="保存到本机";
    }
  }
}

function photoDetail(x,fromList=true,results=null){
  savedPhoto=x;
  const upload=!x.sent && profile?.libraries?.some(l=>l.personal && l.write);
  sheet("随手拍",`${photoImage(x.id)}<small>${x.sent?"文字已上传 · 照片仅本机":"仅本机"}</small>
    <h3>${esc(x.title)}</h3><p class="srcText">${esc(x.text)}</p>
    ${upload?`<button class="wide" data-act="snap:upload">上传文字到个人库</button>
      <div id="confirmUpload" hidden><small>仅把上述标题和正文写入 ${esc(profile.user)} 的个人库。清除本机照片不会撤回上传。</small>
      <button class="primary" data-act="snap:confirm">确认上传文字</button></div>`:""}
    ${results?'<button class="wide" id="backImages" data-act="snap:back">返回搜图结果</button>':`
    <button class="wide" data-act="snap:camera">${icon("camera")} 再拍一张</button>
    <button class="wide" data-act="${fromList?"phone:results":"phone:library:snap"}">${fromList?"返回结果":"查看随手拍"}</button>`}
    <button class="wide red" data-act="snap:delete">删除本机照片和文字</button>
    <button class="wide red" id="deletePhoto" hidden data-act="snap:remove">确认删除本机记录</button>`);
  if(results) $("#backImages").results=results;
}

async function photoAction(action,arg){
  if(!action) return photoHome();
  if(action==="find") return imageHome();
  if(action==="visual") { imageModel($("#imageHome"),arg); return; }
  if(action==="match"){
    const data=$("#imageResults").results;
    return photoDetail(data.items[Number(arg)],true,data);
  }
  if(action==="back") return imageResults($("#backImages").results);
  if(action==="camera" || action==="pick") return Mobile.takePhoto(action==="camera",arg==="search");
  if(action==="zoom") return $(".photoView").classList.toggle("large");
  if(action==="upload") {
    $("#confirmUpload").hidden=false;
    $("#confirmUpload").scrollIntoView({block:"nearest"});
    return;
  }
  if(action==="confirm"){
    await request("uploadPhotoText",{id:savedPhoto.id});
    savedPhoto.sent=true;
    photoDetail(savedPhoto,false,$("#backImages")?.results);
    return toast("文字已上传并核对");
  }
  if(action==="delete") { $("#deletePhoto").hidden=false; $("#deletePhoto").scrollIntoView(); return; }
  if(action==="remove"){
    await phoneCall("deletePhoto",{id:savedPhoto.id});
    forgetPhoto(savedPhoto.id);
    if($("#feed")) { saveHistory(); feed(false); }
    return phoneAction("library","snap");
  }
  const editor=$("#photoEditor"),d=editor.draft;
  if(action==="resume") { $("#photoDiscard").hidden=true; return; }
  if(action==="discard"){
    await photoCall("discard",{id:d.id});
    overlay.replaceChildren();
    return;
  }
  if(action==="model") { updatePhoto(editor,arg); return; }
  if(action==="save"){
    const note=$("#body").value.trim();
    const lines=note.split("\n");
    const first=(!d.edited && lines.find(line=>line.startsWith("招牌 · "))) ||
      lines.find(line=>line.trim() && !line.startsWith("场景（推测）")) || note || d.when;
    const title="随手拍 · "+Array.from(first).slice(0,70).join("");
    const text=[note,"记录于 "+d.when].filter(Boolean).join("\n");
    if(text.length>16000) return toast("正文超过 16000 字，请精简");
    await photoCall("save",{id:d.id,title,text});
    photoDetail({id:d.id,title,text},false);
    toast("已保存到本机资料");
  }
}

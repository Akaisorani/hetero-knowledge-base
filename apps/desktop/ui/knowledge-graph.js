import { tr } from "./language.js";
import { resultFormat, paintFormat } from "./result-format.js";

const describe = fields => [...new Set(fields.filter(Boolean))].join(" · ");
const roles = {
  hit: [tr("直接命中"),"#365bd9","#eaf0ff"],
  related: [tr("关联资料"),"#087f78","#e1f6f1"],
  memory: [tr("记忆"),"#7541bd","#f1eaff"],
  topic: [tr("记忆主题"),"#a35805","#fff1d9"],
  answer: [tr("本次回答"),"#b63268","#ffeaf2"],
};
const relations = { DEFINED_IN:tr("所属文件"), RELATED:tr("关联资料"), REFERENCES_MEDIA:tr("引用媒体"),
  REFERENCED_BY:tr("被原文引用"), ALIGNED_MEDIA:tr("同一视频时间段"), ADJACENT_TRANSCRIPT:tr("相邻语音片段"),
  DERIVED_FROM:tr("源自记忆依据"), CONFLICTS_WITH:tr("内容冲突"), SUPPORTED_BY:tr("记忆依据"), CITES:tr("引用原文"), CANDIDATE:tr("待核对材料") };

export function bindKnowledgeGraph({ $, openProof, reveal, expand }) {
  const panel = $("knowledge-graph");
  const canvas = $("graph-canvas");
  const ctx = canvas.getContext("2d");
  const picker = $("graph-node-picker");
  const points = new Map();
  const edges = new Map();
  const legend = $("graph-legend");
  const buttons = new Map();
  let epoch = 0;
  // Stable ordering. Cycling a category never hides other nodes or evidence.
  function updateLegend() {
    $("graph-link-guide").hidden=![...edges.values()].some(edge=>points.get(edge.from)?.references);
    const options = [];
    for(const [key,item] of points) {
      const option = new Option(describe([roles[item.role][0], item.format.label, item.name,
        item.location,item.filename!==item.name ? item.filename : ""]),key);
      option.dataset.role=item.role;
      option.dataset.format=item.format.label;
      options.push(option);
    }
    picker.replaceChildren(...options);
    for(const [role,[name,color,tint]] of Object.entries(roles)){
      const keys=[...points].filter(([,p])=>p.role===role).map(([k])=>k);
      const button=buttons.get(role) || document.createElement("button");
      if(!keys.length){ button.remove(); buttons.delete(role); continue; }
      button.type="button";
      button.dataset.role=role;
      button.style.setProperty("--role",color);
      button.style.setProperty("--tint",tint);
      const count=document.createElement("span");
      count.textContent=keys.length;
      button.replaceChildren(name,count);
      button.title=tr("定位下一个节点 · @",name);
      button.onclick=()=>{
        picker.value=keys[(keys.indexOf(picker.value)+1)%keys.length];
        center(points.get(picker.value));
      };
      buttons.set(role,button);
      legend.append(button);
    }
  }
  let scale = 1, x = 0, y = 0, drag = null;
  const position = (id, version) => id && Number.isInteger(version) ? id + "@" + version : null;
  // Stable spring layout. Relax only on data/size changes, not every frame.
  let adjusted = false, hovered = null;
  const labelBoxes = [];
  function layout(keep=false) {
    const nodes=[...points.values()];
    const width=canvas.clientWidth, height=canvas.clientHeight;
    if (!nodes.length || !width || !height) return;
    const links=[...edges.values()].map(e=>[points.get(e.from),points.get(e.to)]);
    const ratio=Math.min(2.4,Math.max(.6,width/height));
    const fixed=new Set();
    nodes.forEach((a,i)=>{
      if(keep && a.x!=null) fixed.add(a);
      else {
        const angle=i*2.39996, radius=48*Math.sqrt(i+1);
        a.x=width/2+radius*Math.cos(angle)*Math.sqrt(ratio);
        a.y=height/2+radius*Math.sin(angle)/Math.sqrt(ratio);
      }
    });
    for(let step=0;step<125;step++){
      for(const a of nodes){
        a.dx=(width/2-a.x)*.037/ratio;
        a.dy=(height/2-a.y)*.037*ratio;
      }
      for(let i=0;i<nodes.length;i++) for(let j=0;j<i;j++){
        const a=nodes[i], b=nodes[j];
        const dx=a.x-b.x, dy=a.y-b.y, d=Math.max(1,Math.sqrt(dx*dx+dy*dy));
        const f=32000/(d*d*d);
        a.dx+=dx*f; b.dx-=dx*f; a.dy+=dy*f; b.dy-=dy*f;
      }
      for(const [a,b] of links){
        const dx=a.x-b.x, dy=a.y-b.y;
        const f=.1*(1-102/Math.max(1,Math.hypot(dx,dy)));
        a.dx-=dx*f; b.dx+=dx*f; a.dy-=dy*f; b.dy+=dy*f;
      }
      for(const a of nodes){
        if(fixed.has(a)) continue;
        const t=Math.min(.95-step*.006,16/Math.max(1,Math.hypot(a.dx,a.dy)));
        a.x+=t*a.dx;a.y+=t*a.dy;
      }
    }
    if(keep)return;
    fit();
  }
  // Refit the world rectangle even after manual pan or zoom. Keep dragged nodes
  // in their relative positions instead of restarting the spring simulation.
  function fit(){
    const width=canvas.clientWidth, height=canvas.clientHeight;
    const nodes=[...points.values()];
    if (!nodes.length || !width || !height) return;
    const xs=nodes.map(a=>a.x), ys=nodes.map(a=>a.y);
    const left=Math.min(...xs),top=Math.min(...ys);
    const w=Math.max(...xs)-left,h=Math.max(...ys)-top;
    const roomX=Math.max(40,width-Math.min(width*.34,180)),roomY=Math.max(40,height-106);
    const sx=roomX/Math.max(w,1),sy=roomY/Math.max(h,1);
    // Normalize the world on every fit. Repeated compact/wide transitions must
    // never accumulate a previous viewport's anisotropic stretch.
    scale=Math.max(.6,Math.min(1.35,sx,sy));
    // Fill the available canvas without stretching node glyphs or label text.
    const fx=w>0?Math.min(sx/scale,2.8):1, fy=h>0?Math.min(sy/scale,2.8):1;
    for(const a of nodes){a.x=(a.x-left-w/2)*fx;a.y=(a.y-top-h/2)*fy;}
    x=width/2; y=height/2-25;
  }
  function paint() {
    if (panel.hidden || !canvas.clientWidth || !canvas.clientHeight) return;
    const width = canvas.clientWidth, height = canvas.clientHeight;
    const pixel = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * pixel) || canvas.height !== Math.round(height * pixel)) {
      canvas.width = Math.round(width * pixel); canvas.height = Math.round(height * pixel);
    }
    ctx.setTransform(pixel, 0, 0, pixel, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.translate(x, y);
    ctx.scale(scale, scale);
    for (const edge of edges.values()) {
      const from = points.get(edge.from), to = points.get(edge.to);
      ctx.beginPath();
      ctx.moveTo(from.x, from.y);
      ctx.lineTo(to.x, to.y);
      const active=edge.from===picker.value || edge.to===picker.value;
      const derived=!!from.references;
      ctx.setLineDash(derived?[5,4]:[]);
      ctx.strokeStyle = active ? roles[points.get(picker.value).role][1] : derived?"#ad9ec8":"#adbfd9";
      ctx.globalAlpha=active ? 1 : .72;
      ctx.lineWidth = 1.4;
      ctx.stroke();
    }
    ctx.setLineDash([]);
    ctx.globalAlpha=1;
    for (const [id, item] of points) {
      const selected = picker.value === id;
      const [,color,tint]=roles[item.role];
      ctx.beginPath();
      const radius=selected ? 20 : 17;
      ctx.arc(item.x,item.y,radius,0,Math.PI*2);
      ctx.fillStyle=selected ? color : "white";
      ctx.shadowBlur=selected ? 16 : 7;
      ctx.shadowColor=selected ? color+"66" : "#344c8322";
      ctx.fill();
      ctx.shadowBlur=0;
      ctx.strokeStyle=selected ? tint : color;
      ctx.lineWidth=selected ? 3 : 1.6;
      ctx.stroke();
      ctx.save();
      const size=selected ? 25 : 22;
      ctx.translate(item.x-size/2,item.y-size/2);
      ctx.scale(size/24,size/24);
      paintFormat(ctx,item.format,selected ? "white" : color);
      ctx.restore();
    }
    ctx.setTransform(pixel,0,0,pixel,0,0);
    paintLabels(width,height);
  }
  // Keep text at screen size, even in the compact graph. Reserve node circles
  // before placing labels so a label cannot mask the next click target.
  function paintLabels(width,height) {
    labelBoxes.length=0;
    const linked=new Set();
    for(const e of edges.values()) {
      if(e.from===picker.value) linked.add(e.to);
      if(e.to===picker.value) linked.add(e.from);
    }
    const visible=[];
    const occupied=[];
    for(const [key,item] of points){
      const cx=x+item.x*scale,cy=y+item.y*scale;
      if(cx<0 || cx>width || cy<0 || cy>height) continue;
      const r=(key===picker.value?21:18)*scale+2;
      occupied.push([cx-r,cy-r,cx+r,cy+r]);
      const rank=key===hovered?5:key===picker.value?4:linked.has(key)?3:item.match?2:1;
      visible.push({key,item,cx,cy,r,rank});
    }
    const limit=Math.min(width-24,width<500?140:164);
    if(limit<40)return;
    const lineHeight=16;
    for (const {key,item,cx,cy,r,rank} of visible.sort((a,b)=>b.rank-a.rank)){
      ctx.font=(rank>=4?"600 ":"")+"12px Microsoft YaHei UI, sans-serif";
      const text=(item.location?.startsWith(tr("文件 · ")) ? tr("文件 · ") : "")+item.name+(item.page?" · "+item.page:"");
      const lines=[];
      let line="";
      // Keep the page number with the last word, even when it wraps.
      for(const token of text.match(/(?:[(（]?[a-zA-Z0-9._-]+|.)[)），。！？、,:：]*(?: · [0-9]+$)?/gu)||[]){
        if(!token.trim() && (!line || ctx.measureText(line+token).width>limit))continue;
        if(line && ctx.measureText(line+token).width>limit){
          lines.push(line.trim());
          line="";
        }
        for(const ch of token) {
          if(line && ctx.measureText(line+ch).width>limit) {
            lines.push(line.trim());
            line="";
          }
          line+=ch;
        }
      }
      if(line.trim())lines.push(line.trim());
      if(!lines.length || lines.length>3 && rank<4)continue;
      const w=Math.ceil(Math.max(...lines.map(l=>ctx.measureText(l).width)))+12;
      const h=lines.length*lineHeight+6;
      const midX=Math.max(2,Math.min(width-w-2,cx-w/2));
      const a=midX,b=cy+r+4;
      // Fixed baseline. Never flip a caption to the other side during a drag.
      if(rank<4 && (b+h>height || occupied.some(([l,t,right,bottom])=>
        a+w+2>=l && b+h+2>=t && right+2>=a && bottom+2>=b)))continue;
      occupied.push([a,b,a+w,b+h]);
      labelBoxes.push({key,left:a,top:b,right:a+w,bottom:b+h});
      ctx.fillStyle=rank>=4?roles[item.role][2]:"rgba(255,255,255,.94)";
      ctx.beginPath();
      ctx.roundRect(a,b,w,h,6);
      ctx.fill();
      ctx.fillStyle=rank>=4?roles[item.role][1]:"#213755";
      ctx.textAlign="center";
      lines.forEach((str,i)=>ctx.fillText(str,a+w/2,b+15+i*lineHeight));
    }
  }
  function selected() {
    const item = points.get(picker.value);
    for (const [role,button] of buttons) button.setAttribute("aria-current",String(item?.role===role));
    $("graph-open-proof").disabled = !item;
    $("graph-open-proof").textContent = item?.action || tr("核对原文");
    $("graph-expand-node").disabled = !item || item.expanded || item.expanding || !item.canExpand;
    const labels = [...new Set([...edges.values()].filter(e => e.from === picker.value || e.to === picker.value).map(e => Object.hasOwn(relations,e.label) ? relations[e.label] : e.label))];
    $("graph-node-detail").textContent = item ? describe([
      roles[item.role][0], item.format.label, item.detail || item.name, item.filename!==item.name ? item.filename : "", item.expanded ? tr("已展开") : "", item.location, labels.length ? labels.join(" / ") : tr("暂无关系")
    ]) : "";
    paint();
  }
  function reset() {
    epoch++; drag=null; legend.replaceChildren(); buttons.clear();
    adjusted=false; hovered=null; labelBoxes.length=0; points.clear(); edges.clear();
    scale = 1; x = 0; y = 0;
    panel.hidden = true;
    $("graph-memory-guide").textContent="";
    picker.replaceChildren();
  }
  function add(records, canExpand = true) {
    const previous = picker.value;
    function addPoint(id, version, record) {
      const key = position(id, version);
      if (!key || points.size >= 160 && !points.has(key)) return null;
      const prior = points.get(key);
      const leaf = record?.source?.path?.split(/[\\/]/).pop();
      if (prior && !record) return key;
      const direct=prior?.match || (record && !record.virtual && (record.depth===0 || record.relation==="MATCH"));
      points.set(key, {
        ...prior,
        role:record?.role || (direct ? "hit" : prior?.role || "related"),
        format:prior?.match && record?.depth!==0 && record?.relation!=="MATCH"
          ? prior.format : resultFormat(record || {nodeType:"link"}),
        detail:record?.detail || prior?.detail,
        action:record?.action || prior?.action,
        references:record?.references || prior?.references,
        answerOnly:!!record?.answerOnly,
        showTopic:record?.showTopic || prior?.showTopic,
        git:record?.git || prior?.git,
        documentPath:record?.documentPath || prior?.documentPath,
        id, version, canExpand: record?.virtual ? false : prior?.canExpand || canExpand,
        filename: leaf || prior?.filename,
        name: record?.label || record?.summary_title || (prior?.format.icon!=="link" && prior?.name) || leaf || tr("关联线索"),
        proof: record?.proof || prior?.proof,
        page: record?.source?.page || prior?.page,
        location: record?.source?.visual ? (record.source.visual.type === "video_frame"
          ? tr("视频帧 · @ 秒", (record.source.visual.timestamp_ms / 1000).toFixed(3))
          : record.source.visual.type === "transcript" ? tr("语音转写 · @ 秒", (record.source.visual.start_ms / 1000).toFixed(2))
            : ["video_subtitle", "external_subtitle"].includes(record.source.visual.type)
              ? tr("字幕 · @ 秒", (record.source.visual.start_ms / 1000).toFixed(2))
              : record.source.visual.tile ? tr("图像区域") : tr("整张图像"))
          : record?.source?.page ? (record.source.offset_basis==="office-pptx-slide-utf8-v1" ? tr("幻灯片 @",record.source.page) : tr("第 @ 页", record.source.page)) :
          record?.source?.start_line ? tr("第 @ 行", record.source.start_line) : prior?.location,
        match: !!direct,
      });
      return key;
    }
    function addEdge(left, right, label) {
      if (left && right && left !== right) edges.set(left + ">" + right + ":" + label, { from: left, to: right, label });
    }
    const first = !points.size;
    const count = points.size;
    for (const record of records) {
      const to = addPoint(record.object_id, record.source?.version, record);
      if (!to) continue;
      for (const step of record.path || []) {
        addEdge(addPoint(step.from_id || step.from, step.from_version),
          addPoint(step.to_id || step.to, step.to_version), step.relation);
      }
      if (!record.path?.length && record.depth > 0) {
        addEdge(addPoint(record.root_id, record.root_version), to, record.relation);
      }
    }
    if (!points.size) return;
    // Only exact versions already in the visible graph may be connected.
    // Check again when a later page of results adds a cited passage.
    for (const [key,item] of points) {
      for (const ref of item.references || []) {
        const target=position(ref.object_id,ref.file_version);
        if (points.has(target)) addEdge(key,target,ref.relation || tr("引用原文"));
      }
    }
    // Do not infer a relationship from a shared filename or a shared repository name.
    for (const [key,{git}] of points) {
      if (!git) continue;
      const paths = new Set((git.paths || []).filter(p=>p.length<220 && !/^\.\.?[\\/]|[\x00-\x1f]/.test(p))
        .map(p=>git.root+"\\"+p.replaceAll("/","\\").toLowerCase()));
      for (const [other,item] of points) {
        if (git.head && item.git?.root===git.root && item.git.oid===git.head) addEdge(key,other,tr("快照 HEAD"));
        if (paths.has(item.documentPath)) addEdge(key,other,tr("提交中记录的变更路径"));
      }
    }
    // A DEFINED_IN file has no text. Bind it to the highest-ranked
    // visible passage of this exact file version. Never guess from a name.
    for (const r of records) {
      if (r.kind!=="file" || r.excerpt || r.relation!=="DEFINED_IN") continue;
      const file=points.get(position(r.object_id,r.source.version));
      const hit=records.find(h=>h.source?.file_id===r.object_id && h.source.version===r.source.version && h.excerpt?.trim());
      if(!file || file.proof || !hit) continue;
      file.proof={id:hit.object_id,version:hit.source.version};
      const subject=r.summary_title || hit.summary_title;
      if(subject)file.name=subject;
      file.location=tr("文件 · ")+(points.get(position(hit.object_id,hit.source.version))?.location || tr("原文匹配"));
    }
    // Preserve positions the reader adjusted. New vertices start below the existing view.
    panel.hidden = false;
    updateLegend();
    if (first || !adjusted) layout();
    else if (points.size > count) layout(true);
    if (points.has(previous)) picker.value = previous;
    selected();
  }
  function addMemories(memories) {
    const records=[];
    for(const memory of memories){
      if(!memory.supports?.length) continue;
      // Edge IDs are local to a derived record. Resolve the supporting passage
      // from each claim to preserve its version when documents are revised.
      const claims=new Map(memory.supports.map(c=>[c.id,c]));
      const virtual=(id,label,proof,nodeType)=>({
        object_id:id,label,nodeType,role:nodeType==="claim"?"related":"memory",virtual:true,
        proof:{id:proof.evidence_id,version:proof.source.version},source:{version:1},references:[]
      });
      const root=virtual(memory.id,memory.summary,memory.supports[0].evidence,"memory");
      records.push(root);
      const vertices=new Map([[memory.id,root]]);
      for(const c of memory.supports){
        const claim=virtual(c.id,c.actor+" · "+c.effective_from,c.evidence,"claim");
        vertices.set(c.id,claim);
        records.push(claim,{object_id:c.evidence.evidence_id,source:c.evidence.source});
      }
      for(const p of memory.candidates) records.push({object_id:p.evidence_id,source:p.source});
      for(const edge of memory.edges){
        const from=vertices.get(edge.from);
        if(!from) continue;
        const proof=claims.get(edge.from)?.evidence;
        const file_version=vertices.has(edge.to)?1:proof?.evidence_id===edge.to?proof.source.version:
          memory.candidates.find(p=>p.evidence_id===edge.to)?.source.version;
        if(file_version!=null)from.references.push({object_id:edge.to,file_version,relation:edge.relation});
      }
    }
    add(records,false);
  }
  // WebView2 wheel offsets can be in device pixels at non-default DPI.
  // Client coordinates and the canvas rectangle share the CSS viewport.
  function cursor(event) {
    const box=canvas.getBoundingClientRect();
    return [(event.clientX-box.left)*canvas.clientWidth/box.width,
      (event.clientY-box.top)*canvas.clientHeight/box.height];
  }
  function hit(event) {
    const [cx,cy]=cursor(event);
    const px=(cx-x)/scale,py=(cy-y)/scale;
    const box=labelBoxes.find(b=>cx>=b.left && cx<=b.right && cy>=b.top && cy<=b.bottom);
    return [...points].reverse().find(([,a])=>Math.hypot(a.x-px,a.y-py)<Math.max(21,8/scale)) || (box && [box.key,points.get(box.key)]);
  }
  canvas.addEventListener("dblclick", event => {
    const found=hit(event);
    if(found) reveal(found[1]);
  });
  canvas.addEventListener("pointerdown", event => {
    const found = hit(event);
    drag = { startX: event.clientX, startY: event.clientY, posX: found ? found[1].x : x, posY: found ? found[1].y : y, item: found?.[1] };
    if (found) { picker.value = found[0]; selected(); }
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    if (!drag) {
      const found=hit(event);
      const item=found?.[1];
      const next=found?.[0] || null;
      if(hovered!==next){ hovered=next; paint(); }
      canvas.classList.toggle("on-node",!!item);
      canvas.title=item ? describe([roles[item.role][0],item.format.label,item.name,item.location,item.action || tr("双击定位到检索结果")]) : tr("拖动平移，滚轮缩放");
      return;
    }
    adjusted=true;
    const dx = event.clientX - drag.startX, dy = event.clientY - drag.startY;
    if (drag.item) {
      drag.item.x = drag.posX + dx / scale; drag.item.y = drag.posY + dy / scale;
    } else {
      x = drag.posX + dx; y = drag.posY + dy;
    }
    paint();
  });
  canvas.addEventListener("pointerleave",()=>{hovered=null;paint();});
  canvas.addEventListener("lostpointercapture", () => { drag = null; });
  function zoom(factor,px=canvas.clientWidth/2,py=canvas.clientHeight/2) {
    adjusted=true;
    const next=Math.max(0.06,Math.min(3.5,scale*factor));
    x=px+(x-px)*next/scale;
    y=py+(y-py)*next/scale;
    scale=next;
    paint();
  }
  canvas.addEventListener("wheel", event => { event.preventDefault(); zoom(event.deltaY > 0 ? 1/1.12 : 1.12,...cursor(event)); }, { passive: false });
  $("graph-zoom-in").addEventListener("click", () => zoom(1.2));
  $("graph-zoom-out").addEventListener("click", () => zoom(1 / 1.2));
  $("graph-reset").addEventListener("click", () => { adjusted=false; layout(); paint(); });
  picker.addEventListener("change", () => {
    const item=points.get(picker.value);
    if (item) center(item);
  });
  $("graph-open-proof").addEventListener("click", () => {
    const item = points.get(picker.value);
    if (item?.showTopic) reveal(item);
    else if (item) openProof(item.proof || item);
  });
  $("graph-expand-node").addEventListener("click", async () => {
    const key = picker.value;
    const item = points.get(key);
    if (!item || item.expanded || item.expanding || !item.canExpand) return;
    const started = epoch;
    item.expanding = true;
    selected();
    try {
      const records = await expand(item);
      if (started!==epoch || !records || !points.has(key)) return;
      add(records);
      const latest = points.get(key);
      if (latest) { latest.expanding = false; latest.expanded = true; }
    } finally {
      item.expanding = false;
      if(started===epoch) selected();
    }
  });
  let observedSize="";
  new ResizeObserver(() => {
    const size=canvas.clientWidth+"x"+canvas.clientHeight;
    if (canvas.clientWidth && observedSize!==size) {
      observedSize=size;
      if(adjusted) fit(); else layout();
    }
    paint();
  }).observe(canvas);
  function addTopics(topics,entries) {
    const records=entries.map(({row,show,role})=>({
      object_id:row.object_id,source:{version:row.file_version},virtual:true,
      nodeType:row.memory_kind==="summary"?"summary":"memory", role:"memory",
      label:row.title || row.excerpt, detail:role+" · "+(row.title || row.excerpt),
      references:row.evidence,action:tr("查看记忆"),showTopic:show
    }));
    for(const [i,topic] of topics.entries()) {
      records.push({object_id:"topic:"+i,source:{version:1},virtual:true,
        role:"topic",nodeType:"topic",label:topic.label+" · "+topic.members.length+tr(" 条记忆"),
        references:topic.members.map(r=>({object_id:r.object_id,file_version:r.file_version,relation:tr("包含记忆")})),
        showTopic:topic.show,action:tr("查看这组记忆")});
    }
    if(records.length) add(records,false);
  }
  // Session-only answer hub. Never create a memory or a guessed edge.
  function clearAnswer(){
    const previous=picker.value;
    let changed=false;
    for(const [key,v] of points) if(v.answerOnly) { points.delete(key); changed=true; }
    if(!changed) return;
    for(const [key,e] of edges) if(!points.has(e.to)||!points.has(e.from)) edges.delete(key);
    if(!points.size) return reset();
    updateLegend();
    if(points.has(previous))picker.value=previous;
    if(!adjusted)layout();
    selected();
  }
  function addAnswer(question,refs,show){
    clearAnswer();
    const records=[{object_id:"answer:current",source:{version:1},label:question,
      virtual:true,role:"answer",nodeType:"answer",action:tr("查看回答"),showTopic:show,
      answerOnly:true,detail:tr("本次回答，未存为记忆")+" · "+question,references:refs}];
    const seen=new Set();
    for (const [i,ref] of refs.entries()){
      const key=position(ref.object_id,ref.file_version);
      if(!key || points.has(key) || seen.has(key))continue;
      seen.add(key);
      records.push({object_id:ref.object_id,source:{version:ref.file_version,path:ref.file_name,page:ref.page},
        label:tr("补充引文 @",i+1),detail:ref.quote,answerOnly:true});
    }
    add(records,false);
  }
  panel.addEventListener("graph-mode", () => {
    adjusted=false; hovered=null; drag=null;
    layout(); paint();
  });
  function locate(id,version) {
    const key=position(id,version);
    const item=points.get(key);
    if (!item) return;
    picker.value=key;
    if (!panel.classList.contains("wide")) $("compact-graph").click();
    center(item);
  }
  function center(item){
    observedSize=canvas.clientWidth+"x"+canvas.clientHeight;
    hovered=null;
    const px=item.x*scale+x, py=item.y*scale+y;
    if(scale<.75 || px<28 || py<28 || px>canvas.clientWidth-28 || py>canvas.clientHeight-78){
      scale=Math.max(1,scale);
      x=canvas.clientWidth/2-item.x*scale;
      y=canvas.clientHeight/2-22-item.y*scale;
      adjusted=true;
    }
    selected();
  }
  return { reset, add, addMemories, addTopics, addAnswer, clearAnswer, locate,
    has:(id,version)=>points.has(position(id,version)) };
}

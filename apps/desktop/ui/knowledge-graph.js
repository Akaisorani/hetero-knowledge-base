import { tr } from "./language.js";
import { resultKind, resultSymbol } from "./appearance.js";

export function bindKnowledgeGraph({ $, openProof, expand }) {
  const panel = $("knowledge-graph");
  const canvas = $("graph-canvas");
  const ctx = canvas.getContext("2d");
  const picker = $("graph-node-picker");
  const points = new Map();
  const edges = new Map();
  let scale = 1, x = 0, y = 0, drag = null;
  const position = (id, version) => id && Number.isInteger(version) ? id + "@" + version : null;
  // Arrange the highest-degree record in the centre. Only actual relationships get edges.
  let adjusted = false;
  const layout = () => {
    const degree = new Map();
    for (const edge of edges.values()) for (const key of [edge.from,edge.to]) degree.set(key,(degree.get(key)||0)+1);
    const ordered = [...points].sort(([a],[b]) => (degree.get(b)||0)-(degree.get(a)||0));
    const width=canvas.clientWidth, height=canvas.clientHeight;
    const radial=ordered.length>=3 && ordered.length<=8 && degree.size;
    const columns = Math.min(ordered.length,Math.max(2,Math.floor(width / 105)));
    const rows=Math.ceil(ordered.length/columns);
    ordered.forEach(([,item], i) => {
      if(radial){
        const angle = (i-1)*2*Math.PI/(ordered.length-1)-Math.PI/2;
        item.x=width/2+(i ? Math.cos(angle)*(width/2-51) : 0);
        item.y=height/2-8+(i ? Math.sin(angle)*(height/2-45) : 0);
      }else{
        item.x=((i%columns)+0.5)*width/columns;
        item.y=(Math.floor(i/columns)+0.5)*Math.max(78,height/rows)-10;
      }
    });
  };
  function paint() {
    if (panel.hidden) return;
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
      ctx.strokeStyle = "#a8b4cf";
      ctx.lineWidth = 1.4;
      ctx.stroke();
    }
    ctx.font = "12px system-ui";
    for (const [id, item] of points) {
      const selected = picker.value === id;
      const kind = resultKind(item.name,item.git);
      const color = {code:"#8254dc",chart:"#108671",git:"#d65435",chat:"#c57a13"}[kind] || (item.match ? "#4e6af2" : "#0e9686");
      ctx.beginPath();
      ctx.arc(item.x,item.y,selected ? 19 : 15,0,Math.PI*2);
      ctx.fillStyle = selected ? "#435fe6" : "white";
      ctx.shadowBlur=selected ? 18 : 9;
      ctx.shadowColor=selected ? "#446aff66" : "#4863bf29";
      ctx.fill();
      ctx.shadowBlur=0;
      ctx.strokeStyle=selected ? "#c6d3ff" : color;
      ctx.lineWidth=selected ? 3 : 1.5;
      ctx.stroke();
      ctx.textAlign="center";
      ctx.save();
      const size = selected ? 20 : 16;
      ctx.translate(item.x-size/2,item.y-size/2);
      ctx.scale(size/24,size/24);
      ctx.strokeStyle=selected ? "white" : color;
      ctx.lineWidth=1.8;
      ctx.lineJoin=ctx.lineCap="round";
      ctx.stroke(resultSymbol(kind));
      ctx.restore();
      ctx.font="12px Microsoft YaHei UI, sans-serif";
      ctx.fillStyle="#213755";
      let label=item.name;
      if(ctx.measureText(label).width>84){
        label=label.slice(0,13);
        while(ctx.measureText(label+"…").width>84) label=label.slice(0,-1);
        label+="…";
      }
      ctx.strokeStyle="#fffffffa";
      ctx.lineWidth=4;
      ctx.strokeText(label,item.x,item.y+36);
      ctx.fillText(label,item.x,item.y+36);
    }
  }
  function selected() {
    const item = points.get(picker.value);
    $("graph-open-proof").disabled = !item;
    $("graph-open-proof").textContent = item?.showTopic ? tr("查看这组记忆") : tr("核对原文");
    $("graph-expand-node").disabled = !item || item.expanded || item.expanding || !item.canExpand;
    const labels = [...new Set([...edges.values()].filter(e => e.from === picker.value || e.to === picker.value).map(e => e.label))];
    $("graph-node-detail").textContent = item ? [
      item.name, item.expanded ? tr("已展开") : "", item.location, labels.length ? labels.join(" / ") : tr("暂无关系")
    ].filter(Boolean).join(" · ") : "";
    paint();
  }
  function reset() {
    adjusted=false; points.clear(); edges.clear();
    scale = 1; x = 0; y = 0;
    panel.hidden = true;
    picker.replaceChildren();
  }
  function add(records, canExpand = true) {
    const previous = picker.value;
    function addPoint(id, version, record) {
      const key = position(id, version);
      if (!key || points.size >= 160 && !points.has(key)) return null;
      const prior = points.get(key);
      const leaf = record?.source?.path?.split(/[\\/]/).pop();
      points.set(key, {
        ...prior,
        showTopic:record?.showTopic || prior?.showTopic,
        git:record?.git || prior?.git,
        documentPath:record?.documentPath || prior?.documentPath,
        id, version, canExpand: record?.virtual ? false : prior?.canExpand || canExpand,
        name: record?.label || leaf || prior?.name || id.split("-")[0] + " " + id.slice(-7),
        proof: record?.proof || prior?.proof,
        location: record?.source?.visual ? (record.source.visual.type === "video_frame"
          ? tr("视频帧 · @ 秒", (record.source.visual.timestamp_ms / 1000).toFixed(3))
          : record.source.visual.type === "transcript" ? tr("语音转写 · @ 秒", (record.source.visual.start_ms / 1000).toFixed(2))
            : ["video_subtitle", "external_subtitle"].includes(record.source.visual.type)
              ? tr("字幕 · @ 秒", (record.source.visual.start_ms / 1000).toFixed(2))
              : record.source.visual.tile ? tr("图像区域") : tr("整张图像"))
          : record?.source?.page ? tr("第 @ 页", record.source.page) :
          record?.source?.start_line ? tr("第 @ 行", record.source.start_line) : prior?.location,
        match: (record?.depth === 0) || prior?.match,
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
    // Preserve positions the reader adjusted. New vertices start below the existing view.
    panel.hidden = false;
    if (first || !adjusted) layout();
    else if (points.size > count) {
      const bottom = Math.max(...[...points.values()].filter(item => item.y != null).map(item => item.y));
      let i = 0;
      for (const item of points.values()) {
        if (item.x != null) continue;
        item.x = 42 + (i % 5) * 154;
        item.y = bottom + 78 + Math.floor(i++ / 5) * 78;
      }
    }
    picker.replaceChildren(...[...points].map(([key, item]) => new Option(item.name + (item.location ? " · " + item.location : ""), key)));
    if (points.has(previous)) picker.value = previous;
    selected();
  }
  function addMemories(memories) {
    const nodes = new Map();
    const links = [];
    function addProof(proof) {
      nodes.set(proof.evidence_id, { object_id: proof.evidence_id, source: proof.source, path: [], depth: 0 });
    }
    function virtual(id, label, proof) {
      nodes.set(id, { object_id: id, label, virtual: true, proof: {id: proof.evidence_id, version: proof.source.version}, source: {version: 1}, path: [] });
    }
    for (const memory of memories) {
      virtual(memory.id, memory.summary, memory.supports[0].evidence);
      for (const claim of memory.supports) {
        virtual(claim.id, `${claim.actor} · ${claim.effective_from}`, claim.evidence);
        addProof(claim.evidence);
      }
      for (const proof of memory.candidates) addProof(proof);
      links.push(...memory.edges);
    }
    for (const edge of links) {
      const from = nodes.get(edge.from), to = nodes.get(edge.to);
      if (from && to) from.path.push({from_id: edge.from, from_version: from.source.version,
        to_id: edge.to, to_version: to.source.version, relation: edge.relation});
    }
    add([...nodes.values()], false);
  }
  canvas.addEventListener("pointerdown", event => {
    const px = (event.offsetX - x) / scale, py = (event.offsetY - y) / scale;
    const found = [...points].reverse().find(([, item]) => Math.hypot(item.x - px, item.y - py) < 20);
    drag = { startX: event.clientX, startY: event.clientY, posX: found ? found[1].x : x, posY: found ? found[1].y : y, item: found?.[1] };
    if (found) { picker.value = found[0]; selected(); }
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    if (!drag) return;
    adjusted=true;
    const dx = event.clientX - drag.startX, dy = event.clientY - drag.startY;
    if (drag.item) {
      drag.item.x = drag.posX + dx / scale; drag.item.y = drag.posY + dy / scale;
    } else {
      x = drag.posX + dx; y = drag.posY + dy;
    }
    paint();
  });
  canvas.addEventListener("lostpointercapture", () => { drag = null; });
  function zoom(factor) {
    adjusted=true;
    const next=Math.max(0.35,Math.min(2.5,scale*factor));
    x=canvas.clientWidth/2+(x-canvas.clientWidth/2)*next/scale;
    y=canvas.clientHeight/2+(y-canvas.clientHeight/2)*next/scale;
    scale=next;
    paint();
  }
  canvas.addEventListener("wheel", event => { event.preventDefault(); zoom(event.deltaY > 0 ? 0.9 : 1.1); }, { passive: false });
  $("graph-zoom-in").addEventListener("click", () => zoom(1.2));
  $("graph-zoom-out").addEventListener("click", () => zoom(1 / 1.2));
  $("graph-reset").addEventListener("click", () => { adjusted=false; layout(); scale = 1; x = 0; y = 0; paint(); });
  picker.addEventListener("change", () => {
    const item=points.get(picker.value);
    if (item) {
      const px=item.x*scale+x,py=item.y*scale+y;
      if(px<20 || py<20 || px>canvas.clientWidth-20 || py>canvas.clientHeight-35){
        x=canvas.clientWidth/2-item.x*scale;
        y=canvas.clientHeight/2-item.y*scale;
        adjusted=true;
      }
    }
    selected();
  });
  $("graph-open-proof").addEventListener("click", () => {
    const item = points.get(picker.value);
    if (item?.showTopic) item.showTopic();
    else if (item) openProof(item.proof || item);
  });
  $("graph-expand-node").addEventListener("click", async () => {
    const key = picker.value;
    const item = points.get(key);
    if (!item || item.expanded || item.expanding || !item.canExpand) return;
    item.expanding = true;
    selected();
    try {
      const records = await expand(item);
      if (!records || !points.has(key)) return;
      add(records);
      const latest = points.get(key);
      if (latest) { latest.expanding = false; latest.expanded = true; }
    } finally {
      item.expanding = false;
      selected();
    }
  });
  new ResizeObserver(() => { if (!adjusted && canvas.clientWidth) layout(); paint(); }).observe(canvas);
  function addTopics(topics) {
    if (!topics.length) return;
    // One hub per cluster. Connect only to actual versioned citations already
    // visible on this graph. Opening a hub focuses its expandable tree.
    const records = topics.map((topic,index) => {
      const id = "topic:" + index;
      const path = [];
      for (const memory of topic.members) {
        for (const ref of memory.evidence || []) {
          if (!points.has(position(ref.object_id, ref.file_version))) continue;
          path.push({from_id:id,from_version:1,to_id:ref.object_id,to_version:ref.file_version,relation:tr("组内记忆引用")});
        }
      }
      return { object_id:id, label:topic.label+" · "+topic.members.length+tr(" 条记忆"), source:{version:1},
        virtual:true, showTopic:topic.show, path };
    });
    add(records, false);
  }
  return { reset, add, addMemories, addTopics };
}

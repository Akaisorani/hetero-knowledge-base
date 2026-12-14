export function bindKnowledgeGraph({ $, openProof, expand }) {
  const panel = $("knowledge-graph");
  const canvas = $("graph-canvas");
  const ctx = canvas.getContext("2d");
  const picker = $("graph-node-picker");
  const points = new Map();
  const edges = new Map();
  let scale = 1, x = 0, y = 0, drag = null;
  const position = (id, version) => id && Number.isInteger(version) ? id + "@" + version : null;
  const layout = () => {
    const columns = Math.max(1, Math.ceil(Math.sqrt(points.size * 1.7)));
    [...points.values()].forEach((item, i) => {
      item.x = 42 + (i % columns) * 154;
      item.y = 36 + Math.floor(i / columns) * 78;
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
      ctx.beginPath();
      ctx.arc(item.x, item.y, selected ? 10 : 7, 0, Math.PI * 2);
      ctx.fillStyle = selected ? "#4338ca" : item.match ? "#574bd0" : "#158079";
      ctx.fill();
      ctx.fillStyle = "#22304a";
      ctx.fillText(item.name.slice(0, 17), item.x + 13, item.y + 4);
    }
  }
  function selected() {
    const item = points.get(picker.value);
    $("graph-open-proof").disabled = !item;
    $("graph-expand-node").disabled = !item || item.expanded || item.expanding || !item.canExpand;
    const labels = [...new Set([...edges.values()].filter(e => e.from === picker.value || e.to === picker.value).map(e => e.label))];
    $("graph-node-detail").textContent = item ? [
      item.name, item.expanded ? "已展开" : "", item.location, labels.length ? labels.join(" / ") : "暂无关系"
    ].filter(Boolean).join(" · ") : "";
    paint();
  }
  function reset() {
    points.clear(); edges.clear();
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
        ...prior, id, version, canExpand: record?.virtual ? false : prior?.canExpand || canExpand,
        name: record?.label || leaf || prior?.name || id.split("-")[0] + " " + id.slice(-7),
        proof: record?.proof || prior?.proof,
        location: record?.source?.visual ? (record.source.visual.type === "video_frame"
          ? `视频帧 · ${(record.source.visual.timestamp_ms / 1000).toFixed(3)} 秒`
          : record.source.visual.type === "transcript" ? `语音转写 · ${(record.source.visual.start_ms / 1000).toFixed(2)} 秒`
            : ["video_subtitle", "external_subtitle"].includes(record.source.visual.type)
              ? `字幕 · ${(record.source.visual.start_ms / 1000).toFixed(2)} 秒`
              : record.source.visual.tile ? "图像区域" : "整张图像")
          : record?.source?.page ? `第 ${record.source.page} 页` :
          record?.source?.start_line ? `第 ${record.source.start_line} 行` : prior?.location,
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
    // Preserve positions the reader adjusted. New vertices start below the existing view.
    if (first) layout();
    else if (points.size > count) {
      const bottom = Math.max(...[...points.values()].filter(item => item.y != null).map(item => item.y));
      let i = 0;
      for (const item of points.values()) {
        if (item.x != null) continue;
        item.x = 42 + (i % 5) * 154;
        item.y = bottom + 78 + Math.floor(i++ / 5) * 78;
      }
    }
    panel.hidden = false;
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
    const found = [...points].reverse().find(([, item]) => Math.hypot(item.x - px, item.y - py) < 13);
    drag = { startX: event.clientX, startY: event.clientY, posX: found ? found[1].x : x, posY: found ? found[1].y : y, item: found?.[1] };
    if (found) { picker.value = found[0]; selected(); }
    canvas.setPointerCapture(event.pointerId);
  });
  canvas.addEventListener("pointermove", event => {
    if (!drag) return;
    const dx = event.clientX - drag.startX, dy = event.clientY - drag.startY;
    if (drag.item) {
      drag.item.x = drag.posX + dx / scale; drag.item.y = drag.posY + dy / scale;
    } else {
      x = drag.posX + dx; y = drag.posY + dy;
    }
    paint();
  });
  canvas.addEventListener("lostpointercapture", () => { drag = null; });
  function zoom(factor) { scale = Math.max(0.45, Math.min(2.5, scale * factor)); paint(); }
  canvas.addEventListener("wheel", event => { event.preventDefault(); zoom(event.deltaY > 0 ? 0.9 : 1.1); }, { passive: false });
  $("graph-zoom-in").addEventListener("click", () => zoom(1.2));
  $("graph-zoom-out").addEventListener("click", () => zoom(1 / 1.2));
  $("graph-reset").addEventListener("click", () => { layout(); scale = 1; x = 0; y = 0; paint(); });
  picker.addEventListener("change", selected);
  $("graph-open-proof").addEventListener("click", () => {
    const item = points.get(picker.value);
    if (item) openProof(item.proof || item);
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
  new ResizeObserver(paint).observe(canvas);
  return { reset, add, addMemories };
}

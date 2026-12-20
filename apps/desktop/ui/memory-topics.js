import { tr } from "./language.js";
// A topic is a navigation aid. Only the individual versioned records are citable.
const roles = { decision: tr("决策"), handoff: tr("交接"), verification: tr("验证"), preference: tr("偏好"),
  summary: tr("摘要"), procedure: tr("流程") };

export function bindMemoryTopics({ $, app, api, node, button, previewEvidence }) {
  const panel = $("memory-topics"), tree = $("memory-tree");
  let epoch = 0;
  function reset() {
    epoch++;
    tree.replaceChildren();
    panel.hidden = true;
  }

  function entry(row, workspace, request, handbook = false) {
    const item = node("article", undefined, "memory-entry");
    const meta = node("div", undefined, "memory-meta");
    meta.append(node("strong", roles[row.memory_kind] || tr("记忆")), node("span", row.title));
    const body = node("p", row.excerpt);
    const actions = node("div", undefined, "actions");
    const read = button(tr("回读记忆 · v") + row.file_version, async () => {
      read.disabled = true;
      try {
        const fresh = await api.invoke("project_memory", { workspace, objectId: row.object_id, fileVersion: row.file_version });
        if (request !== (handbook ? digestEpoch : epoch)) return;
        if (!fresh?.text) throw Error();
        body.textContent = fresh.text;
        read.textContent = tr("已核对 · v") + row.file_version;
        for (const [i, proof] of (fresh.evidence || []).entries()) {
          if (proof.object_id.includes(":")) continue;
          actions.append(button(tr("出处 ") + (i+1), () => previewEvidence(workspace, proof.object_id, proof.file_version)));
        }
      } catch {
        if (request !== (handbook ? digestEpoch : epoch)) return;
        body.textContent = tr("记忆、引用或权限已变化，请重新检索。");
        actions.replaceChildren();
      }
    });
    actions.append(read);
    if (row.match_basis === "related") actions.append(node("span", tr("关联补充"), "subtle"));
    if (!row.evidence?.length) actions.append(node("span", tr("未附原文"), "subtle"));
    item.append(meta, body, actions);
    return item;
  }

  async function search(workspace, query) {
    reset();
    const request = epoch;
    const guide=$("graph-memory-guide");
    guide.textContent=tr("正在查找相关记忆…");
    let result;
    try {
      result = await api.invoke("project_memory", { workspace, query });
    } catch {
      if (request !== epoch || workspace !== app.settings.workspace) return;
      panel.hidden = false;
      guide.textContent=tr("未能核对记忆");
      $("memory-count").textContent = tr("未能核对记忆");
      $("memory-hint").textContent = tr("请检查本机插件连接，或稍后重新检索。");
      return;
    }
    if (request !== epoch || workspace !== app.settings.workspace) return;
    guide.textContent=!result ? tr("暂无可读取的 Agent 记忆") :
      !result.citations?.length ? tr("未命中相关 Agent 记忆") : "";
    if (!result?.citations?.length) return;
    const rows = result.citations, topics = result.topics || [];
    const grouped = new Set(topics.flatMap(t => t.members));
    const entries = [];
    function addEntry(container,row) {
      const item=entry(row,workspace,request);
      container.append(item);
      const show=()=>{
        if(request!==epoch || workspace!==app.settings.workspace)return;
        if(container.tagName==="DETAILS")container.open=true;
        item.tabIndex=-1;
        item.focus({preventScroll:true});
        item.scrollIntoView({block:"center"});
      };
      entries.push({row,show,role:roles[row.memory_kind] || tr("记忆")});
      item.querySelector(".actions").append(button(tr("在图谱中显示"),
        ()=>app.graphView.locate(row.object_id,row.file_version)));
    }
    const summaries = [];
    for (const topic of topics) {
      const section = node("details", undefined, "memory-branch");
      const summary = node("summary");
      summary.append(node("strong", topic.label), node("span",
        (topic.basis === "semantic_link" ? tr("模型关联") : topic.basis === "same_evidence" ? tr("共同出处") : tr("共同关键词")) + " · " + topic.members.length + tr(" 条"), "subtle"));
      section.append(summary);
      if (topic.multiple_decisions) section.append(node("p",tr("有多条决策，请核对各自的依据和生效时间。"),"subtle"));
      const members = topic.members.map(i => rows[i]);
      for (const row of members) addEntry(section,row);
      tree.append(section);
      summaries.push({ label: topic.label, members, show() {
        if (request !== epoch) return;
        section.open = true;
        summary.focus();
        section.scrollIntoView({block:"nearest"});
      } });
    }
    rows.forEach((row, i) => {
      if (!grouped.has(i)) addEntry(tree,row);
    });
    $("memory-count").textContent = (topics.length ? topics.length + tr(" 组 · ") : "") + rows.length + tr(" 条");
    $("memory-hint").textContent = topics.length
      ? tr("按引文、关键词或模型建议归组。展开查看记忆和出处，归组不代表互相印证。")
      : tr("点击回读可核对这条记忆的当前版本。");
    panel.hidden = false;
    app.graphView?.addTopics(summaries,entries);
  }

  const toggle = $("memory-curate"), run = $("memory-curate-now"), status = $("memory-curate-status");
  const digest = $("memory-digest");
  let running = false, activeWorkspace, digestEpoch = 0;
  const key = workspace => "kb.reading.opt-in.v1:" + workspace;
  function refresh() {
    const workspace = app.settings?.workspace;
    if (activeWorkspace !== workspace) {
      activeWorkspace = workspace;
      digestEpoch++;
      digest.replaceChildren();
      digest.hidden = true;
      status.textContent = "";
    }
    toggle.checked = !!workspace && localStorage.getItem(key(workspace)) !== "no";
    run.disabled = running || !toggle.checked || !app.llm?.has_key;
    if (!running && toggle.checked && !app.llm?.has_key) status.textContent = tr("请先保存模型配置。");
    else if (!running && toggle.checked && !app.settings?.agentMaintain) status.textContent = tr("自动维护已暂停，仍可手动整理。");
    else if (!running) status.textContent = "";
  }
  toggle.onchange = () => {
    if (app.settings?.workspace) {
      if(toggle.checked) localStorage.setItem(key(app.settings.workspace), "yes");
      else localStorage.setItem(key(app.settings.workspace), "no");
    }
    refresh();
  };
  async function curate() {
    const workspace = app.settings?.workspace;
    if (!workspace || running || !app.llm?.has_key || localStorage.getItem(key(workspace)) === "no") return;
    running = true;
    run.disabled = true;
    status.textContent = tr("正在整理记忆…");
    let message;
    try {
      const result = await api.invoke("project_memory", {workspace, curate:true});
      message = !result ? tr("暂无可用记忆，请检查本机连接和知识库。") : result.processed
        ? tr("已整理 ") + result.processed + tr(" 条新记忆，新增 ") + result.groups + tr(" 组关联。") + (result.semantic_promotions ? tr(" 从较早记录中补入 ") + result.semantic_promotions + tr(" 条候选。") : result.vector_fallback ? tr(" 本批未使用语义筛选。") : "")
        : tr("暂时没有可一起整理的新记忆，未调用模型。");
    } catch {
      message = tr("本批未保存。请检查模型配置和写入权限，稍后重试。");
    } finally {
      running = false;
      refresh();
      if (workspace === app.settings?.workspace) status.textContent = message;
    }
  }
  run.onclick = curate;
  $("memory-handbook").onclick = async () => {
    const workspace = app.settings?.workspace, request = ++digestEpoch;
    digest.hidden = false;
    digest.textContent = tr("正在核对手册…");
    try {
      const result = await api.invoke("project_memory", {workspace, handbook:true});
      if (request !== digestEpoch || workspace !== app.settings?.workspace) return;
      digest.replaceChildren();
      for (const group of result?.topics || []) {
        const section = node("details", undefined, "memory-branch");
        section.append(node("summary", group.label + " · " + group.members.length + tr(" 条")));
        if (group.multiple_decisions) section.append(node("p",tr("存在多条决策，请核对适用时间。")));
        for (const index of group.members) section.append(entry(result.citations[index], workspace, request, true));
        digest.append(section);
      }
      if (!digest.childElementCount) digest.textContent = tr("尚无已核对的模型关联。可先整理一批记忆。");
      else digest.prepend(node("p", tr("近期主题 · 以下为模型挑选的原文节选，关联仅供参考。"), "subtle"));
    } catch {
      if (request === digestEpoch) digest.textContent = tr("无法核对手册，请检查知识库连接。");
    }
  };
  refresh();
  // The bridge also runs bounded maintenance on the next authorized use when
  // this desktop was asleep. Never start a timer job in the middle of a scan.
  setInterval(() => {
    const workspace = app.settings?.workspace;
    if (!workspace || app.busy || app.reading || !app.settings.agentMaintain) return;
    void api.invoke("project_memory", { workspace }).catch(() => {}).then(() => {
      if (workspace === app.settings?.workspace && app.settings.agentMaintain && !app.busy && !app.reading && !app.enrichRunning) void curate();
    });
  }, 30 * 60 * 1000);
  return { search, reset, refresh };
}

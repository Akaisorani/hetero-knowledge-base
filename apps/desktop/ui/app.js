import { bindKnowledgeGraph } from "./knowledge-graph.js";
import { bindRemote } from "./remote.js";
import { bindMcpServer } from "./mcp-server.js";
import { bindMarket } from "./market.js";
const api = window.__TAURI__?.core;
const $ = (id) => document.getElementById(id);
const storage = "hetero-kb.settings.v03";
const visiblePath = (value) => typeof value === "string" ? value.replace(/^\\\\\?\\UNC\\/i, "\\\\").replace(/^\\\\\?\\(?=[a-z]:\\)/i, "") : value;
const pathKey = (value) => visiblePath(value).replaceAll("/", "\\").replace(/[\\]+$/, "").toLowerCase();
const sourceKey = (workspace, root) => `${pathKey(workspace)}|${pathKey(root)}`;
const planRoot = $("tree");
const app = {
  settings: {}, defaults: null, page: "library", output: "plan", busy: false, sources: [], imChoices: new Map(),
  plan: null, selected: null, folded: new Set(),
  example: "demo",
  result: null, resultPage: 0, evidence: [], checked: new Set(), searchGeneration: null, searchContext: null,
  relatedSearch: null, graphView: null, searchQuery: "",
  llm: null, llmKeyFile: null,
  domainWorkspace: null,
  domainLoad: null,
  factsGeneration: null, maintenanceTimer: null, lastMaintenance: "",
  hostTab: "dsh", enrichQueue: [], enrichTimer: null, enrichRunning: false,
  maintenanceEpoch: 0, pendingSources: new Set(), hostConnection: null, sourceWorkspace: "",
};

const node = (tag, text, className) => {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
};
function button(text, handler, className = "text-button") {
  const element = node("button", text, className);
  element.type = "button";
  element.addEventListener("click", handler);
  return element;
}
function notify(message, error = false) {
  const banner = $("notice");
  banner.textContent = message;
  banner.hidden = !message;
  banner.classList.toggle("error", error);
}
function choosePage(page) {
  app.page = page;
  if (page === "llm" && app.domainWorkspace !== app.settings.workspace) void loadDomainContext();
  if (page === "plugins" && app.settings.workspace) void refreshHostConnection(true);
  if (page === "plugins") void app.refreshMcpServer?.();
  if (page === "market") void app.refreshMarket?.();
  localStorage.setItem(storage + ".page", page);
  for (const key of ["sql", "search", "library", "sources", "plugins", "market", "remote", "llm"]) $(key + "-page").hidden = key !== page;
  document.querySelectorAll(".nav-item").forEach((item) => {
    item.classList.toggle("active", item.dataset.page === page);
    if (item.dataset.page === page) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
}
function chooseOutput(output) {
  app.output = output;
  for (const key of ["plan", "raw", "results"]) $(key + "-panel").hidden = key !== output;
  document.querySelectorAll("[data-output]").forEach((item) => {
    const active = item.dataset.output === output;
    item.classList.toggle("active", active);
    item.setAttribute("aria-pressed", String(active));
  });
}
function setBusy(value, cancellable = false) {
  app.busy = value;
  document.querySelector("main").setAttribute("aria-busy", String(value));
  $("cancel").hidden = !(value && cancellable === true);
  $("sql").readOnly = value;
  for (const id of ["plan-button", "run-button", "demo-create", "refresh", "save-settings", "repair", "reembed", "ingest", "preview-source", "example", "use-workspace", "ask-button", "copy-catalog", "sql-params", "load-facts", "search-source", "retrieval-mode", "source-add", "start-workspace-move", "workspace-size", "watch-field", "watch-mode", "watch-interval"]) {
    $(id).disabled = value;
  }
  for (const id of ["workspace-field", "source-field", "ext-field"]) $(id).readOnly = value;
  document.querySelectorAll('[data-folder="workspace-field"], [data-folder="source-field"]').forEach(item => { item.disabled = value; });
  hostButtons();
  $("search-form").querySelector("button[type=submit]").disabled = value;
  $("search-repair").disabled = value;
  $("ask-button").disabled = value || !app.settings.agentQuery;
  $("im-choose").disabled = value;
  $("im-preview").disabled = value;
  $("im-reset").disabled = value;
  $("im-list").querySelectorAll("input").forEach(input => { input.disabled = value; });
  for (const field of $("llm-form").elements) field.disabled = value;
  for (const field of $("market-form").elements) field.disabled = value;
  updateDomainControls();
  for (const field of $("workspace-copy-form").elements) field.disabled = value;
  for (const id of ["remote-connect-form", "remote-pair-form", "remote-search-form", "remote-write-form", "remote-push-form"]) {
    for (const field of $(id).elements) field.disabled = value;
  }
  $("remote-reconnect").disabled = value || !$("remote-credential").value.trim();
}
async function perform(request) {
  const manifest = ["sql", "ask", "catalog"].includes(request.action) ? app.settings.engineManifest || null : null;
  try {
    return await api.invoke("perform", { request, manifest });
  } catch (error) {
    const detail = String(error);
    if (request.action === "remote" || request.action === "remote_push") {
      if (/permission_denied|unauthorized|device_revoked/i.test(detail)) throw new Error("主机拒绝了此设备的访问。请检查工作区授权，或重新配对。");
      if (/\bconflict\b/i.test(detail)) throw new Error("提交的版本或内容与已有记录冲突。请查询主机上的最新版本再提交。");
      if (/stale_evidence|evidence_unavailable/i.test(detail)) throw new Error("这条远端证据已变化或不在可读范围内，请重新检索。");
    }
    if (/source has changed; rescan/i.test(detail)) throw new Error("来源文件已经变化。请重新扫描该目录，再启用来源。");
    if (/authorized source roots must not overlap/i.test(detail)) {
      const existing = detail.match(/already registered: (.+?)\. Reuse the registered folder/s)?.[1];
      throw new Error(`所选目录与已登记来源重叠${existing ? `（${existing}）` : ""}。可以继续使用已登记来源，或在独立工作区导入所选目录。`);
    }
    if (/finish pending index repair/i.test(detail)) throw new Error("本地有尚未完成的索引任务。请点击「重试 / 修复」，完成后再试。");
    if (request.action === "index_agent" && String(error) === "查询已取消。") {
      clearFacts();
      throw new Error("索引 Agent 已取消。可读取当前代际的记录，或重新执行任务。");
    }
    throw error;
  }
}
async function task(label, callable, cancellable = false) {
  if (app.busy) return;
  setBusy(true, cancellable);
  notify(label);
  try {
    await callable();
  } catch (error) {
    const text = String(error);
    notify(/knowledge workspace does not exist|no (active|published) (index|generation)/i.test(text) ?
      "当前知识库还没有可查询的索引。请在「索引管理」选择来源目录并点「扫描并索引」，或从 SQL 编辑器载入预置示例。" :
      text, true);
  } finally {
    setBusy(false);
  }
}
const hideEmpty = (parent, text) => parent.replaceChildren(node("p", text, "empty"));

function engineTag(name, action) {
  const tag = action ? button(name, action, "engine") : node("span", name, "engine");
  tag.dataset.engine = name;
  return tag;
}
function traverse(root, visit, ancestors = []) {
  visit(root, ancestors);
  for (const child of root.children) traverse(child, visit, [...ancestors, root.id]);
}
function findNode(id) {
  let found;
  if (app.plan) traverse(app.plan.root, (item) => { if (item.id === id) found = item; });
  return found;
}
function focusEngine(engine) {
  let target;
  traverse(app.plan.root, (item, ancestors) => {
    if (!target && item.engines.includes(engine)) target = { item, ancestors };
  });
  if (!target) return;
  target.ancestors.forEach((id) => app.folded.delete(id));
  app.selected = target.item.id;
  renderTree();
  const selected = planRoot.querySelector(".node-row.selected .node-select");
  if (selected) {
    selected.focus({ preventScroll: true });
    const viewport = planRoot.getBoundingClientRect();
    const targetBox = selected.getBoundingClientRect();
    planRoot.scrollBy({
      top: targetBox.bottom > viewport.bottom - 10 ? targetBox.bottom - viewport.bottom + 12 :
        Math.min(0, targetBox.top - viewport.top - 10),
      left: targetBox.right > viewport.right - 10 ? targetBox.right - viewport.right + 12 :
        Math.min(0, targetBox.left - viewport.left - 10),
    });
  }
}
function renderInspector(item) {
  const inspector = $("inspector");
  if (!item) {
    inspector.replaceChildren(node("div", "算子详情", "caption"), node("p", "选择计划节点", "empty"));
    return;
  }
  const engines = node("div", undefined, "engines");
  item.engines.forEach((engine) => engines.append(engineTag(engine)));
  const schema = node("ul", undefined, "columns");
  for (const column of item.columns) {
    const row = node("li");
    row.append(node("strong", column.name), node("span", column.data_type + (column.nullable ? " · NULL" : "")));
    schema.append(row);
  }
  const stats = app.result?.operator_metrics?.[item.id];
  const metrics = node("dl", undefined, "operator-metrics");
  if (stats && stats.operator === item.operator && stats.detail === item.detail) {
    metrics.dataset.nodeId = item.id;
    for (const [key, label] of [["batches", "输出批次数"], ["input_rows", "输入行数"], ["parameter_sets", "参数组数"], ["output_rows", "输出行数"]]) {
      if (stats[key] == null) continue;
      metrics.append(node("dt", label));
      const value = node("dd", String(stats[key]));
      value.dataset.counter = key;
      metrics.append(value);
    }
  }
  inspector.replaceChildren(
    node("div", "算子详情", "caption"),
    node("h3", item.operator),
    engines,
    node("div", `节点 ${item.id} · ${item.partitions} 个分区 · ${item.children.length} 个输入`, "subtle"),
    node("div", "执行参数与输入来源", "detail-label"),
    node("pre", item.detail, "detail-box"),
    ...(metrics.childElementCount ? [node("div", "本次执行统计", "detail-label"), metrics] : []),
    node("div", `输出字段（${item.columns.length}）`, "detail-label"),
    schema,
  );
}
function renderTree() {
  $("expand").disabled = !app.plan;
  $("collapse").disabled = !app.plan;
  $("copy-explain").disabled = !app.plan;
  const summary = $("plan-summary");
  if (!app.plan) {
    summary.textContent = "尚未生成";
    hideEmpty(planRoot, "点击「生成计划」查看执行路径。");
    $("engines").replaceChildren();
    $("explain-text").textContent = "";
    renderInspector();
    return;
  }
  const engineNames = new Set();
  traverse(app.plan.root, (item) => item.engines.forEach((engine) => engineNames.add(engine)));
  summary.textContent = `${app.plan.node_count} 个算子 · ${engineNames.size} 个引擎`;
  $("engines").replaceChildren(...Array.from(engineNames).map((engine) => engineTag(engine, () => focusEngine(engine))));
  $("explain-text").textContent = app.plan[$("raw-kind").value];
  const tree = node("ul", undefined, "tree");
  const selected = findNode(app.selected);
  const branch = (item) => {
    const li = node("li", undefined, "branch");
    const row = node("div", undefined, "node-row" + (item.id === app.selected ? " selected" : ""));
    const isOpen = !app.folded.has(item.id);
    const childrenId = `children-${item.id.replaceAll(".", "-")}`;
    if (item.children.length) {
      const toggle = button(isOpen ? "▾" : "▸", () => {
        if (isOpen) app.folded.add(item.id);
        else app.folded.delete(item.id);
        renderTree();
        document.getElementById(`toggle-${childrenId}`)?.focus();
      }, "node-toggle");
      toggle.id = `toggle-${childrenId}`;
      toggle.setAttribute("aria-expanded", String(isOpen));
      toggle.setAttribute("aria-label", `${isOpen ? "折叠" : "展开"} ${item.operator}`);
      toggle.setAttribute("aria-controls", childrenId);
      row.append(toggle);
    } else {
      row.append(node("span", "", "node-spacer"));
    }
    const select = button("", () => {
      app.selected = item.id;
      renderTree();
      document.getElementById(`select-${childrenId}`)?.focus();
    }, "node-select");
    select.id = `select-${childrenId}`;
    select.setAttribute("aria-pressed", String(item.id === app.selected));
    select.append(node("strong", item.operator));
    item.engines.forEach((engine) => select.append(engineTag(engine)));
    row.append(select);
    li.append(row);
    if (item.children.length) {
      const children = node("ul");
      children.id = childrenId;
      children.hidden = !isOpen;
      if (isOpen) children.append(...item.children.map(branch));
      li.append(children);
    }
    return li;
  };
  tree.append(branch(app.plan.root));
  planRoot.replaceChildren(tree);
  renderInspector(selected);
}
function installPlan(plan) {
  app.plan = plan;
  app.folded.clear();
  app.selected = plan.root.id;
  renderTree();
}
function sampleSql(kind) {
  return {
    demo: app.defaults.demo_sql,
    hybrid: app.defaults.hybrid_sql,
    multimodal: app.defaults.multimodal_sql,
    knowledge: "SELECT path, score, relation, depth, excerpt\nFROM knowledge_evidence('SQL Server', 3, 2, 12)\nORDER BY score DESC",
  }[kind]?.trim();
}
function usesExampleKnowledge() {
  return ["knowledge", "hybrid", "multimodal"].includes(app.example);
}
function selectExample(kind) {
  app.example = kind;
  if (kind) {
    $("sql").value = sampleSql(kind);
    $("sql-params").value = "";
  }
  clearQueryOutput();
  showQueryTarget();
}
function clearQueryOutput() {
  app.plan = null;
  app.result = null;
  renderTree();
  renderResults();
}
function showQueryTarget() {
  const usesSample = usesExampleKnowledge();
  const text = usesSample ? "目标：示例知识库" : app.example === "demo" ? "目标：银行合成数据" : "目标：我的工作区";
  $("query-target").textContent = text;
  $("query-target").title = usesSample ? app.defaults.example_workspace :
    app.example === "demo" ? app.settings.fraud : app.settings.workspace;
  $("demo-create").hidden = !app.example;
  $("use-workspace").hidden = !app.example;
}
async function prepareExample() {
  if (["demo", "hybrid", "multimodal"].includes(app.example)) {
    if (!app.settings.fraud) throw new Error("请在索引管理中填写银行合成数据目录。");
    await perform({ action: "init_demo", fraud: app.settings.fraud });
  }
  if (usesExampleKnowledge()) {
    const model = await prepareModel(null, app.settings.model, true);
    await perform({ action: "init_knowledge_example", model });
  }
}
function queryWorkspace() {
  return usesExampleKnowledge() ? app.defaults.example_workspace : app.settings.workspace;
}
function sqlParams() {
  const params = JSON.parse($("sql-params").value.trim() || "[]");
  if (!Array.isArray(params)) throw new Error("SQL 参数必须是 JSON 数组。");
  return params;
}
function sqlRequest(sql, plan, params) {
  return {
    action: "sql", sql, plan, params,
    workspace: queryWorkspace(),
    fraud: app.settings.fraud || null,
    timeout: 90000,
  };
}
function planQuery() {
  const sql = $("sql").value.trim();
  if (!sql) return notify("请先输入 SQL。", true);
  return task("正在生成物理计划…", async () => {
    clearQueryOutput();
    const params = sqlParams();
    installPlan(await perform(sqlRequest(sql, true, params)));
    chooseOutput("plan");
    notify("");
  }, true);
}
function runQuery() {
  const sql = $("sql").value.trim();
  if (!sql) return notify("请先输入 SQL。", true);
  return task("正在运行查询…", async () => {
    clearQueryOutput();
    const params = sqlParams();
    if (usesExampleKnowledge() || (app.example === "demo" && sql === sampleSql("demo"))) {
      setBusy(true);
      notify("正在准备示例数据，首次构建向量索引可能需要一些时间…");
      await prepareExample();
      setBusy(true, true);
      notify("正在运行查询…");
    }
    const request = sqlRequest(sql, false, params);
    app.result = await perform(request);
    app.resultWorkspace = request.workspace;
    app.resultPage = 0;
    installPlan(app.result.executed_plan);
    renderResults();
    chooseOutput("results");
    notify("");
  }, true);
}
function askQuery(event) {
  event.preventDefault();
  if (!app.settings.agentQuery) return;
  const question = $("agent-question").value.trim();
  if (!question) return;
  if (app.llm && !app.llm.has_key) {
    choosePage("llm");
    notify("请先在这里填写或导入 API Key，然后保存配置。", true);
    return;
  }
  task("正在生成并校验查询…", async () => {
    clearQueryOutput();
    if (app.example) {
      setBusy(true);
      await prepareExample();
      setBusy(true, true);
    }
    const workspace = queryWorkspace();
    const result = await perform({ action: "ask", question, workspace,
      fraud: app.settings.fraud || null });
    if (result.status === "cannot_answer") return notify(result.reason, true);
    $("sql").value = result.sql;
    $("sql-params").value = JSON.stringify(result.params);
    app.result = result.result;
    app.resultWorkspace = workspace;
    app.resultPage = 0;
    installPlan(app.result.executed_plan || result.plan);
    renderResults();
    chooseOutput("results");
    notify("");
  }, true);
}
function renderResults() {
  const parent = $("results");
  if (!app.result) return hideEmpty(parent, "查询结果会显示在这里。");
  const { rows, columns, elapsed_ms, fraud, multimodal } = app.result;
  const size = 50;
  const pages = Math.max(1, Math.ceil(rows.length / size));
  const table = node("table");
  const head = node("thead");
  const heading = node("tr");
  columns.forEach((key) => {
    const th = node("th", key);
    th.scope = "col";
    heading.append(th);
  });
  const canPreview = columns.includes("object_id") && columns.includes("file_version");
  if (canPreview) heading.append(node("th", "出处"));
  head.append(heading);
  const body = node("tbody");
  for (const row of rows.slice(app.resultPage * size, (app.resultPage + 1) * size)) {
    const line = node("tr");
    columns.forEach((column) => {
      const value = row[column];
      line.append(node("td", value == null ? "NULL" : typeof value === "object" ? JSON.stringify(value) : String(value)));
    });
    if (canPreview) {
      const cell = node("td");
      if (row.object_id && Number.isSafeInteger(Number(row.file_version)) && Number(row.file_version) > 0) {
        cell.append(button("核对原文", () => previewEvidence(app.resultWorkspace, row.object_id, Number(row.file_version))));
      }
      line.append(cell);
    }
    body.append(line);
  }
  table.append(head, body);
  const tableContainer = node("div", undefined, "result-table");
  tableContainer.append(table);
  const footer = node("div", undefined, "result-footer");
  const calls = multimodal && ["vector", "graph", "lookup"].map((kind) => multimodal[kind].native_calls);
  const batchInfo = calls?.some(Boolean) ? ` · 原生请求 ${calls[0]} 向量 / ${calls[1]} 图 / ${calls[2]} 回查` :
    fraud?.candidate_batches ? ` · ${fraud.candidate_batches} 批 · ${fraud.graph_calls} 次图查询` : "";
  const relation = multimodal?.relational;
  const relationInfo = relation?.native_requests ? ` · 关系源 ${relation.native_requests} 次请求 / ${relation.output_rows} 行` : "";
  footer.append(node("span", `${rows.length.toLocaleString()} 行 · ${elapsed_ms.toFixed(1)} ms${batchInfo}${relationInfo}`, "subtle"));
  const pagesBox = node("div", undefined, "actions");
  const prev = button("上一页", () => { app.resultPage--; renderResults(); });
  const next = button("下一页", () => { app.resultPage++; renderResults(); });
  prev.disabled = app.resultPage === 0;
  next.disabled = app.resultPage + 1 >= pages;
  pagesBox.append(prev, node("span", `${app.resultPage + 1} / ${pages}`, "subtle"), next);
  footer.append(pagesBox);
  parent.replaceChildren(tableContainer, footer);
}

const fields = {
  engineManifest: "manifest-field",
  workspace: "workspace-field", source: "source-field", fraud: "fraud-field",
  model: "model-field", extensions: "ext-field", watch: "watch-field", testModel: "test-model",
  watchMode: "watch-mode", watchInterval: "watch-interval",
};

function llmDraft() {
  return {
    protocol: $("llm-protocol").value,
    api_url: $("llm-url").value.trim(),
    model: $("llm-model").value.trim(),
    api_key: $("llm-key").value.trim() || null,
    key_file: app.llmKeyFile,
  };
}

function updateLlmForm() {
  const draft = llmDraft();
  const dirty = draft.api_key || draft.key_file || (app.llm &&
    ["protocol", "api_url", "model"].some((field) => draft[field] !== app.llm[field]));
  const enterprise = app.llm?.key_source === "enterprise";
  const state = enterprise ? (app.llm.signed_in ? "企业模型已登录" : "企业模型待登录") :
    app.llm?.has_key ? "已配置" : "未配置 API Key";
  $("llm-enterprise-note").hidden = !enterprise;
  $("llm-state").textContent = dirty ? `${state} · 有未保存的修改` : state;
  $("llm-endpoint").textContent = !dirty && app.llm?.endpoint ? `请求端点 ${app.llm.endpoint}` : "可填写服务的 Base URL 或完整端点。";
  $("llm-key").placeholder = app.llm?.key_source === "stored" ? "已保存 · 留空保留当前密钥" : "粘贴 API Key";
  $("llm-key-note").textContent = draft.key_file ? `待导入 ${draft.key_file.split(/[\\/]/).pop()}` :
    app.llm?.key_source === "environment" ? "当前使用环境变量中的 API Key。" : "密钥保存在当前 Windows 用户的凭据管理器。";
  $("llm-cancel-import").hidden = !draft.key_file;
  $("agent-open-settings").textContent = app.llm?.has_key ? "修改模型配置" : "配置模型";
}

function showLlmConfig(profile) {
  app.llm = profile;
  app.llmKeyFile = null;
  $("llm-protocol").value = profile.protocol;
  $("llm-url").value = profile.api_url;
  $("llm-model").value = profile.model;
  $("llm-key").value = "";
  scheduleEnrichment();
  updateLlmForm();
}

function llmFeedback(text) {
  $("llm-feedback").textContent = text;
  $("llm-feedback").hidden = !text;
}

function configureLlm(mode) {
  if (!$("llm-form").reportValidity()) return;
  const draft = llmDraft();
  llmFeedback("");
  task(mode === "save" ? "正在保存模型配置…" : "正在测试模型连接…", async () => {
    const result = await perform({ action: "llm_config", mode, ...draft });
    if (mode === "save") {
      showLlmConfig(result);
      llmFeedback("配置已保存。自然语言查询会立即使用此配置。");
    } else {
      llmFeedback(`连接成功 · ${result.model} · ${result.endpoint}`);
    }
    notify("");
  });
}

function updateDomainControls() {
  const disabled = app.busy || app.domainWorkspace !== app.settings.workspace;
  for (const field of $("domain-form").elements) field.disabled = disabled;
}

async function loadDomainContext() {
  const workspace = app.settings.workspace;
  if (app.domainLoad?.workspace === workspace) return;
  const load = { workspace };
  app.domainLoad = load;
  app.domainWorkspace = null;
  $("domain-workspace").textContent = visiblePath(workspace);
  $("domain-text").value = "";
  $("domain-text").setCustomValidity("");
  $("domain-status").textContent = "正在读取领域知识…";
  updateDomainControls();
  try {
    const profile = await afterPreviousTask(() => perform({ action: "agent_context", workspace }));
    if (app.domainLoad !== load || workspace !== app.settings.workspace) return;
    app.domainWorkspace = workspace;
    $("domain-text").value = profile.text;
    $("domain-status").textContent = "";
  } catch (error) {
    if (app.domainLoad === load && workspace === app.settings.workspace) $("domain-status").textContent = String(error);
  } finally {
    if (app.domainLoad === load) {
      app.domainLoad = null;
      updateDomainControls();
    }
  }
}
function showSettings() {
  for (const [key, id] of Object.entries(fields)) {
    const input = $(id);
    if (input.type === "checkbox") input.checked = !!app.settings[key];
    else input.value = app.settings[key] || "";
  }
  app.sourceWorkspace = pathKey(app.settings.workspace);
  showMonitoringSettings();
  $("workspace-short").textContent = app.settings.workspace.replace(/[\\/]$/, "").split(/[\\/]/).pop() || app.settings.workspace;
  $("workspace-short").title = app.settings.workspace;
  $("agent-query").checked = app.settings.agentQuery;
  $("agent-question").disabled = !app.settings.agentQuery;
  $("agent-maintain").checked = app.settings.agentMaintain;
}
function showMonitoringSettings() {
  $("watch-field").checked = Boolean(app.settings.watch);
  $("watch-mode").value = app.settings.watchMode;
  $("watch-interval").value = app.settings.watchInterval;
  $("watch-options").hidden = !app.settings.watch;
  $("watch-interval-row").hidden = app.settings.watchMode === "events";
}
function discardForeignSource() {
  const workspace = pathKey($("workspace-field").value.trim());
  if (workspace === app.sourceWorkspace) return;
  $("source-field").value = "";
  $("ext-field").value = "";
  $("source-preview").replaceChildren();
  resetConversationSelection();
  app.sourceWorkspace = workspace;
}
function saveSettings() {
  discardForeignSource();
  const next = {};
  for (const [key, id] of Object.entries(fields)) {
    const input = $(id);
    next[key] = input.type === "checkbox" ? input.checked : input.value.trim();
  }
  next.model = visiblePath(next.model);
  next.agentQuery = app.settings.agentQuery;
  next.agentMaintain = app.settings.agentMaintain;
  next.sourceProfiles = app.settings.sourceProfiles || {};
  if (!next.workspace) throw new Error("请填写知识库工作区。");
  if (next.watch && next.watchMode !== "events" && !next.source) {
    if (pathKey(next.workspace) === pathKey(app.settings.workspace)) throw new Error("定时维护需要选择一个已登记的来源目录。");
    next.watch = false;
  }
  if (next.model && next.testModel) throw new Error("请选择本地 E5 或测试向量中的一种。");
  const scopeChanged = ["workspace", "source", "extensions", "model", "testModel"].some(key => next[key] !== app.settings[key]);
  const scheduleChanged = scopeChanged || ["watch", "watchMode", "watchInterval"].some(key => next[key] !== app.settings[key]);
  const workspaceChanged = pathKey(next.workspace) !== pathKey(app.settings.workspace);
  if (workspaceChanged) {
    app.publishedWorkspace = null;
    app.pendingSources.clear();
    void api.invoke("cancel_enrichment").catch(() => {});
    $("workspace-size-output").textContent = "";
    clearFacts();
    renderSources([]);
    hideEmpty($("index-status"), "点击刷新状态查看当前工作区。");
  }
  if (next.workspace !== app.settings.workspace || next.fraud !== app.settings.fraud || next.engineManifest !== app.settings.engineManifest) {
    clearWorkspaceOutput();
  }
  app.settings = next;
  localStorage.setItem(storage, JSON.stringify(next));
  showSettings();
  showQueryTarget();
  if (workspaceChanged) { void refreshHostConnection(); scheduleEnrichment(); }
  if (scheduleChanged) {
    app.lastMaintenance = "";
    scheduleMaintenance();
  }
}
function statusCard(reply) {
  app.publishedWorkspace = reply.active_generation == null ? null : app.settings.workspace;
  if (app.factsGeneration !== null && app.factsGeneration !== reply.active_generation) clearFacts();
  const list = node("dl", undefined, "status-list");
  const jobs = Object.entries(reply.jobs || {}).map(([state, count]) => `${state} ${count}`).join(" · ");
  for (const [name, value] of [
    ["发布代际", reply.active_generation ?? "—"], ["文件", reply.files], ["知识对象", reply.objects],
    ["模型", reply.model], ["向量维度", reply.dimensions], ["任务", jobs || "—"],
  ]) {
    list.append(node("dt", name), node("dd", value));
  }
  if (reply.vector_build) {
    list.append(node("dt", "本代向量"), node("dd", `新编码 ${reply.vector_build.encoded} · 复用 ${reply.vector_build.reused}`));
  }
  $("index-status").replaceChildren(list);
}
async function refreshStatus() {
  const workspace = app.settings.workspace;
  const status = await perform({ action: "status", workspace });
  statusCard(status);
  renderSources((await perform({ action: "sources", workspace })).sources);
  return status;
}
const skipReasons = {
  excluded: "规则排除", unsupported: "格式不支持", filtered: "类型未选中", oversized: "超出大小限制",
  invalid_text: "文本解码失败", office_failed: "Office 解析失败", pdf_failed: "PDF 解析失败", pdf_empty_pages: "无可提取文字的 PDF 页",
};
function skipSummary(report) {
  return Object.entries(skipReasons).filter(([key]) => report[key] > 0)
    .map(([key, reason]) => reason + " " + report[key]).join(" · ");
}
async function previewSource(duringIndex = false, root = $("source-field").value.trim(), extensions = $("ext-field").value.trim()) {
  if (!root) throw new Error("请先选择来源目录。");
  const data = await perform({ action: "preview", root, extensions: extensions || null });
  const types = Object.entries(data.extensions).map(([key, value]) => key + " " + value).join(" · ");
  const panel = $("source-preview");
  panel.replaceChildren(node("strong", `可导入 ${data.selected_files} 个文件 · ${data.selected_bytes.toLocaleString()} 字节`));
  if (app.imChoices.size) panel.append(node("p", "此处统计整个来源目录，实际导入会按所选会话及其附件进一步筛选。", "subtle"));
  if (types) panel.append(node("p", types));
  if (skipSummary(data)) panel.append(node("p", skipSummary(data), "subtle"));
  if (data.over_byte_budget) {
    const message = `可导入文件总大小超过单次上限 ${data.max_total_bytes / (1024 * 1024)} MiB。请选择子文件夹或限定文件类型。`;
    panel.append(node("p", message));
    if (duringIndex) throw new Error(message);
  }
  if (!duringIndex) notify("预览完成。");
}
function resetConversationSelection() {
  app.imChoices.clear();
  $("im-list").replaceChildren();
  $("im-file").value = "";
  $("im-count").textContent = "";
  $("im-reset").hidden = true;
}
async function previewConversations() {
  const file = $("im-file").value.trim();
  if (!file) throw new Error("请选择聊天导出的 JSON 或 JSONL 文件。");
  const data = await perform({ action: "im_preview", file });
  if (!$("source-field").value.trim()) $("source-field").value = file.match(/^(.*[\\/])[^\\/]+$/)?.[1] || "";
  for (const room of data.conversations) {
    if (app.imChoices.has(room.selection_id)) continue;
    const checkbox = node("input");
    checkbox.type = "checkbox";
    app.imChoices.set(room.selection_id, checkbox);
    const row = node("label", undefined, "check");
    const type = {group: "群聊", direct: "私聊", private: "私聊", temporary: "临时会话", channel: "频道"}[room.kind] || room.kind || "会话";
    const identity = [room.provider, room.tenant_id, room.account_id, room.conv_id].filter(Boolean).join(" / ");
    const counts = [];
    if (room.base_messages || !room.event_count) counts.push(`${room.base_messages} 条消息`);
    if (room.event_count) counts.push(`${room.event_count} 条事件`);
    row.append(checkbox, node("span", `${room.title || room.conv_id} · ${type} · ${counts.join(" · ")} · ${identity}`));
    $("im-list").append(row);
    checkbox.addEventListener("change", showConversationCount);
  }
  $("im-reset").hidden = !app.imChoices.size;
  showConversationCount();
  notify(data.conversations.length ? "会话已列出，请勾选本次来源范围。" : "该文件未列出可选择的会话。");
}
function selectedConversations() {
  return [...app.imChoices].filter(([, check]) => check.checked).map(([id]) => id);
}
function showConversationCount() {
  $("im-count").textContent = `已选择 ${selectedConversations().length} / ${app.imChoices.size} 个会话`;
}
function renderSources(sources) {
  app.sources = sources;
  const scope = $("search-source");
  const previous = scope.value;
  scope.replaceChildren(new Option("全部已启用来源", ""));
  const list = $("source-list");
  list.replaceChildren();
  for (const source of sources) {
    if (source.enabled) scope.add(new Option(source.root, source.source_id));
    const row = node("div", undefined, "source-row");
    const details = node("div");
    details.append(node("strong", source.root), node("p", source.enabled ? "已启用" : "已停用", "subtle"));
    if (source.scan_state) {
      const states = { idle: "尚无扫描记录", scanning: "扫描中", building: "索引构建中", interrupted: "扫描中断", failed: "扫描失败", succeeded: "扫描完成" };
      const entries = [states[source.scan_state] || source.scan_state,
        source.last_success_utc && "最近成功 " + source.last_success_utc, source.pending_jobs > 0 && "待处理 " + source.pending_jobs,
        source.retryable_failures > 0 && "可重试 " + source.retryable_failures];
      details.append(node("p", entries.filter(Boolean).join(" · "), "subtle"));
      if (source.last_error) details.append(node("p", source.last_error, "subtle"));
    }
    const actions = node("div", undefined, "actions");
    actions.append(button("选择扫描", () => selectSourceForScan(source.root)));
    if (source.enabled) actions.append(button("查看 SQL 计划", () => {
      if (app.busy) return;
      selectExample(null);
      $("sql").value = "SELECT object_id, file_version, path, excerpt\nFROM knowledge.objects\nWHERE source_id = $1 AND kind IN ('chunk', 'message')\nLIMIT 20";
      $("sql-params").value = JSON.stringify([source.source_id]);
      choosePage("sql");
      planQuery();
    }));
    if (source.retryable_failures > 0 || source.scan_state === "interrupted") actions.append(button("准备重扫", () => {
      selectSourceForScan(source.root);
    }));
    actions.append(button(source.enabled ? "停用" : "启用", () => changeSource(source, false), "secondary"),
      button("移除索引", () => {
        if (app.busy) return;
        const dialog = $("remove-dialog");
        $("remove-scope").textContent = `工作区：${app.settings.workspace}\n来源：${source.root}\n将移除该来源的文件索引、关系与检索证据。来源目录和文件会保留。`;
        dialog.returnValue = "";
        dialog.onclose = () => { if (dialog.returnValue === "remove") changeSource(source, true); };
        dialog.showModal();
      }));
    row.append(details, actions);
    list.append(row);
  }
  if (!sources.length) list.append(node("p", "导入后可在这里查看、停用或移除来源。", "subtle"));
  scope.value = sources.some(s => s.enabled && s.source_id === previous) ? previous : "";
  updateSearchScope();
  $("library-title").textContent = sources.length ? "索引管理" : "导入第一份资料";
  $("library-intro").textContent = sources.length ? "管理已登记来源，或选择其他目录加入知识库。" : "选择来源目录，预览可导入的文件，再建立本地索引。";
}
function selectSourceForScan(root) {
  const previous = pathKey(root) === pathKey(app.settings.source || "") ? app.settings.extensions : "";
  const saved = app.settings.sourceProfiles?.[sourceKey($("workspace-field").value.trim(), root)];
  $("source-field").value = root;
  $("source-field").dispatchEvent(new Event("input"));
  $("ext-field").value = saved ?? previous ?? "";
  $("scan-progress").hidden = true;
}
async function chooseScanSource() {
  if (app.busy) return;
  setBusy(true);
  let selected = false;
  try {
    const path = await api.invoke("choose_folder");
    if (path) { selectSourceForScan(visiblePath(path)); selected = true; }
  } catch (error) { notify(String(error), true); }
  finally { setBusy(false); }
  if (selected) $("ingest").focus();
}
function updateSearchScope() {
  const scoped = Boolean($("search-source").value);
  $("search-range").disabled = scoped;
  $("search-range").title = scoped ? "按单一来源仅检索直接命中。" : "";
}
function clearWorkspaceOutput() {
  app.evidence = [];
  app.searchContext = null;
  app.checked.clear();
  setRelatedSearch();
  app.graphView?.reset();
  $("evidence-generation").textContent = "";
  $("copy-context").disabled = true;
  $("search-repair").hidden = true;
  hideEmpty($("evidence"), "输入问题，搜索当前工作区。");
  clearQueryOutput();
  clearFacts();
}
function changeSource(source, remove) {
  task("正在更新来源索引…", async () => {
    const workspace = app.settings.workspace;
    if (source.enabled) await api.invoke("cancel_enrichment");
    const request = remove ? { action: "source_remove" } : { action: "source_set", enabled: !source.enabled };
    await perform({ ...request, workspace, source_id: source.source_id });
    const normalPath = value => value.replaceAll("/", "\\").replace(/[\\]+$/, "").toLowerCase();
    if ((remove || source.enabled) && normalPath(app.settings.source) === normalPath(source.root)) {
      if (app.settings.watchMode !== "events") app.settings.watch = false;
      if (remove) {
        app.settings.source = "";
        app.settings.extensions = "";
        if (pathKey($("workspace-field").value.trim()) === pathKey(workspace) &&
            pathKey($("source-field").value.trim()) === pathKey(source.root)) {
          selectSourceForScan("");
        }
      }
      localStorage.setItem(storage, JSON.stringify(app.settings));
      showMonitoringSettings();
      scheduleMaintenance();
    }
    clearWorkspaceOutput();
    await refreshStatus();
    if (!remove && !source.enabled) enqueueEnrichment(workspace, source.root);
    notify(remove ? "已移除该来源的索引，原件仍在来源目录。" : source.enabled ? "已停用来源。" : "已启用来源。");
  });
}
async function index(showStage = null, conversations = null) {
  const config = app.settings;
  if (!config.source) throw new Error("请先选择来源目录。");
  if (showStage) await previewSource(true, config.source, config.extensions);
  showStage?.("正在准备语义索引模型，首次使用在线包时会下载 E5…");
  const model = config.testModel ? null : await prepareModel(config.workspace, config.model, true);
  showStage?.("正在解析资料并构建索引…");
  const report = await perform({
    action: "ingest", workspace: config.workspace, root: config.source,
    extensions: config.extensions || null, model, test_model: config.testModel,
    im_conversations: conversations,
  });
  showStage?.(`已完成扫描，正在核对第 ${report.generation} 代和来源状态…`);
  await refreshStatus();
  const registered = app.sources.find(source => source.source_id === report.source_id);
  enqueueEnrichment(config.workspace, registered?.root || config.source);
  void refreshHostConnection(true);
  app.settings.sourceProfiles ||= {};
  app.settings.sourceProfiles[sourceKey(config.workspace, registered?.root || config.source)] = config.extensions;
  localStorage.setItem(storage, JSON.stringify(app.settings));
  const { added, updated, moved, deleted, unchanged } = report.scan;
  const warnings = report.scan.warnings ?? [];
  const summary = `新增 ${added} · 更新 ${updated} · 移动 ${moved} · 删除 ${deleted} · 未变化 ${unchanged}`;
  const details = [summary, skipSummary(report.scan)].filter(Boolean).join("\n");
  notify(`已扫描：${registered?.root || config.source}\n${details}` +
    (warnings.length ? "\n" + warnings.slice(0, 4).join("\n") : ""));
  return summary;
}

async function prepareModel(workspace, model, forIndex = false) {
  const result = await perform({ action: "model_prepare", workspace, model: model || null, for_index: forIndex });
  return result.directory;
}

const enrichmentKey = storage + ".enrichment";
function saveEnrichment() {
  localStorage.setItem(enrichmentKey, JSON.stringify(app.enrichQueue));
}
function enqueueEnrichment(workspace, root) {
  if (!app.settings.agentMaintain) return;
  app.enrichQueue = app.enrichQueue.filter(job => pathKey(job.workspace) !== pathKey(workspace) || pathKey(job.root) !== pathKey(root));
  app.enrichQueue.push({ workspace, root });
  saveEnrichment();
  scheduleEnrichment();
}
function scheduleEnrichment(delay = 8000) {
  clearTimeout(app.enrichTimer);
  const status = $("agent-maintain-status");
  const jobs = app.enrichQueue.filter(item => pathKey(item.workspace) === pathKey(app.settings.workspace));
  const job = jobs.find(item => !item.retryAt || item.retryAt <= Date.now());
  if (!app.settings.agentMaintain || !app.llm?.has_key || !job || app.enrichRunning) {
    if (app.enrichRunning) return;
    if (!app.settings.agentMaintain) status.textContent = "已暂停。";
    else if (!app.llm?.has_key) status.textContent = "配置模型后，自动处理已排队的来源。";
    else if (jobs.length) app.enrichTimer = setTimeout(scheduleEnrichment, Math.max(0, Math.min(...jobs.map(item => item.retryAt)) - Date.now()));
    else if (!status.textContent) status.textContent = "等待来源扫描。";
    return;
  }
  app.enrichTimer = setTimeout(async () => {
    if (app.busy) { scheduleEnrichment(); return; }
    if (!app.sources.some(source => source.enabled && pathKey(source.root) === pathKey(job.root))) {
      app.enrichQueue = app.enrichQueue.filter(item => item !== job);
      saveEnrichment();
      scheduleEnrichment();
      return;
    }
    app.enrichRunning = true;
    status.textContent = `后台维护 ${job.root}`;
    let retryAt = 0;
    let remaining = true;
    try {
      const report = await api.invoke("enrich_source", { workspace: job.workspace, root: job.root });
      remaining = Boolean(report.remaining);
      status.textContent = `已处理 ${report.objects} 个片段 · ${report.entities} 条实体 · ${report.relations} 条关系 · ${report.claims || 0} 条时效事实${report.remaining ? " · 还有片段待处理" : ""}`;
    } catch (error) {
      retryAt = Date.now() + 120_000;
      status.textContent = `维护暂缓 · ${String(error)}`;
    } finally {
      if (app.enrichQueue.includes(job)) {
        app.enrichQueue = app.enrichQueue.filter(item => item !== job);
        if (remaining) app.enrichQueue.push({ ...job, retryAt });
        saveEnrichment();
      }
      app.enrichRunning = false;
      scheduleEnrichment();
    }
  }, delay);
}
function clearFacts() {
  app.factsGeneration = null;
  $("facts-result").replaceChildren(node("p", "点击「读取当前代际」查看已提取的记录。", "subtle"));
}
function factList(title, rows, label) {
  const section = node("div", undefined, "fact-list");
  section.append(node("h3", `${title}（${rows.length}）`));
  let start = 0;
  const more = button("显示更多", appendPage);
  function appendPage() {
    for (const item of rows.slice(start, start + 30)) {
      const evidence = item.evidence;
      const detail = node("details");
      detail.append(node("summary", label(item)), node("p", citation(evidence.source), "evidence-path"),
        node("blockquote", evidence.quote), node("p", `${evidence.model} · 置信度 ${evidence.confidence}`, "subtle"),
        button("核对原文", () => previewEvidence(app.settings.workspace, evidence.evidence_id, evidence.source.version, evidence.quote)));
      section.append(detail);
    }
    start += 30;
    section.append(more);
    more.hidden = start >= rows.length;
  }
  appendPage();
  return section;
}
async function loadFacts() {
  const facts = await perform({ action: "facts", workspace: app.settings.workspace });
  const names = new Map(facts.entities.map(entity => [entity.entity_id, entity.name]));
  app.factsGeneration = facts.generation;
  $("facts-result").replaceChildren(node("p", `索引代际 ${facts.generation ?? "尚未发布"}`, "subtle"),
    factList("候选实体", facts.entities, row => `${row.name} · ${row.kind}`),
    factList("候选关系", facts.relations, row => `${names.get(row.subject_id) ?? row.subject_id} → ${row.predicate} → ${names.get(row.object_id) ?? row.object_id}`));
}
function scheduleMaintenance() {
  clearTimeout(app.maintenanceTimer);
  const epoch = ++app.maintenanceEpoch;
  const status = $("watch-status");
  status.hidden = !app.settings.watch;
  if (app.settings.watch && app.settings.watchMode === "events") {
    status.textContent = "正在监控已登记来源…";
    void watchSourceChanges(epoch);
    return;
  }
  app.pendingSources.clear();
  void api.invoke("observe_sources", { sources: [], takeChanges: false }).catch(() => {});
  if (!app.settings.watch) return;
  const interval = Number(app.settings.watchInterval) * 1000;
  const due = new Date(Date.now() + interval).toLocaleTimeString();
  status.textContent = [app.lastMaintenance, `下次维护 ${due}`].filter(Boolean).join(" · ");
  app.maintenanceTimer = setTimeout(async () => {
    if (app.busy) {
      app.lastMaintenance = "本轮已有任务运行，维护顺延";
    } else {
      await task("正在定时维护来源…", async () => {
        status.textContent = "正在维护…";
        try {
          const summary = await index();
          app.lastMaintenance = `${new Date().toLocaleTimeString()} 完成 · ${summary}`;
        } catch (error) {
          app.lastMaintenance = `${new Date().toLocaleTimeString()} 失败 · ${String(error)}`;
          throw error;
        }
      });
    }
    if (epoch === app.maintenanceEpoch) scheduleMaintenance();
  }, interval);
}

async function watchSourceChanges(epoch) {
  const status = $("watch-status");
  const workspace = app.settings.workspace;
  const profiles = app.settings.sourceProfiles || {};
  const enabled = app.sources.filter(s => s.enabled);
  const ready = enabled.filter(s => Object.hasOwn(profiles, sourceKey(workspace, s.root)));
  const sources = ready.map(s => ({ id: s.source_id, root: s.root }));
  const paths = new Map(ready.map(s => [s.source_id, s.root]));
  try {
    const changes = await api.invoke("observe_sources", { sources, takeChanges: !app.busy });
    if (epoch !== app.maintenanceEpoch) return;
    for (const id of changes.changed) app.pendingSources.add(id);
    for (const id of app.pendingSources) if (!paths.has(id) || changes.unavailable.includes(id)) app.pendingSources.delete(id);
    const notices = [ready.length ? `监控 ${ready.length - changes.unavailable.length} 个来源` : "暂无可监控来源"];
    if (enabled.length > ready.length) notices.push(`${enabled.length - ready.length} 个来源需先手动扫描一次，确认文件类型`);
    if (changes.unavailable.length) notices.push(`目录不可用，保留现有索引：${changes.unavailable.map(id => paths.get(id)).join("、")}`);
    const warning = changes.warnings[0];
    if (warning) notices.push(warning + "。可改用定时增量扫描。");
    const id = app.pendingSources.values().next().value;
    if (id && !app.busy) {
      app.pendingSources.delete(id);
      const root = paths.get(id);
      setBusy(true);
      status.textContent = `正在增量扫描 ${root}`;
      try {
        const report = await perform({ action: "ingest", workspace, root, expected_source_id: id,
          extensions: profiles[sourceKey(workspace, root)] || null, test_model: false });
        await refreshStatus();
        if (!report.reused_generation) enqueueEnrichment(workspace, root);
        const scan = report.scan;
        app.lastMaintenance = `${new Date().toLocaleTimeString()} ${report.reused_generation ? "索引无变化" : `已发布第 ${report.generation} 代`} · 新增 ${scan.added} · 更新 ${scan.updated} · 移动 ${scan.moved} · 删除 ${scan.deleted}`;
      } catch (error) {
        app.lastMaintenance = `更新 ${root} 失败 · ${String(error)}`;
      } finally { setBusy(false); }
    }
    if (app.pendingSources.size) notices.push(`${app.pendingSources.size} 个来源待更新`);
    if (epoch === app.maintenanceEpoch) status.textContent = [...notices, app.lastMaintenance].filter(Boolean).join(" · ");
  } catch (error) {
    if (epoch === app.maintenanceEpoch) status.textContent = `无法读取文件监控状态 · ${String(error)}`;
  } finally {
    if (epoch === app.maintenanceEpoch) app.maintenanceTimer = setTimeout(() => watchSourceChanges(epoch), 1000);
  }
}

function applyMonitoringSettings() {
  const next = $("watch-field").checked;
  const mode = $("watch-mode").value;
  if (next && mode !== "events" && !app.settings.source) {
    showMonitoringSettings();
    notify("先选择一个来源并保存设置，再启动定时维护。", true);
    return;
  }
  app.settings.watch = next;
  app.settings.watchMode = mode;
  app.settings.watchInterval = $("watch-interval").value;
  localStorage.setItem(storage, JSON.stringify(app.settings));
  app.lastMaintenance = "";
  showMonitoringSettings();
  scheduleMaintenance();
}

const quotePs = path => "'" + path.replaceAll("'", "''") + "'";
function hostInstall(connection = app.hostConnection) {
  if (!connection) return {};
  if (app.hostTab === "dsh") return {
    path: connection.dsh,
    command: connection.dsh ? `dsh plugin add ${quotePs(connection.dsh)}` : "",
    detail: "在 DSH 桌面「添加插件」中选择本机 .tgz 文件。仅使用桌面版时，可直接打开文件位置。"
  };
  return {
    path: connection.zip,
    command: connection.marketplace ? `codex plugin marketplace add ${quotePs(connection.marketplace)}` : "",
    detail: "压缩包用于本机备份和检查。含本机桥的私有插件通过本地市场登记；之后在 ChatGPT 插件页安装 heterokb。"
  };
}
function hostButtons() {
  const connection = app.hostConnection;
  const install = hostInstall(connection);
  $("host-revoke").hidden = !connection?.workspace;
  $("host-resume").hidden = !connection?.paused;
  $("host-revoke").disabled = app.busy;
  $("host-resume").disabled = app.busy;
  $("host-copy").disabled = app.busy || !connection?.current || !install.command;
  $("plugin-open").disabled = app.busy || !install.path;
  $("plugin-prompt").disabled = app.busy || !connection?.current || !install.command;
  const writable = !app.busy && connection?.capture_allowed;
  $("host-capture-root").disabled = !writable;
  document.querySelector('[data-folder="host-capture-root"]').disabled = !writable;
  $("host-capture-enable").disabled = !writable;
  $("host-capture-disable").disabled = app.busy || !connection?.capture_root;
  $("host-capture-codex").disabled = !writable || !connection?.capture_hooks;
  $("host-capture-copy").disabled = !writable || !connection?.capture_hooks;
}
function showHostConnection(connection) {
  const previous = app.hostConnection;
  app.hostConnection = connection;
  const access = connection.allow_write ? "读写" : "只读";
  $("host-state").textContent = connection.paused ? "插件访问已暂停。" :
    connection.current ? `已开启${access}访问 · ${connection.workspace}` : connection.workspace ?
      `插件仍连接 ${connection.workspace}（${access}）。当前工作区完成索引后自动切换。` : "首次索引完成后自动启用本机插件访问。";
  for (const name of ["dsh", "chatgpt"]) $("plugin-" + name).setAttribute("aria-pressed", String(app.hostTab === name));
  const install = hostInstall(connection);
  const aliasHelp = connection.store_package && !connection.store_aliases ?
    "可在 Windows 的「应用执行别名」中启用 Hetero KB 的桥接程序和查询引擎，以便后续商店升级后沿用插件连接。" : "";
  $("host-package").textContent = [install.detail, aliasHelp].filter(Boolean).join(" ");
  $("plugin-command").textContent = install.command || "插件包准备完成后显示命令。";
  if (previous?.workspace !== connection.workspace || previous?.capture_root !== connection.capture_root) {
    $("host-capture-root").value = connection.capture_root ? visiblePath(connection.capture_root) : "";
    $("host-capture-result").textContent = "";
  }
  $("host-capture-enable").textContent = connection.capture_root ? "更新项目目录" : "启用";
  $("host-capture-status").textContent = connection.capture_root && connection.capture_allowed
    ? `已启用 · ${visiblePath(connection.capture_root)} 及其子目录`
    : connection.capture_allowed ? "启用后保存项目会话中明确表达的偏好和可核验的测试结果。" : "启用需要当前工作区的本机读写连接。";
  hostButtons();
}
let hostRefresh = Promise.resolve();
function refreshHostConnection(ensure = false) {
  const workspace = app.settings.workspace;
  hostRefresh = hostRefresh.then(async () => {
    if (workspace !== app.settings.workspace) return;
    try {
      const connection = await api.invoke("agent_connection", {
        workspace, action: ensure && app.publishedWorkspace === workspace ? "ensure" : "show"
      });
      if (workspace === app.settings.workspace) showHostConnection(connection);
    } catch (error) {
      if (workspace === app.settings.workspace) $("host-state").textContent = `无法准备插件 · ${String(error)}`;
    }
  });
  return hostRefresh;
}
function changeHostConnection(action) {
  return task("正在更新插件连接…", async () => {
    await hostRefresh;
    const reply = await api.invoke("agent_connection", { workspace: app.settings.workspace, action });
    showHostConnection(reply);
    $("host-result").textContent = action === "revoke" ? "已暂停 DSH 和 ChatGPT 的工作区访问。" : "已恢复访问。请开启新的宿主会话。";
    notify("");
  });
}
function changeHostCapture(action, captureRoot = null) {
  return task("正在更新自动沉淀设置…", async () => {
    await hostRefresh;
    const reply = await api.invoke("agent_connection", { workspace: app.settings.workspace, action, captureRoot });
    showHostConnection(reply);
    $("host-capture-result").textContent = reply.hooks_installed
      ? `已配置 ${visiblePath(reply.hooks_installed)}。在 Codex 中通过 /hooks 检查并信任。`
      : captureRoot ? "已启用。首次使用请重新启动 DSH，或安装并信任 Codex 钩子。" : "已关闭自动沉淀。";
    notify("");
  });
}
function citation(source) {
  const lines = source.start_line
    ? `第 ${source.start_line}${source.end_line !== source.start_line ? `–${source.end_line}` : ""} 行`
    : "";
  const location = [source.page ? `第 ${source.page} ${source.offset_basis === "office-pptx-slide-utf8-v1" ? "张幻灯片" : "页"}` : null, lines, source.message_id ? `消息 ${source.message_id}` : null].filter(Boolean).join(" · ");
  return `${source.path}${location ? " · " + location : ""} · 版本 ${source.version}`;
}
const citationStatus = {
  stale: "原件已变更，请重新扫描来源。",
  missing: "引用无法读取。请检查来源是否已停用、移除，或原件是否已删除。",
  disabled: "此来源已停用。",
  version_mismatch: "引用版本已变更，请重新检索。",
};
async function verifyEvidence(workspace, id, version) {
  if (!id || !Number.isSafeInteger(version) || version < 1) throw new Error("引用缺少对象或版本，请重新检索。");
  const record = await perform({ action: "evidence", workspace, object_id: id, file_version: version });
  if (record.status !== "current" || !record.source || record.source.version !== version) {
    throw new Error(citationStatus[record.status] || "无法核对这条引用，请重新检索。");
  }
  return record;
}
function previewEvidence(workspace, id, version, quote = null) {
  return task("正在核对原件与引用版本…", async () => {
    const record = await verifyEvidence(workspace, id, version);
    const text = record.text ?? record.excerpt ?? "";
    if (quote && !text.includes(quote)) throw new Error("当前对象中未能核对这段引句，请重新扫描。");
    $("evidence-location").textContent = citation(record.source);
    const info = $("message-info");
    info.replaceChildren();
    info.hidden = !record.message;
    if (record.message) {
      const message = record.message;
      for (const [label, value] of [
        ["会话", message.conversation_title], ["会话 ID", message.raw_conversation_id],
        ["发送者", [message.display_name, message.author_id].filter(Boolean).join(" · ")],
        ["角色", message.role], ["发送时间", message.created_at_utc || message.created_at],
        ["回复消息", message.reply_to_id], ["线程根消息", message.thread_root_id],
      ]) {
        if (value) info.append(node("dt", label), node("dd", value));
      }
    }
    $("evidence-text").textContent = text || "该对象仅包含位置记录。";
    $("locate-evidence").onclick = () => task("正在验证原件位置…", async () => {
      try {
        const current = await verifyEvidence(workspace, id, version);
        await api.invoke("locate_file", { path: current.source.path });
        notify("");
      } catch (error) {
        $("evidence-dialog").close();
        throw error;
      }
    });
    $("evidence-dialog").showModal();
    notify("");
  });
}
function renderEvidence(data, append = false) {
  if (!append) {
    app.searchContext = data.context || null;
    app.graphView?.reset();
    $("proactive-results").hidden = true;
    $("proactive-items").replaceChildren();
  }
  app.graphView?.add(data.evidence || [], !$("search-source").value);
  const offset = append ? app.evidence.length : 0;
  app.evidence = append ? app.evidence.concat(data.evidence) : data.evidence;
  if (!append) app.checked.clear();
  data.evidence.forEach((item, index) => { if (item.excerpt?.trim()) app.checked.add(offset + index); });
  app.searchGeneration = data.generation;
  const stale = data.stale_sources?.length;
  const decision = app.searchContext?.citations.find(item => item.decision)?.decision;
  const states = { confirmed: "已确认", withdrawn: "已撤回，后续待确认", conflict: "同日记录冲突" };
  const temporal = decision ? ` · 截至 ${decision.as_of}，${states[decision.state]}` : "";
  $("evidence-generation").textContent = data.generation == null ? "" : `检索快照 · 第 ${data.generation} 代${stale ? " · " + stale + " 处原件已变更" : ""}${temporal}`;
  $("copy-context").disabled = !app.checked.size;
  const holder = $("evidence");
  if (!app.evidence.length) return hideEmpty(holder, data.stale_sources?.length ? "原件已变更，请重新扫描来源后检索。" : "没有找到证据。");
  const records = (append ? data.evidence : app.evidence).map((item, pageIndex) => {
    const index = offset + pageIndex;
    const row = node("article", undefined, "evidence-item");
    const include = node("input");
    include.type = "checkbox";
    include.checked = app.checked.has(index);
    include.disabled = !item.excerpt?.trim();
    include.setAttribute("aria-label", `将证据 ${index + 1} 加入 RAG 上下文`);
    include.addEventListener("change", () => {
      if (include.checked) app.checked.add(index);
      else app.checked.delete(index);
      $("copy-context").disabled = !app.checked.size;
    });
    const details = node("div");
    details.append(node("strong", `${item.kind} · ${item.relation} · ${item.score.toFixed(3)}`),
      node("p", citation(item.source), "evidence-path"));
    if (item.excerpt) details.append(node("p", item.excerpt));
    if (item.path?.length) {
      const trace = node("details");
      trace.append(node("summary", "查看关联依据"));
      for (const step of item.path) {
        trace.append(button(`${step.relation} · 置信度 ${step.confidence.toFixed(2)}`,
          () => previewEvidence(app.settings.workspace, step.evidence_id, step.evidence_version)));
      }
      details.append(trace);
    }
    row.append(include, details, button("核对原文", () => previewEvidence(app.settings.workspace, item.object_id, item.source.version), "secondary"));
    return row;
  });
  if (append) holder.append(...records);
  else holder.replaceChildren(...records);
}
const searchRange = {
  small: { threshold: .016, top_k: 10, page_size: 5 },
  medium: { threshold: .005, top_k: 20, page_size: 6 },
  large: { threshold: .001, top_k: 40, page_size: 8 },
};
function setRelatedSearch(request = null, cursor = null) {
  app.relatedSearch = cursor ? { request, cursor } : null;
  $("more-related").hidden = !app.relatedSearch;
}
function renderRelated(result, request, append = false) {
  if (result.status === "cursor_expired") {
    setRelatedSearch();
    renderEvidence({ evidence: [], generation: null });
    throw new Error("资料或检索结果已变化，请重新检索。");
  }
  const related = result.related.map(item => ({
    ...item, relation: "相关实体", depth: item.path.length,
    root_id: item.path[0].from_id, root_version: item.path[0].from_version,
    relation_evidence_id: item.path.at(-1).evidence_id,
    relation_evidence_version: item.path.at(-1).evidence_version,
  }));
  renderEvidence({ ...result, evidence: [...result.matches, ...related] }, append);
  setRelatedSearch(request, result.next_cursor);
}
function loadRelated() {
  const page = app.relatedSearch;
  if (!page || app.busy || page.request.workspace !== app.settings.workspace) return;
  return task("正在加载更多相关实体…", async () => {
    const result = await perform({ ...page.request, cursor: page.cursor });
    if (app.relatedSearch !== page) return;
    renderRelated(result, page.request, true);
    notify(result.graph_truncated ? "关联分析达到本次计算上限。" : "");
  });
}
function searchEvidence(repair = false) {
  const query = $("question").value.trim();
  if (!query) return;
  setRelatedSearch();
  const source = $("search-source").value || null;
  const mode = $("retrieval-mode").value;
  const range = $("search-range").value;
  const request = !source && mode !== "prepared"
    ? { action: "related", query, workspace: app.settings.workspace, retrieval_mode: mode,
        ...searchRange[range] }
    : { action: "search", query, workspace: app.settings.workspace, top_k: 8,
        hops: !source && mode === "prepared" ? { small: 0, medium: 1, large: 2 }[range] : 0,
        retrieval_mode: mode, source_id: source };
  return task(repair ? "正在补建本地索引，完成后重新检索…" : "正在检索证据…", async () => {
    if (repair) {
      if (!app.settings.testModel) await prepareModel(request.workspace, app.settings.model);
      await perform({ action: "repair", workspace: request.workspace });
      await refreshStatus();
    }
    $("search-repair").hidden = true;
    try {
      if (mode !== "lexical" && !app.settings.testModel && !repair) {
        notify("正在准备本地语义模型…");
        await prepareModel(request.workspace, app.settings.model);
        notify("正在检索证据…");
      }
      const result = await perform(request);
      app.searchQuery = query;
      if (request.action === "related") renderRelated(result, request);
      else renderEvidence(result);
      if (!source) {
        try {
          const derived = await perform({ action: "proactive", workspace: request.workspace, query,
            graph: $("search-range").value !== "small", limit: searchRange[$("search-range").value].page_size });
          if (derived.generation === result.generation) renderProactive(derived.memories, request.workspace);
        } catch (error) {
          $("proactive-results").hidden = false;
          $("proactive-items").textContent = `暂时无法读取派生记忆 · ${String(error)}`;
        }
      }
      notify(result.test_embedding ? "当前工作区使用测试向量。" :
        request.action === "related" && result.graph_truncated ? "关联分析达到本次计算上限。" : "");
    } catch (error) {
      if (!/lexical index unavailable/i.test(String(error))) throw error;
      renderEvidence({ evidence: [], generation: null });
      hideEmpty($("evidence"), "这个工作区尚缺关键词索引。补建后即可按关键词或混合方式检索。");
      $("search-repair").hidden = false;
      notify("仍可选择向量检索读取已有索引。");
    }
  });
}
function renderProactive(memories, workspace) {
  if (!memories.length) return;
  const kinds = { preference: "自述偏好", observed_activity: "已发生事件",
    ownership_conflict: "负责人冲突", successor_unverified: "待补证", confirmed_handoff: "已核对的交接", current_owner: "当前负责人" };
  const read = proof => previewEvidence(workspace, proof.evidence_id, proof.source.version);
  const list = memories.map(item => {
    const row = node("article", undefined, "source-row");
    const content = node("div");
    content.append(node("strong", `${kinds[item.kind] || item.kind} · ${item.summary}`));
    for (const claim of item.supports) {
      const proof = claim.evidence;
      const date = claim.reported_date_only ? `报告于 ${claim.effective_from}，发生日期未确认` : claim.effective_from;
      content.append(button(`${date} · ${proof.quote}`, () => read(proof), "text-button"));
    }
    for (const proof of item.candidates) content.append(button(`待核对材料 · ${proof.quote}`, () => read(proof), "text-button"));
    row.append(content);
    return row;
  });
  $("proactive-items").replaceChildren(...list);
  $("proactive-results").hidden = false;
  app.graphView?.addMemories(memories);
}
async function clipboard(text, done) {
  try {
    await navigator.clipboard.writeText(text);
    notify(done);
  } catch {
    const buffer = node("textarea", text, "sr-only");
    document.body.append(buffer);
    buffer.select();
    const copied = document.execCommand("copy");
    buffer.remove();
    notify(copied ? done : "复制失败，请手动选择文本。", !copied);
  }
}
function copyContext() {
  const indices = Array.from(app.checked).sort((a, b) => a - b);
  return task("正在逐条核对所选证据与关联依据…", async () => {
    const selected = [];
    const chosen = new Set(indices.map(index => app.evidence[index].object_id));
    const compiled = app.searchContext;
    const useCompiled = compiled?.citations.length && (indices.length === app.evidence.length ||
      compiled.citations.every(item => chosen.has(item.context_for || item.object_id)));
    const verified = new Map();
    const immutableWorkspace = app.settings.workspace;
    let generation = null;
    const check = async (id, version) => {
      const key = JSON.stringify([id, version]);
      if (!verified.has(key)) verified.set(key, await verifyEvidence(immutableWorkspace, id, version));
      const record = verified.get(key);
      if (generation !== null && record.generation !== generation) throw new Error("核对期间索引已更新，请重新检索。");
      generation = record.generation;
      return record;
    };
    for (const i of indices) {
      const item = app.evidence[i];
      const record = await check(item.object_id, item.source.version);
      if (item.depth > 0 && record.generation !== app.searchGeneration) throw new Error("关联索引已更新，请重新检索后复制。");
      await check(item.root_id, item.root_version);
      await check(item.relation_evidence_id, item.relation_evidence_version);
      for (const step of item.path || []) {
        await check(step.from_id ?? step.from, step.from_version);
        await check(step.to_id ?? step.to, step.to_version);
        await check(step.evidence_id, step.evidence_version);
      }
      const excerpt = record.excerpt ?? record.text;
      if (!excerpt?.trim()) throw new Error("当前对象缺少可复制的正文。");
      selected.push(`[${selected.length + 1}] ${citation(record.source)}\n对象 ${item.object_id} · ${item.relation}\n${excerpt.trim()}`);
    }
    if (useCompiled) {
      const encode = new TextEncoder();
      const decode = new TextDecoder("utf-8", { fatal: true });
      for (const item of compiled.citations) {
        const record = await check(item.object_id, item.file_version);
        const text = encode.encode(record.text ?? record.excerpt ?? "");
        if (record.generation !== compiled.generation ||
            decode.decode(text.slice(item.start_byte, item.end_byte)) !== item.excerpt) {
          throw new Error("无法核对会话上下文的原文引句，请重新检索。");
        }
      }
    }
    if (!selected.length) return;
    const status = await perform({ action: "status", workspace: immutableWorkspace });
    if (status.active_generation !== generation) throw new Error("核对期间索引已更新，请重新检索。");
    const text = useCompiled ? compiled.text.trimEnd() : selected.join("\n\n");
    await clipboard(`检索代际 ${app.searchGeneration}\n\n${text}`, "已核对并复制所选证据的 RAG 上下文。");
  });
}
function bind() {
  bindRemote({ $, api, node, button, task, perform, notify, storage, clipboard });
  app.refreshMcpServer = bindMcpServer({ $, api, node, button, clipboard, visiblePath, currentWorkspace: () => app.settings.workspace });
  app.graphView = bindKnowledgeGraph({
    $,
    openProof: item => previewEvidence(app.settings.workspace, item.id, item.version),
    expand: async item => {
      let records;
      await task("正在展开此节点…", async () => {
        if (!app.settings.testModel) await prepareModel(app.settings.workspace, app.settings.model);
        const scope = searchRange[$("search-range").value];
        const reply = await perform({ action: "search", workspace: app.settings.workspace,
          query: app.searchQuery, focus_object: item.id, retrieval_mode: "guided", hops: 2, top_k: scope.page_size });
        if (reply.generation !== app.searchGeneration) throw new Error("索引已更新，请重新检索再继续展开。");
        records = reply.evidence;
        notify("");
      });
      return records;
    }
  });
  $("more-related").addEventListener("click", loadRelated);
  $("search-form").addEventListener("input", () => setRelatedSearch());
  document.querySelectorAll("[data-page]").forEach((item) => item.addEventListener("click", () => choosePage(item.dataset.page)));
  app.refreshMarket = bindMarket({ perform, task, afterPreviousTask,
    workspace: () => app.settings.workspace, locateCatalog: () => api.invoke("choose_file"), notify, pathKey });
  document.querySelectorAll("[data-output]").forEach((item) => item.addEventListener("click", () => chooseOutput(item.dataset.output)));
  document.querySelectorAll("[data-folder]").forEach((item) => item.addEventListener("click", async () => {
    if (item.dataset.folder === "source-field") return chooseScanSource();
    if (app.busy) return;
    try {
      const path = await api.invoke("choose_folder");
      if (path) {
        const field = $(item.dataset.folder);
        field.value = visiblePath(path);
        field.dispatchEvent(new Event("input"));
      }
    } catch (error) { notify(String(error), true); }
  }));
  $("source-add").addEventListener("click", chooseScanSource);
  $("plan-button").addEventListener("click", planQuery);
  $("run-button").addEventListener("click", runQuery);
  $("ask-form").addEventListener("submit", askQuery);
  for (const [id, key] of [["agent-query", "agentQuery"], ["agent-maintain", "agentMaintain"]]) {
    $(id).addEventListener("change", () => {
      app.settings[key] = $(id).checked;
      localStorage.setItem(storage, JSON.stringify(app.settings));
      $("ask-button").disabled = !app.settings.agentQuery;
      $("agent-question").disabled = !app.settings.agentQuery;
      if (!app.settings.agentMaintain) void api.invoke("cancel_enrichment").catch(() => {});
      scheduleEnrichment();
    });
  }
  $("workspace-short").addEventListener("click", () => {
    void api.invoke("open_workspace_folder", { path: app.settings.workspace }).catch(error => notify(String(error), true));
  });
  $("engine-template").addEventListener("click", () => task("正在读取模板…", async () => {
    const response = await fetch("./postgres-template.json");
    if (!response.ok) throw new Error("无法读取 PostgreSQL 模板。");
    await clipboard(await response.text(), "已复制模板。保存为 JSON 后选择该文件。");
  }));
  for (const id of ["watch-field", "watch-mode", "watch-interval"]) $(id).addEventListener("change", applyMonitoringSettings);
  $("load-facts").addEventListener("click", () => task("正在读取本地实体与关系…", async () => {
    await loadFacts();
    notify("");
  }));
  $("llm-form").addEventListener("submit", (event) => { event.preventDefault(); configureLlm("save"); });
  $("domain-text").addEventListener("input", () => {
    const input = $("domain-text");
    input.setCustomValidity(new TextEncoder().encode(input.value).length > 8192 ? "领域知识最多 8192 个 UTF-8 字节。" : "");
  });
  $("domain-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const workspace = app.settings.workspace;
    if (app.domainWorkspace !== workspace) return;
    const text = $("domain-text").value;
    task("正在保存领域知识…", async () => {
      const updated = await perform({ action: "agent_context", workspace, text });
      $("domain-text").value = updated.text;
      $("domain-status").textContent = updated.text ? "已保存。下一次本机 Agent 请求会使用这段文字。" : "领域知识已清空。";
      notify("");
    });
  });
  $("llm-form").addEventListener("input", (event) => {
    if (event.target.id === "llm-key" && $("llm-key").value.trim()) app.llmKeyFile = null;
    llmFeedback("");
    updateLlmForm();
  });
  $("llm-test").addEventListener("click", () => configureLlm("test"));
  $("llm-import").addEventListener("click", async () => {
    try {
      const path = await api.invoke("choose_file");
      if (!path) return;
      app.llmKeyFile = path;
      $("llm-key").value = "";
      llmFeedback("");
      updateLlmForm();
    } catch (error) { notify(String(error), true); }
  });
  $("llm-cancel-import").addEventListener("click", () => {
    app.llmKeyFile = null;
    llmFeedback("");
    updateLlmForm();
  });
  $("manifest-select").addEventListener("click", async () => {
    try {
      const path = await api.invoke("choose_file");
      if (path) $("manifest-field").value = path;
    } catch (error) { notify(String(error), true); }
  });
  $("copy-catalog").addEventListener("click", () => task("正在读取 Catalog…", async () => {
    const catalog = await perform({ action: "catalog", workspace: queryWorkspace(), fraud: app.settings.fraud || null });
    await clipboard(JSON.stringify(catalog, null, 2), "已复制当前 Catalog。");
  }));
  $("cancel").addEventListener("click", () => api.invoke("cancel_query").catch((error) => notify(String(error), true)));
  $("sql").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); runQuery(); }
  });
  for (const id of ["sql", "sql-params"]) $(id).addEventListener("input", clearQueryOutput);
  $("expand").addEventListener("click", () => { app.folded.clear(); renderTree(); });
  $("collapse").addEventListener("click", () => {
    if (!app.plan) return;
    traverse(app.plan.root, (item) => { if (item.children.length) app.folded.add(item.id); });
    app.selected = app.plan.root.id;
    renderTree();
  });
  $("raw-kind").addEventListener("change", () => { if (app.plan) $("explain-text").textContent = app.plan[$("raw-kind").value]; });
  $("copy-explain").addEventListener("click", () => clipboard($("explain-text").textContent, "已复制计划文本。"));
  $("example").addEventListener("change", ({ target }) => {
    if (sampleSql(target.value)) {
      selectExample(target.value);
      target.selectedIndex = 0;
      planQuery();
    }
  });
  $("use-workspace").addEventListener("click", () => selectExample(null));
  $("demo-create").addEventListener("click", () => task("正在准备示例数据…", async () => {
    await prepareExample();
    notify("示例数据已就绪，可以运行查询。");
  }));
  $("save-settings").addEventListener("click", () => task("正在保存设置…", async () => {
    const previous = app.settings.workspace;
    saveSettings();
    if (previous !== app.settings.workspace) {
      await loadLibrary();
      void refreshHostConnection(true);
    }
    notify("设置已保存。");
  }));
  $("preview-source").addEventListener("click", () => task("正在本地预览目录…", previewSource));
  $("host-revoke").addEventListener("click", () => changeHostConnection("revoke"));
  $("host-resume").addEventListener("click", () => changeHostConnection("resume"));
  $("host-capture-form").addEventListener("submit", event => {
    event.preventDefault();
    return changeHostCapture("configure_capture", $("host-capture-root").value.trim());
  });
  $("host-capture-disable").addEventListener("click", () => changeHostCapture("configure_capture"));
  $("host-capture-codex").addEventListener("click", () => changeHostCapture("install_capture_hooks"));
  $("host-capture-copy").addEventListener("click", () => {
    if (app.hostConnection?.capture_hooks) {
      void clipboard(JSON.stringify(app.hostConnection.capture_hooks, null, 2), "已复制 Codex 配置。");
    }
  });
  for (const name of ["dsh", "chatgpt"]) $("plugin-" + name).addEventListener("click", () => {
    app.hostTab = name;
    if (app.hostConnection) showHostConnection(app.hostConnection);
  });
  $("host-copy").addEventListener("click", () => {
    const { command } = hostInstall();
    if (command) void clipboard(command, "已复制安装命令。");
  });
  $("plugin-open").addEventListener("click", () => {
    const { path } = hostInstall();
    if (path) void api.invoke("locate_file", { path }).catch(error => notify(String(error), true));
  });
  $("plugin-prompt").addEventListener("click", () => {
    const { command } = hostInstall();
    if (!command) return;
    const steps = app.hostTab === "dsh"
      ? "请用本机插件包安装 Hetero KB。DSH 有多个配置时，安装到当前桌面会话使用的配置。完成后确认插件可见。"
      : "请将本机 Hetero KB 市场登记到 Codex。完成后告诉我如何在 ChatGPT 桌面插件目录安装 heterokb。";
    void clipboard(`${steps} 安装命令如下：\n${command}`, "已复制。可粘贴到对应 Agent 的会话中。");
  });
  const restoring = () => $("workspace-copy-mode").value === "restore";
  const moving = () => $("workspace-copy-mode").value === "move";
  $("workspace-copy-mode").addEventListener("change", () => {
    $("restore-fields").hidden = !restoring();
    $("restore-field").required = restoring();
    $("backup-select").textContent = restoring() ? "选择备份目录" : "选择上级目录";
    $("workspace-move-note").hidden = !moving();
    $("backup-label").textContent = moving() ? "迁移到新目录" : "备份目录";
    $("backup-field").placeholder = moving() ? "填写尚不存在的新工作区目录" : restoring() ? "含 backup-manifest.json 的目录" : "填写尚不存在的备份目录";
    $("copy-workspace-submit").textContent = moving() ? "迁移并切换" : restoring() ? "恢复并打开新工作区" : "创建备份";
  });
  $("start-workspace-move").addEventListener("click", () => {
    $("copy-workspace-panel").open = true;
    $("workspace-copy-mode").value = "move";
    $("workspace-copy-mode").dispatchEvent(new Event("change"));
    $("backup-field").value = "";
    $("backup-field").focus();
  });
  $("workspace-size").addEventListener("click", () => task("正在核对工作区占用…", async () => {
    const usage = await perform({ action: "workspace_size", workspace: app.settings.workspace });
    const mib = bytes => `${(bytes / 1024 ** 2).toLocaleString(undefined, { maximumFractionDigits: 2 })} MiB`;
    $("workspace-size-output").textContent = `总计 ${mib(usage.total_bytes)} · Catalog ${mib(usage.catalog_bytes)} · 当前向量 ${mib(usage.vector_bytes)} · 图 ${mib(usage.graph_bytes)} · 关键词 ${mib(usage.lexical_bytes)}`;
    notify("");
  }));
  for (const [id, field] of [["backup-select", "backup-field"], ["restore-select", "restore-field"]]) {
    $(id).addEventListener("click", async () => {
      try {
        const folder = await api.invoke("choose_folder");
        if (!folder) return;
        const suffix = new Date().toISOString().replace(/[-:.]/g, "");
        const label = moving() ? "workspace" : field === "backup-field" ? "backup" : "restored";
        $(field).value = field === "backup-field" && restoring() ? folder : folder + `/kb-${label}-${suffix}`;
      } catch (error) { notify(String(error), true); }
    });
  }
  $("workspace-copy-form").addEventListener("submit", event => {
    event.preventDefault();
    const restore = restoring();
    const move = moving();
    task(move ? "正在复制并核对工作区…" : restore ? "正在核对备份并恢复新工作区…" : "正在备份已发布的工作区…", async () => {
      $("copy-workspace-result").textContent = "";
      const backup = $("backup-field").value.trim();
      const workspace = restore ? $("restore-field").value.trim() : app.settings.workspace;
      const report = await perform(move ? { action: "workspace_migrate", workspace, destination: backup } : { action: "workspace_copy", workspace, backup_dir: backup, restore });
      if (move) {
        const prefix = `${pathKey(workspace)}|`;
        const profiles = app.settings.sourceProfiles || {};
        for (const [key, value] of Object.entries(profiles)) {
          if (key.startsWith(prefix)) profiles[`${pathKey(backup)}|${key.slice(prefix.length)}`] = value;
        }
        $("workspace-field").value = backup;
        $("watch-field").checked = false;
        saveSettings();
        await refreshStatus();
        void refreshHostConnection(true);
        $("copy-workspace-result").textContent = `已切换到 ${backup} · 第 ${report.generation} 代 · 核对 ${report.verified_files} 个文件。旧工作区保留在 ${workspace}。`;
        notify("");
        return;
      }
      if (restore) {
        $("workspace-field").value = workspace;
        $("source-field").value = "";
        $("watch-field").checked = false;
        resetConversationSelection();
        saveSettings();
        await refreshStatus();
        void refreshHostConnection(true);
      }
      $("copy-workspace-result").textContent = `${restore ? "已恢复" : "已备份"}第 ${report.generation} 代 · ${report.verified_files} 个文件 · ${restore ? workspace : backup}`;
      notify("");
    });
  });
  $("im-preview").addEventListener("click", () => task("正在读取会话清单…", previewConversations));
  $("im-choose").addEventListener("click", () => task("正在选择聊天导出…", async () => {
    const file = await api.invoke("choose_file");
    if (!file) { notify(""); return; }
    $("im-file").value = file;
    await previewConversations();
  }));
  $("im-reset").addEventListener("click", resetConversationSelection);
  $("source-field").addEventListener("input", () => {
    app.sourceWorkspace = pathKey($("workspace-field").value.trim());
    resetConversationSelection();
  });
  $("workspace-field").addEventListener("input", discardForeignSource);
  for (const id of ["source-field", "ext-field", "workspace-field"]) {
    $(id).addEventListener("input", () => $("source-preview").replaceChildren());
  }
  $("ingest").addEventListener("click", () => task("正在扫描并索引来源…", async () => {
    if ($("im-file").value.trim() && !app.imChoices.size) throw new Error("请预览会话并选择要导入的范围。");
    const selection = app.imChoices.size ? selectedConversations() : null;
    if (selection?.length === 0) throw new Error("请至少选择一个要导入的会话。");
    saveSettings();
    const root = app.settings.source;
    if (!root) throw new Error("请为当前工作区选择要扫描的来源目录。");
    $("scan-progress").hidden = false;
    const showStage = label => { $("scan-progress").querySelector("span").textContent = `${label} 来源：${root}`; };
    showStage("正在预览目录…");
    try {
      await index(showStage, selection);
      resetConversationSelection();
      $("ingest").textContent = "扫描并索引";
      choosePage("search");
      $("question").focus();
    } catch (error) {
      $("ingest").textContent = "重试扫描";
      throw new Error(`扫描来源 ${root} 失败。\n${error.message || error}`);
    } finally {
      $("scan-progress").hidden = true;
    }
  }));
  $("refresh").addEventListener("click", () => task("正在读取状态…", async () => { await refreshStatus(); notify(""); }));
  $("repair").addEventListener("click", () => task("正在重试索引构建…", async () => {
    if (!app.settings.testModel) await prepareModel(app.settings.workspace, app.settings.model);
    await perform({ action: "repair", workspace: app.settings.workspace });
    await refreshStatus();
    notify("索引修复完成。");
  }));
  $("reembed").addEventListener("click", () => task("正在重建向量索引…", async () => {
    saveSettings();
    const model = await prepareModel(null, app.settings.model, true);
    await perform({ action: "reembed", workspace: app.settings.workspace, model });
    await refreshStatus();
    notify("模型已应用，新索引已发布。");
  }));
  $("search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    searchEvidence();
  });
  $("search-repair").addEventListener("click", () => searchEvidence(true));
  $("search-source").addEventListener("change", () => {
    updateSearchScope();
    renderEvidence({ evidence: [], generation: null });
    hideEmpty($("evidence"), $("search-source").value ? "将在所选来源内检索直接命中，请重新检索。" : "已切换至全部已启用来源，请重新检索。");
  });
  $("evidence-dialog").addEventListener("close", () => {
    $("evidence-location").textContent = "";
    $("evidence-text").textContent = "";
    $("message-info").replaceChildren();
    $("locate-evidence").onclick = null;
  });
  $("copy-context").addEventListener("click", copyContext);
}
async function loadLibrary() {
  try {
    const status = await refreshStatus();
    return Boolean(status.active_generation);
  } catch (error) {
    if (!/knowledge workspace does not exist/i.test(String(error))) throw error;
    renderSources([]);
    hideEmpty($("index-status"), "导入来源后即可查看索引状态。");
    return false;
  }
}
async function afterPreviousTask(operation) {
  for (let attempt = 0; ; attempt++) {
    try {
      return await operation();
    } catch (error) {
      if (attempt === 19 || !String(error).includes("本地任务正在运行")) throw error;
      await new Promise(resolve => setTimeout(resolve, 250));
    }
  }
}
async function start() {
  if (!api) return notify("请从 Hetero KB 桌面应用打开此界面。", true);
  app.defaults = await api.invoke("defaults");
  $("app-version").textContent = `V${app.defaults.version}`;
  let existing = {};
  try { existing = JSON.parse(localStorage.getItem(storage) || "{}") || {}; }
  catch { localStorage.removeItem(storage); }
  const { agentKey: legacyKeyFile, agentModel: legacyModel, ...localSettings } = existing;
  app.settings = {
    workspace: app.defaults.workspace, fraud: app.defaults.fraud, model: app.defaults.model,
    source: "", extensions: "", watch: false, testModel: false, agentQuery: true, agentMaintain: true, ...localSettings,
    watchMode: ["scan", "events"].includes(localSettings.watchMode) ? localSettings.watchMode : "events",
    watchInterval: ["60", "300", "900", "3600"].includes(localSettings.watchInterval) ? localSettings.watchInterval : "60",
  };
  try {
    app.enrichQueue = JSON.parse(localStorage.getItem(enrichmentKey) || "[]");
    if (!Array.isArray(app.enrichQueue)) app.enrichQueue = [];
  } catch { app.enrichQueue = []; }
  app.settings.model = visiblePath(app.settings.model);
  showSettings();
  bind();
  setBusy(true);
  try {
    showLlmConfig(await afterPreviousTask(() => perform({ action: "llm_config", mode: "show" })));
    if (!app.llm.has_key && legacyKeyFile) {
      app.llmKeyFile = legacyKeyFile;
      if (legacyModel) $("llm-model").value = legacyModel;
      updateLlmForm();
      llmFeedback("已找到旧版保存的密钥文件路径。点击保存配置即可导入。");
    }
  } catch (error) {
    $("llm-state").textContent = "读取配置失败";
    $("llm-url").value = "https://api.deepseek.com";
    $("llm-model").value = "deepseek-flash";
    llmFeedback(String(error));
  }
  selectExample(null);
  $("sql").value = "SELECT object_id, file_version, path, excerpt\nFROM knowledge.objects\nWHERE kind = 'chunk'\nLIMIT 20";
  chooseOutput("plan");
  const last = localStorage.getItem(storage + ".page");
  try {
    const ready = await afterPreviousTask(loadLibrary).catch(error => {
      notify(String(error), true);
      return false;
    });
    await refreshHostConnection(true);
    choosePage(last === "remote" && $("remote-credential").value ? "remote" :
      ready ? (["sql", "search", "library", "sources", "plugins", "market", "llm"].includes(last) ? last : "search") : "sources");
    scheduleMaintenance();
    scheduleEnrichment();
  } finally {
    setBusy(false);
    document.body.dataset.ready = "true";
  }
}
start().catch((error) => notify(String(error), true));

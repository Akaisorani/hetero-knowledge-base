import { bindStorage } from "./storage.js";
import { bindTeam } from "./team.js";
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
  settings: {}, defaults: null, page: "library", output: "plan", busy: false, sources: [], imChoices: new Map(), libraryStatus: null,
  plan: null, selected: null, folded: new Set(),
  example: "demo",
  result: null, resultPage: 0, evidence: [], checked: new Set(), searchGeneration: null, searchContext: null,
  relatedSearch: null, graphView: null, searchQuery: "",
  llm: null, llmKeyFile: null,
  domainWorkspace: null,
  domainLoad: null,
  maintenanceTimer: null, lastMaintenance: "",
  hostTab: "dsh", enrichQueue: [], enrichTimer: null, enrichRunning: false,
  maintenanceEpoch: 0, pendingSources: new Set(), hostConnection: null, sourceWorkspace: "",
  scanReports: new Map(), activeScan: false,
  largeSources: new Map(), largeQueue: new Map(), largeWorker: null, largeDialog: null,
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
  if (app.page !== page && !app.busy) notify("");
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
  for (const control of $("team-actions").querySelectorAll("input,button,textarea")) control.disabled = value;
  document.querySelector("main").setAttribute("aria-busy", String(value));
  $("cancel").hidden = !(value && cancellable === true);
  $("sql").readOnly = value;
  for (const id of ["plan-button", "run-button", "demo-create", "refresh", "save-settings", "repair", "reembed", "ingest", "preview-source", "example", "use-workspace", "ask-button", "copy-catalog", "sql-params", "search-source", "retrieval-mode", "start-workspace-move", "workspace-size", "watch-field", "watch-mode", "watch-interval", "manifest-add", "manifest-select", "engine-template", "im-ingest"]) {
    $(id).disabled = value;
  }
  for (const id of ["workspace-field", "source-field", "ext-field", "im-file", "manifest-field"]) $(id).readOnly = value;
  document.querySelectorAll('[data-folder="workspace-field"], [data-folder="source-field"]').forEach(item => { item.disabled = value; });
  document.querySelectorAll("[data-source-action]").forEach(item => { item.disabled = value; });
  hostButtons();
  $("search-form").querySelector("button[type=submit]").disabled = value;
  $("search-repair").disabled = value;
  $("ask-button").disabled = value || !app.settings.agentQuery;
  $("answer-go").disabled = value;
  $("answer-method").disabled = value;
  $("im-choose").disabled = value;
  $("im-preview").disabled = value;
  $("im-reset").disabled = value;
  $("large-directory").disabled = value;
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
async function perform(request, options = {}) {
  const manifests = ["sql", "ask", "catalog"].includes(request.action) ?
    options.manifests ?? databaseSources().filter(entry => entry.enabled).map(entry => entry.path) : null;
  try {
    return await api.invoke("perform", { request, manifests, desktopProjects: request.action === "workspace_copy" && !request.restore ? projects() : null, scanProgress: options.scanProgress ?? false });
  } catch (error) {
    const detail = String(error);
    if (request.action === "remote" || request.action === "remote_push") {
      if (/permission_denied|unauthorized|device_revoked/i.test(detail)) throw new Error("主机拒绝了此设备的访问。请检查工作区授权，或重新配对。");
      if (/\bconflict\b/i.test(detail)) throw new Error("提交的版本或内容与已有记录冲突。请查询主机上的最新版本再提交。");
      if (/stale_evidence|evidence_unavailable/i.test(detail)) throw new Error("这条远端证据已变化或不在可读范围内，请重新检索。");
    }
    if (/local Git lookup failed|run local Git|pass a repository root/.test(detail)) throw new Error("请确认本机安装了 Git，已选择仓库根目录且目标版本存在。也可以选择不核对 Git。");
    if (/source has changed; rescan/i.test(detail)) throw new Error("来源文件已经变化。请重新扫描该目录，再启用来源。");
    if (/authorized source roots must not overlap/i.test(detail)) {
      const existing = detail.match(/already registered: (.+?)\. Reuse the registered folder/s)?.[1];
      if (request.file) {
        throw new Error(`此聊天文件与已登记来源重叠${existing ? `（${existing}）` : ""}。如需单独管理，请先移除覆盖该文件的目录索引，或换一个工作区。`);
      }
      throw new Error(`所选目录与已登记来源重叠${existing ? `（${existing}）` : ""}。可以继续使用已登记来源，或在独立工作区导入所选目录。`);
    }
    if (/finish pending index repair/i.test(detail)) throw new Error("本地有尚未完成的索引任务。请点击「重试 / 修复」，完成后再试。");
    if (/scan byte budget exceeded|workspace object budget exceeded|workspace text budget exceeded/i.test(detail) && request.action === "ingest" && !request.file) {
      throw new Error("所选资料超过普通索引的一次构建预算。请在「添加目录」勾选「分批建索引」后扫描。");
    }
    if (/workspace disk has less than/.test(detail)) throw new Error("工作区剩余空间不足 512 MiB，已暂停分批扫描。请释放空间后续扫。");
    if (/large source scan is already running/i.test(detail)) throw new Error("分批扫描进行中，请等扫描完成再备份或迁移。");
    if (request.action === "index_agent" && String(error) === "查询已取消。") {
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
      "当前知识库还没有可查询的索引。请在「数据源」添加目录或聊天记录，或从 SQL 编辑器载入预置示例。" :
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
  if (!app.settings.fraud) throw new Error("请在「知识库管理 → SQL 示例数据位置」填写银行合成数据目录。");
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
  $("manifest-field").value = "";
  $("manifest-result").hidden = true;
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
  next.databaseSources = app.settings.databaseSources || [];
  if (!next.workspace) throw new Error("请填写知识库工作区。");
  if (next.model && next.testModel) throw new Error("请选择本地 E5 或测试向量中的一种。");
  const scopeChanged = ["workspace", "source", "extensions", "model", "testModel"].some(key => next[key] !== app.settings[key]);
  const scheduleChanged = scopeChanged || ["watch", "watchMode", "watchInterval"].some(key => next[key] !== app.settings[key]);
  const workspaceChanged = pathKey(next.workspace) !== pathKey(app.settings.workspace);
  if (workspaceChanged) {
    app.publishedWorkspace = null;
    app.libraryStatus = null;
    app.pendingSources.clear();
    app.largeSources.clear();
    void api.invoke("cancel_enrichment").catch(() => {});
    $("workspace-size-output").textContent = "";
    app.sources = [];
    hideEmpty($("index-status"), "点击刷新状态查看当前工作区。");
  }
  if (next.workspace !== app.settings.workspace || next.fraud !== app.settings.fraud) {
    clearWorkspaceOutput();
  }
  app.settings = next;
  if (workspaceChanged) app.resetCloud?.();
  if (workspaceChanged) renderSources([]);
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
  const partitions = [...app.largeSources.values()];
  if (partitions.length) {
    const sum = (key) => partitions.reduce((count,source) => count + source[key],0).toLocaleString();
    list.append(node("dt", "分批索引"), node("dd", `已发布 ${sum("published")} 批 · ${sum("files")} 个文件 · ${sum("objects")} 个知识对象`));
  }
  $("index-status").replaceChildren(list);
}
async function refreshStatus() {
  const workspace = app.settings.workspace;
  const status = await perform({ action: "status", workspace });
  app.libraryStatus = status;
  const { sources } = await perform({ action: "sources", workspace });
  app.largeSources = new Map(sources.some(source => source.sharded)
    ? (await perform({ action: "large_sources", workspace })).map(source => [source.id, source]) : []);
  renderSources(sources);
  statusCard(status);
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
function speechScanSummary(report) {
  return [
    ["speech_windows_inferred", "新转写"],
    ["speech_windows_reused", "复用"],
    ["speech_windows_silent", "静音"],
  ].filter(([key]) => report[key] > 0)
    .map(([key, label]) => `${label} ${report[key]} 段`).join(" · ");
}
function showFailedPaths(panel, report, open = false) {
  if (!report.failed_paths) return;
  const failures = report.failures || [];
  const details = node("details", undefined, "scan-failures");
  details.open = open;
  details.append(node("summary", `未能处理 ${report.failed_paths.toLocaleString()} 个路径`));
  const list = node("ul");
  for (const failure of failures) {
    const row = node("li");
    row.append(node("strong", visiblePath(failure.path)), node("div", failure.reason, "subtle"));
    list.append(row);
  }
  details.append(list);
  if (failures.length < report.failed_paths) details.append(node("p", `仅显示前 ${failures.length.toLocaleString()} 项。`, "subtle"));
  panel.append(details);
}
async function previewSource() {
  const root = $("source-field").value.trim();
  const extensions = $("ext-field").value.trim();
  if (!root) throw new Error("请先选择来源目录。");
  const data = await perform({ action: "preview", root, extensions: extensions || null });
  const types = Object.entries(data.extensions).map(([key, value]) => key + " " + value).join(" · ");
  const panel = $("source-preview");
  panel.replaceChildren(node("strong", `可导入 ${data.selected_files} 个文件 · ${data.selected_bytes.toLocaleString()} 字节`));
  if (types) panel.append(node("p", types));
  if (skipSummary(data)) panel.append(node("p", skipSummary(data), "subtle"));
  if (data.over_byte_budget) {
    const message = `可导入文件总大小超过普通扫描预算 ${data.max_total_bytes / (1024 * 1024)} MiB。可以勾选「分批建索引」。`;
    panel.append(node("p", message));
  }
  showFailedPaths(panel, data);
  notify("预览完成。");
}
function resetConversationSelection(clearFile = true) {
  app.imChoices.clear();
  $("im-list").replaceChildren();
  if (clearFile) $("im-file").value = "";
  $("im-count").textContent = "";
  $("im-reset").hidden = true;
}
async function previewConversations() {
  const file = $("im-file").value.trim();
  if (!file) throw new Error("请选择聊天导出的 JSON 或 JSONL 文件。");
  resetConversationSelection(false);
  const data = await perform({ action: "im_preview", file });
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
function databaseSources(workspace = app.settings.workspace) {
  return (app.settings.databaseSources || []).filter(item => pathKey(item.workspace) === pathKey(workspace));
}
function sourceAction(label, callback) {
  const control = button(label, callback);
  control.dataset.sourceAction = "";
  control.disabled = app.busy;
  return control;
}
async function changeDatabase(path, enabled) {
  const workspace = app.settings.workspace;
  const existing = databaseSources(workspace).find(item => pathKey(item.path) === pathKey(path));
  const entries = (app.settings.databaseSources || []).filter(item => item !== existing);
  if (enabled !== null) entries.push({ path, enabled, workspace });
  if (enabled) {
    const manifests = entries.filter(item => item.enabled && pathKey(item.workspace) === pathKey(workspace)).map(item => item.path);
    await perform({ action: "catalog", workspace, fraud: null }, { manifests });
  }
  app.settings.databaseSources = entries;
  localStorage.setItem(storage, JSON.stringify(app.settings));
  clearQueryOutput();
  renderSources(app.sources);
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
    details.append(node("strong", source.root), node("p", `${source.sharded ? "分批目录" : source.file ? "聊天记录" : "目录"} · ${source.enabled ? "已启用" : "已停用"}`, "subtle"));
    const large = app.largeSources.get(source.source_id);
    if (large) {
      details.append(node("p", largeScanSummary(large), "subtle"));
      if (large.error) details.append(node("p", large.error, "subtle"));
    } else if (source.scan_state) {
      const states = { idle: "尚无扫描记录", scanning: "扫描中", building: "索引构建中", interrupted: "扫描中断", failed: "扫描失败", succeeded: "扫描完成" };
      const entries = [states[source.scan_state] || source.scan_state,
        source.last_success_utc && "最近成功 " + source.last_success_utc, source.pending_jobs > 0 && "待处理 " + source.pending_jobs,
        source.retryable_failures > 0 && "可重试 " + source.retryable_failures];
      details.append(node("p", entries.filter(Boolean).join(" · "), "subtle"));
      if (source.last_error) details.append(node("p", source.last_error, "subtle"));
    }
    const actions = node("div", undefined, "actions");
    if (source.enabled && (large?.published || source.last_success_generation != null)) {
      actions.append(sourceAction("搜索", () => searchSource(source.source_id)));
    }
    if (source.enabled) actions.append(sourceAction("扫描", () => {
      if (source.sharded) {
        enqueueLargeScan(app.settings.workspace, source.source_id, source.root, true);
        return;
      }
      const extensions = app.settings.sourceProfiles?.[sourceKey(app.settings.workspace, source.root)];
      scanWithDialog(source.root, extensions, null, source);
    }));
    const report = app.scanReports.get(sourceKey(app.settings.workspace, source.root));
    if (large) actions.append(button("扫描进度", () => showLargeDialog(large.id, large.root)));
    if (report) actions.append(button("扫描报告", () => showPreviousScan(source.root, report)));
    actions.append(sourceAction(source.enabled ? "停用" : "启用", () => changeSource(source, false)),
      sourceAction("移除索引", () => {
        if (app.busy) return;
        const dialog = $("remove-dialog");
        $("remove-scope").textContent = `工作区：${app.settings.workspace}\n来源：${source.root}\n将移除该来源的文件索引、关系与检索证据。原件会保留。`;
        dialog.returnValue = "";
        dialog.onclose = () => { if (dialog.returnValue === "remove") changeSource(source, true); };
        dialog.showModal();
      }));
    row.append(details, actions);
    list.append(row);
  }
  const databases = databaseSources();
  $("registered-sources").classList.toggle("empty-sources", !sources.length && !databases.length);
  for (const entry of databases) {
    const row = node("div", undefined, "source-row");
    const details = node("div");
    details.append(node("strong", entry.path), node("p", `数据库清单 · ${entry.enabled ? "已启用" : "已停用"}`, "subtle"));
    const actions = node("div", undefined, "actions");
    actions.append(sourceAction(entry.enabled ? "停用" : "启用", () => task("正在更新数据库来源…", async () => {
      await changeDatabase(entry.path, !entry.enabled);
      notify(entry.enabled ? "已停用数据库来源。" : "已启用数据库来源。");
    })), sourceAction("移除", () => task("正在移除数据库来源…", async () => {
      await changeDatabase(entry.path, null);
      notify("已移除数据库登记，清单和数据库中的数据仍保留。");
    })));
    row.append(details, actions);
    list.append(row);
  }
  if (!sources.length && !databases.length) list.append(node("p", "尚未添加数据源。", "subtle"));
  for (const project of projects()) scope.add(new Option("项目 · " + project.name, project.id));
  scope.value = Array.from(scope.options).some(option => option.value === previous) ? previous : "";
  updateSearchScope();
}
function selectSourceForScan(root) {
  const previous = pathKey(root) === pathKey(app.settings.source || "") ? app.settings.extensions : "";
  const saved = app.settings.sourceProfiles?.[sourceKey($("workspace-field").value.trim(), root)];
  $("source-field").value = root;
  $("source-field").dispatchEvent(new Event("input"));
  $("ext-field").value = saved ?? previous ?? "";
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
function projectStorage() { return storage + ".projects." + pathKey(app.settings.workspace); }
function projects() { return JSON.parse(localStorage.getItem(projectStorage()) || "[]"); }
function currentProject() { return projects().find(p => p.id === $("search-source").value); }
function storeProject(project, remove = false, replaceId = project.id) {
  const list = projects().filter(p => p.id !== replaceId);
  if (!remove) list.push(project);
  localStorage.setItem(projectStorage(), JSON.stringify(list));
}
function activeMembers(project) {
  return app.sources.filter(s => s.enabled && project.members.includes(s.source_id));
}
function descriptor(p) {
  const members = activeMembers(p);
  return {id:p.id.slice(8), name:p.name, sources:p.members, paths:members.map(s => s.root),
    ready:members.length > 0 && members.length === p.members.length && members.every(s => !s.sharded)};
}
function renderProject() {
  const p = currentProject();
  app.renderTeam?.(p);
  $("project-name").value = p?.name || "";
  $("project-save").textContent = p ? "保存项目" : "创建项目";
  $("project-new").hidden = $("project-remove").hidden = $("project-collection").hidden = !p;
  const active = p ? activeMembers(p) : [];
  $("project-status").textContent = p ? " · " + p.name + " · 可用来源 " + active.length + "/" + p.members.length + " · 收藏 " + p.refs.length : "";
  const members = $("project-members");
  members.replaceChildren();
  for (const s of app.sources) {
    const label = node("label");
    const mark = node("input");
    mark.type = "checkbox";
    mark.value = s.source_id;
    mark.checked = p ? p.members.includes(s.source_id) : $("search-source").value === s.source_id;
    mark.disabled = !s.enabled && !mark.checked;
    label.append(mark, document.createTextNode(" " + s.root + (s.enabled ? "" : "（已停用）")));
    members.append(label);
  }
  const list = $("project-citations");
  list.replaceChildren();
  if (!p) return;
  const repo = $("dossier-repo");
  const selected = repo.value;
  repo.replaceChildren(new Option("不核对 Git",""));
  for (const source of active.filter(s => !s.file)) repo.add(new Option(source.root,source.source_id));
  if (active.some(s => s.source_id === selected)) repo.value = selected;
  $("dossier-version").hidden = !repo.value;
  $("project-export").disabled = !p.refs.length;
  for (const ref of p.refs) {
    const enabled = active.some(s => s.source_id === ref.source);
    const row = node("div", undefined, "actions");
    if (enabled) row.append(button(ref.label, () => previewEvidence(app.settings.workspace, ref.id, ref.version)));
    else row.append(node("span","来源已移出或停用，无法访问"));
    row.append(button("移出收藏", () => {
      p.refs = p.refs.filter(r => r !== ref);
      storeProject(p);
      renderProject();
    }));
    list.append(row);
  }
}
function selectProject(id) {
  $("search-source").value = id;
  $("search-source").dispatchEvent(new Event("change"));
}
function pinEvidence(item) {
  const p = currentProject();
  if (!p || !activeMembers(p).some(s => s.source_id === item.source.source_id)) return notify("请重新选择项目。", true);
  if (p.refs.some(r => r.id === item.object_id && r.version === item.source.version)) return notify("这条引用已在收藏中。");
  if (p.refs.length >= 100) return notify("每个项目最多收藏 100 条引用。", true);
  p.refs.push({ id:item.object_id, version:item.source.version, source:item.source.source_id,
    label:item.source.path.split(/[\\/]/).pop() + " · 行 " + item.source.start_line + " · v" + item.source.version });
  storeProject(p);
  renderProject();
  notify("已收藏到“" + p.name + "”。");
}
function bindAnswer() {
  const policy = $("answer-method");
  const output = $("answer-output");
  const key = storage + ".answer-policy";
  if (["reuse","off"].includes(localStorage.getItem(key))) policy.value = localStorage.getItem(key);
  policy.onchange = () => localStorage.setItem(key,policy.value);
  $("question").addEventListener("input", () => output.replaceChildren());
  $("search-source").addEventListener("change", () => output.replaceChildren());
  $("method-list").onclick = () => task("正在核对方法的原始依据…", async () => {
    const workspace = app.settings.workspace;
    const scope = $("search-source").value;
    const project = currentProject();
    const sources = project ? activeMembers(project).map(s => s.source_id) : (scope ? [scope] : []);
    if (scope && !sources.length) throw new Error("项目没有可用来源。");
    const args = { action:"methods", workspace, sources };
    const result = await perform(args);
    output.replaceChildren();
    for (const method of result.citations) {
      const row = node("details");
      row.append(node("summary",method.title));
      const proc = method.procedure;
      row.append(node("p",proc.trigger),node("p","证据类型 · " + (proc.evidence_roles || []).join("、")));
      const steps = node("ol");
      for (const step of proc.steps) steps.append(node("li",step));
      row.append(steps,node("p","核对方法 · " + proc.verify));
      for (const [index,ref] of method.evidence.entries()) {
        row.append(button("依据 " + (index+1),() => previewEvidence(workspace,ref.object_id,ref.file_version)));
      }
      row.append(button("停用此方法",() => task("正在停用…", async () => {
        if (workspace !== app.settings.workspace || scope !== $("search-source").value) throw new Error("范围已变更。");
        await perform({...args,withdraw:method.object_id,revision:method.file_version});
        row.remove();
        notify("方法已停用，原件与历史记录仍保留。");
      })));
      output.append(row);
    }
    if (!result.citations.length) output.append(node("p","此范围内还没有可复用的方法。","subtle"));
    notify(result.truncated ? "仅显示最近 30 条方法。" : "已核对可用方法。");
  });
  $("answer-go").onclick = () => {
    const question = $("question").value.trim();
    if (!question) { $("question").focus(); return notify("请先在上方输入问题。",true); }
    if (!app.settings.agentQuery || (app.llm && !app.llm.has_key && app.llm.key_source !== "enterprise")) {
      choosePage("llm");
      return notify("请启用自然语言查询并配置可用的模型。",true);
    }
    const workspace = app.settings.workspace;
    const scope = $("search-source").value;
    const project = currentProject();
    const members = project ? activeMembers(project) : app.sources.filter(s => s.enabled && (!scope || s.source_id === scope));
    if (!members.length) return notify("此范围没有可用来源。",true);
    if (members.some(s => s.sharded)) return notify("分批目录暂不支持逐条回答。请选择普通来源或使用上方检索。",true);
    const sources = scope ? members.map(s => s.source_id) : [];
    output.replaceChildren();
    return task("正在核对证据并补搜缺失内容…", async () => {
      const result = await perform({action:"grounded_answer", question, workspace, sources,
        learn:policy.value === "learn", use_procedures:policy.value !== "off"});
      if (workspace !== app.settings.workspace || scope !== $("search-source").value || question !== $("question").value.trim()) return;
      const learning = {learned:"已学习新方法",updated:"已更新方法",current:"已有适用方法",stopped:"已停用该方法",
        review_required:"未自动保存方法，证据或置信度不足",deferred:"来源变化，本次未保存方法"};
      const used = result.procedures_consulted || [];
      output.append(node("p", ["补搜 " + result.follow_up_searches + " 次",
        ...used.map(p => "参考方法“" + p.title + "”"), learning[result.learning?.status]].filter(Boolean).join(" · "), "subtle"));
      for (const claim of result.claims) {
        if (claim.status !== "supported") {
          output.append(node("p", "未找到充分依据，暂不能确定。", "subtle"));
          continue;
        }
        output.append(node("p",claim.statement));
        for (const ref of claim.evidence) {
          output.append(node("blockquote", ref.quote),
            button((ref.file_name || "原件") + " · v" + ref.file_version + " · 核对原文",
              () => previewEvidence(workspace,ref.object_id,ref.file_version,ref.quote)));
        }
      }
      notify(result.status === "answered" ? "已逐条核对引文。" : "部分问题没有充分依据。");
    },true);
  };
}
function bindDossier() {
  const output = $("dossier-output");
  const repo = $("dossier-repo");
  const reset = () => output.replaceChildren();
  $("search-source").addEventListener("change", () => {
    reset();
    repo.value = "";
    $("dossier-version").hidden = true;
    $("dossier-key").value = "";
    $("dossier-ref").value = "HEAD";
  });
  $("dossier-form").addEventListener("input", reset);
  repo.onchange = () => { $("dossier-version").hidden = !repo.value; };
  $("dossier-form").onsubmit = event => {
    event.preventDefault();
    const p = currentProject();
    if (!p) return;
    const members = activeMembers(p);
    if (!members.length) return notify("请先为该项目启用来源。",true);
    const workspace = app.settings.workspace;
    const query = $("dossier-key").value.trim();
    const revision = $("dossier-ref").value.trim() || "HEAD";
    const root = members.find(s => s.source_id === repo.value)?.root;
    reset();
    return task("正在追踪本地原件并核对版本…", async () => {
      const response = await perform({ action:"dossier",workspace,query,sources:members.map(s => s.source_id),
        repo:root || null,revision:root ? revision : null });
      if (workspace !== app.settings.workspace || currentProject()?.id !== p.id ||
          query !== $("dossier-key").value.trim() || root !== members.find(s => s.source_id === repo.value)?.root ||
          revision !== ($("dossier-ref").value.trim() || "HEAD")) return;
      const git = { matches_revision:"与目标提交内容一致",working_copy_differs:"与目标提交内容有差异",not_in_revision:"目标提交不含此文件" };
      const ci = { reported_pass:"回执记录通过",reported_failure:"回执记录失败",different_or_missing_revision:"回执与目标提交不符或缺少提交号",
        revision_unknown:"未核对提交",missing_suite:"回执缺少测试名称",unverified:"回执待核对" };
      if (response.revision) output.append(node("p","目标提交 " + response.revision));
      for (const note of response.notices) output.append(node("p", "待核对 · 本地资料提到" +
        (note.relation === "retracts" ? "撤回 " : "修订 ") + note.target));
      if (response.truncated) output.append(node("p","候选较多，结果可能不完整。请缩小范围。"));
      if (response.unmatched.length) output.append(node("p","未找到直接依据 · " + response.unmatched.join("、")));
      for (const ref of response.evidence) {
        const row = node("details");
        const meta = ref.metadata;
        row.append(node("summary",[meta.title || ref.source.path.split(/[\\/]/).pop(),meta.year,meta.version,
          meta.doi,meta.pmid,git[ref.git?.state],ci[ref.receipt]].filter(Boolean).join(" · ")));
        row.append(node("p",citation(ref.source),"subtle"),node("blockquote",ref.text),
          button("核对原文",() => previewEvidence(workspace,ref.object_id,ref.source.version)),
          button("收藏到项目",() => pinEvidence(ref)));
        output.append(row);
      }
      notify("已核对 " + response.evidence.length + " 条原件。");
    },true);
  };
}
function confirmProject(action, note) {
  const dialog = $("project-confirm");
  if (dialog.open) return Promise.resolve(false);
  $("project-confirm-title").textContent = action + "？";
  $("project-confirm-note").textContent = note;
  $("project-confirm-accept").textContent = action;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise(resolve => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "accept"), {once:true});
  });
}
function bindProjects() {
  app.renderTeam = bindTeam({ $, api, app, node, button, task, notify, currentProject, descriptor, choosePage, confirmProject });
  const close = p => api.invoke("mcp_server", {request:{action:"close_project",
    project_id:descriptor(p).id, workspace:app.settings.workspace}});
  $("project-editor").addEventListener("submit", event => {
    event.preventDefault();
    if (app.busy) return;
    const p = currentProject() || {id:"project:" + crypto.randomUUID(), refs:[]};
    p.name = $("project-name").value.trim();
    p.members = Array.from($("project-members").querySelectorAll("input:checked"), input => input.value);
    if (!p.name || !p.members.length || p.members.length > 16) return notify("请填写项目名并选择 1 至 16 个来源。", true);
    if (projects().some(other => other.id !== p.id && other.name === p.name)) return notify("项目名称已存在。",true);
    const previous = currentProject();
    const changed = previous && JSON.stringify([...previous.members].sort()) !== JSON.stringify([...p.members].sort());
    task("正在保存项目…", async () => {
      if (changed) {
        if (!await confirmProject("更改项目来源", "将撤销这个项目的所有设备凭据。新范围的交接记录和共享记忆将重新开始。")) return notify("");
        await close(previous);
        p.id = "project:" + crypto.randomUUID();
      }
      storeProject(p, false, previous?.id);
      renderSources(app.sources);
      selectProject(p.id);
      notify(changed ? "已撤销旧项目凭据。请重新邀请成员。" : "项目已保存。上方搜索范围已切换到此项目。");
    });
  });
  $("project-new").onclick = () => { if (!app.busy) selectProject(""); };
  $("project-remove").onclick = () => {
    const p = currentProject();
    if (!p || app.busy) return;
    task("正在撤销项目凭据…", async () => {
      if (!await confirmProject("删除项目并撤销凭据", "将移除“" + p.name + "”及其收藏，并撤销所有项目凭据。原文件和索引会保留。")) return notify("");
      await close(p);
      storeProject(p,true);
      renderSources(app.sources);
      selectProject("");
      notify("项目已移除，项目凭据已撤销。");
    });
  };
  $("project-export").onclick = () => task("正在核对项目中的每条引用…", async () => {
    const p = currentProject();
    const workspace = app.settings.workspace;
    const blocks = ["# " + p.name];
    for (const ref of p.refs) {
      if (!activeMembers(p).some(s => s.source_id === ref.source)) throw new Error("有来源已移出或停用，请先移除对应收藏。");
      const record = await verifyEvidence(workspace,ref.id,ref.version);
      if (record.source.source_id !== ref.source || !record.text?.trim()) throw new Error("引用来源不匹配或原文缺失。");
      blocks.push("## " + citation(record.source) + "\n\n" + ref.id + " v" + ref.version + "\n\n> " + record.text.trim().replaceAll("\n","\n> "));
    }
    if (JSON.stringify(currentProject()) !== JSON.stringify(p) || workspace !== app.settings.workspace) throw new Error("项目已变更，请重试。");
    await clipboard(blocks.join("\n\n"), "已核对并复制项目引文。");
  });
}
async function searchProject(p, query, mode) {
  if (!["lexical","hybrid","vector"].includes(mode)) throw new Error("项目范围支持文本混合、关键词和向量。多模态或会话证据请先选择单个来源。");
  const members = activeMembers(p);
  if (!members.length) throw new Error("此项目没有可用来源，请到数据源页启用。");
  const workspace = app.settings.workspace;
  if (mode !== "lexical" && !app.settings.testModel) await prepareModel(workspace,app.settings.model);
  const results = [];
  for (const s of members) {
    const data = await perform({ action:"search", query, workspace, top_k:8, hops:0, retrieval_mode:mode, source_id:s.source_id });
    if (data.evidence.some(item => item.source.source_id !== s.source_id)) throw new Error("结果超出项目来源范围，已停止展示。");
    results.push(data);
  }
  if (workspace !== app.settings.workspace || currentProject()?.id !== p.id) return;
  const evidence = [];
  for (let rank=0; rank<8; rank++) {
    for (const group of results) if (group.evidence[rank]) evidence.push(group.evidence[rank]);
  }
  renderEvidence({ evidence:evidence.slice(0,24), generation:results[0].generation, stale_sources:results.flatMap(r => r.stale_sources || []) });
  notify("已搜索项目中的 " + members.length + "/" + p.members.length + " 个来源。");
}
function updateSearchScope() {
  renderProject();
  const scoped = Boolean($("search-source").value);
  $("search-range").disabled = scoped;
  $("search-range").title = scoped ? "按单一来源仅检索直接命中。" : "";
}
function clearWorkspaceOutput() {
  app.renderTeam?.(null);
  $("answer-output").replaceChildren();
  $("dossier-output").replaceChildren();
  $("project-citations").replaceChildren();
  app.evidence = [];
  app.searchContext = null;
  app.checked.clear();
  setRelatedSearch();
  app.graphView?.reset();
  $("evidence-generation").textContent = "";
  $("match-status").hidden = true;
  $("copy-context").disabled = true;
  $("search-repair").hidden = true;
  hideEmpty($("evidence"), "输入问题，搜索当前工作区。");
  clearQueryOutput();
}
function changeSource(source, remove) {
  task("正在更新来源索引…", async () => {
    const workspace = app.settings.workspace;
    if (source.enabled) await api.invoke("cancel_enrichment");
    const request = remove ? { action: "source_remove" } : { action: "source_set", enabled: !source.enabled };
    await perform({ ...request, workspace, source_id: source.source_id });
    if (remove) {
      const key = sourceKey(workspace, source.root);
      app.scanReports.delete(key);
      if (app.settings.sourceProfiles) delete app.settings.sourceProfiles[key];
      if (pathKey(app.settings.source) === pathKey(source.root)) {
        app.settings.source = "";
        app.settings.extensions = "";
        selectSourceForScan("");
      }
      localStorage.setItem(storage, JSON.stringify(app.settings));
    }
    clearWorkspaceOutput();
    await refreshStatus();
    if (!remove && !source.enabled && !source.sharded) enqueueEnrichment(workspace, source.root);
    notify(remove ? "已移除该来源的索引，原件仍保留。" : source.enabled ? "已停用来源。" : "已启用来源。");
  });
}
const scanStages = { discover: "正在查找文件", read: "正在核对文件变化", parse: "正在解析并复用已索引文件", transcribe: "正在转写语音并复用已完成片段", publish: "正在构建索引", complete: "正在核对扫描结果" };
function showScanProgress(update) {
  if (!app.activeScan) return;
  const meter = $("scan-meter");
  const position = update.completed ?? 0;
  if (update.total > 0) { meter.max = update.total; meter.value = position; }
  else meter.removeAttribute("value");
  const count = update.total ? ` · ${position.toLocaleString()} / ${update.total.toLocaleString()}` : position ? ` · ${position.toLocaleString()} 项` : "";
  $("scan-stage").textContent = (scanStages[update.stage] || update.stage) + count;
  $("scan-current").textContent = visiblePath(update.path || "");
}
function searchSource(id) {
  if (!app.sources.some(source => source.enabled && source.source_id === id)) return notify("该来源已停用，请先启用。", true);
  $("scan-dialog").close();
  $("large-scan-dialog").close();
  $("search-source").value = id;
  $("search-source").dispatchEvent(new Event("change"));
  choosePage("search");
  $("question").focus();
  $("question").select();
}
function setScanDialogResult(summary, scan, error = false) {
  $("scan-meter").hidden = true;
  $("scan-current").textContent = "";
  $("scan-stage").textContent = error ? "扫描失败" : scan?.failed_paths ? "扫描完成，有路径被跳过" : "扫描完成";
  $("scan-close").textContent = "关闭";
  const panel = $("scan-result");
  panel.replaceChildren(node("p", summary, error ? "scan-error" : ""));
  if (scan) {
    const root = pathKey($("scan-root").textContent);
    const source = app.sources.find(entry => entry.enabled && pathKey(entry.root) === root);
    if (source) panel.append(button("搜索这批资料", () => searchSource(source.source_id), "primary"));
    showFailedPaths(panel, scan, true);
  }
}
function showPreviousScan(root, report) {
  if (app.activeScan) return;
  $("scan-root").textContent = root;
  setScanDialogResult(report.summary, report.scan);
  if (!$("scan-dialog").open) $("scan-dialog").show();
}
function scanWithDialog(root, extensions = "", conversations = null, source = null) {
  return task("正在扫描数据源…", async () => {
    if (!root) throw new Error("请选择要扫描的目录或聊天记录文件。");
    $("scan-close").textContent = "收起";
    $("scan-root").textContent = root;
    $("scan-result").replaceChildren();
    $("scan-meter").hidden = false;
    app.activeScan = true;
    if (!$("scan-dialog").open) $("scan-dialog").show();
    try {
      if (!source && !conversations && !app.sources.some(entry => pathKey(entry.root) === pathKey(root))) {
        const preview = await perform({ action: "preview", root, extensions: extensions || null });
        if (preview.over_byte_budget || preview.selected_files > 2000 || preview.selected_bytes > 128 * 1024 * 1024) {
          const workspace = app.settings.workspace;
          const result = await perform({ action: "large_register", workspace, root, extensions: extensions || null,
            model: app.settings.testModel ? null : app.settings.model || null, test_model: app.settings.testModel });
          await refreshStatus();
          const foreground = $("scan-dialog").open;
          $("scan-dialog").close();
          enqueueLargeScan(workspace,result.source_id,root,foreground);
          notify("目录较大，已自动分批。可在数据源中查看进度。");
          return;
        }
      }
      const report = await indexSource(root, extensions, conversations, source, true);
      setScanDialogResult(report.summary, report.scan);
      if (conversations) resetConversationSelection();
      else if (!source) {
        app.settings.source = root;
        app.settings.extensions = extensions;
        localStorage.setItem(storage, JSON.stringify(app.settings));
      }
    } catch (error) {
      setScanDialogResult(String(error), null, true);
      throw error;
    } finally { app.activeScan = false; }
  });
}

const largeJobsKey = storage + ".large-scans";
function largeScanSummary(status) {
  const phase = { queued: "等待扫描", planning: "正在盘点文件", building: "正在建索引", idle: "扫描完成" }[status.phase] || status.phase;
  const warning = status.free_bytes != null && status.free_bytes < 2 ** 31 ? " · 剩余空间不足 2 GiB，请及时清理" : "";
  return `${phase} · 已发布 ${status.published} 批 · 剩余 ${status.remaining} 批 · ${status.files} 个文件${warning}`;
}
function drawLargeScan() {
  const dialog = app.largeDialog;
  if (!dialog || !$("large-scan-dialog").open) return;
  const status = app.largeWorker?.id === dialog.id ? app.largeWorker.status : app.largeSources.get(dialog.id);
  const update = app.largeWorker?.id === dialog.id ? app.largeWorker.progress : null;
  const meter = $("large-scan-meter");
  const total = app.largeWorker?.id === dialog.id ? app.largeWorker.batchTotal : 0;
  if (total > 0) { meter.max = total; meter.value = Math.max(0,total - status.remaining); }
  else if (status?.phase === "idle") { meter.max = 1; meter.value = 1; }
  else meter.removeAttribute("value");
  const stage = update && update.stage !== "complete" ? scanStages[update.stage] || update.stage : "";
  $("large-scan-root").textContent = dialog.root;
  $("large-scan-stage").textContent = [status ? largeScanSummary(status) : "正在准备本地索引", stage, update?.path].filter(Boolean).join(" · ");
  const panel = $("large-scan-result");
  if (panel.dataset.report !== String(status?.phase) + String(status?.report?.failed_paths) + String(status?.report?.read_files) + String(status?.error)) {
    panel.dataset.report = String(status?.phase) + String(status?.report?.failed_paths) + String(status?.report?.read_files) + String(status?.error);
    panel.replaceChildren();
    if (status?.error) panel.append(node("p", status.error, "scan-error"));
    if (status?.phase === "idle") {
      if (status.published) panel.append(button("搜索这批资料", () => searchSource(status.id), "primary"));
      panel.append(node("p", `本轮读取 ${status.report.read_files} 个变化文件 · 新增 ${status.report.added} · 更新 ${status.report.updated} · 删除 ${status.report.deleted}`));
      const speech = speechScanSummary(status.report);
      if (speech) panel.append(node("p", speech, "subtle"));
    }
    if (status?.report) showFailedPaths(panel,status.report,true);
  }
  $("large-scan-background").textContent = app.largeWorker?.id === dialog.id || app.largeQueue.has(dialog.id) ? "转到后台" : "关闭";
}
function showLargeDialog(id, root) {
  app.largeDialog = { id, root };
  $("large-scan-result").removeAttribute("data-report");
  if (!$("large-scan-dialog").open) $("large-scan-dialog").show();
  drawLargeScan();
}
function persistLargeJobs() {
  const jobs = [...app.largeQueue.values()];
  if (app.largeWorker) jobs.unshift(app.largeWorker);
  localStorage.setItem(largeJobsKey,JSON.stringify(jobs.map(({ workspace,id,root,refresh }) => ({ workspace,id,root,refresh }))));
}
function enqueueLargeScan(workspace, id, root, foreground = false, refresh = true) {
  if (app.largeWorker?.id !== id && !app.largeQueue.has(id)) app.largeQueue.set(id,{ workspace,id,root,refresh });
  if (foreground) showLargeDialog(id,root);
  persistLargeJobs();
  void pumpLargeScans();
}
async function pumpLargeScans() {
  if (app.largeWorker || !app.largeQueue.size) return;
  const job = app.largeQueue.values().next().value;
  app.largeQueue.delete(job.id);
  app.largeWorker = job;
  persistLargeJobs();
  drawLargeScan();
  try {
    const status = await api.invoke("scan_large_source",{ workspace:job.workspace,sourceId:job.id,refresh:job.refresh });
    if (job.workspace === app.settings.workspace) app.largeSources.set(job.id,status);
    job.status = status;
    job.progress = null;
  } catch (error) {
    const status = { id:job.id,root:job.root,published:0,remaining:0,files:0,...app.largeSources.get(job.id),...job.status,error:String(error) };
    if (job.workspace === app.settings.workspace) app.largeSources.set(job.id,status);
    job.status = status;
  } finally {
    app.largeWorker = null;
    persistLargeJobs();
    if (job.workspace === app.settings.workspace) {
      renderSources(app.sources);
      if (app.libraryStatus) statusCard(app.libraryStatus);
    }
    drawLargeScan();
    void pumpLargeScans();
  }
}
function resumeLargeScans() {
  try {
    for (const job of JSON.parse(localStorage.getItem(largeJobsKey) || "[]")) {
      if (job.workspace && job.id && job.root) enqueueLargeScan(job.workspace,job.id,job.root,false,false);
    }
  } catch { localStorage.removeItem(largeJobsKey); }
  for (const status of app.largeSources.values()) {
    if (status.enabled && status.phase !== "idle") enqueueLargeScan(app.settings.workspace,status.id,status.root,false,false);
  }
}
async function indexSource(root, extensions, conversations = null, source = null, showProgress = false) {
  const config = app.settings;
  // Rescans use the model already published in this workspace.
  const reusingModel = Boolean(source?.last_success_generation != null || (source && app.publishedWorkspace));
  if (showProgress) showScanProgress({ stage: reusingModel ? "正在打开现有索引" : "正在准备语义索引模型，首次使用可能需要下载 E5", path: root });
  const model = reusingModel || config.testModel ? null : await prepareModel(config.workspace, config.model, true);
  const report = await perform({
    action: "ingest", workspace: config.workspace, root, file: Boolean(source?.file || conversations),
    extensions: extensions || null, model, test_model: !reusingModel && config.testModel,
    im_conversations: conversations, expected_source_id: source?.source_id ?? null,
  }, { scanProgress: showProgress });
  const { added, updated, moved, deleted, unchanged } = report.scan;
  const summary = [`新增 ${added} · 更新 ${updated} · 移动 ${moved} · 删除 ${deleted} · 未变化 ${unchanged}`, speechScanSummary(report.scan), skipSummary(report.scan)].filter(Boolean).join("\n");
  const result = { summary, scan: report.scan, generation: report.generation, reused: report.reused_generation };
  await refreshStatus();
  const registered = app.sources.find(source => source.source_id === report.source_id);
  const registeredPath = registered?.root || root;
  const key = sourceKey(config.workspace, registeredPath);
  app.scanReports.set(key, result);
  if (!report.reused_generation) enqueueEnrichment(config.workspace, registeredPath);
  if (showProgress) void refreshHostConnection(true);
  app.settings.sourceProfiles ||= {};
  app.settings.sourceProfiles[key] = extensions || "";
  localStorage.setItem(storage, JSON.stringify(app.settings));
  renderSources(app.sources);
  if (showProgress) notify(`已扫描 ${registeredPath}\n${summary}${report.scan.failed_paths ? `\n跳过 ${report.scan.failed_paths} 个路径，详见扫描报告。` : ""}`);
  return result;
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
      status.textContent = `已处理 ${report.objects} 个片段 · ${report.claims || 0} 条有原文支持的知识记录${report.remaining ? " · 还有片段待处理" : ""}`;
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
        const workspace = app.settings.workspace;
        const profiles = app.settings.sourceProfiles || {};
        const sources = app.sources.filter(source => source.enabled && (source.sharded || Object.hasOwn(profiles, sourceKey(workspace, source.root))));
        let completed = 0;
        const failures = [];
        for (const source of sources) {
          if (source.sharded) { enqueueLargeScan(workspace,source.source_id,source.root,false); continue; }
          status.textContent = `正在维护 ${source.root}`;
          try {
            await indexSource(source.root, profiles[sourceKey(workspace, source.root)], null, source);
            completed++;
          } catch (error) { failures.push(`${source.root} · ${String(error)}`); }
        }
        app.lastMaintenance = [new Date().toLocaleTimeString(), `已维护 ${completed} 个来源`, ...failures].join(" · ");
        notify("");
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
  const ready = enabled.filter(s => s.sharded || Object.hasOwn(profiles, sourceKey(workspace, s.root)));
  const sources = ready.map(s => ({ id: s.source_id, root: s.root, file: s.file }));
  const paths = new Map(ready.map(s => [s.source_id, s.root]));
  try {
    const changes = await api.invoke("observe_sources", { sources, takeChanges: !app.busy });
    if (epoch !== app.maintenanceEpoch) return;
    for (const id of changes.changed) app.pendingSources.add(id);
    for (const id of app.pendingSources) if (!paths.has(id) || changes.unavailable.includes(id)) app.pendingSources.delete(id);
    const notices = [ready.length ? `监控 ${ready.length - changes.unavailable.length} 个来源` : "暂无可监控来源"];
    if (enabled.length > ready.length) notices.push(`${enabled.length - ready.length} 个来源需先手动扫描一次，确认文件类型`);
    if (changes.unavailable.length) notices.push(`来源不可用，保留现有索引：${changes.unavailable.map(id => paths.get(id)).join("、")}`);
    const warning = changes.warnings[0];
    if (warning) notices.push(warning + "。可改用定时增量扫描。");
    const id = [...app.pendingSources].find(id => id !== app.largeWorker?.id);
    if (id && !app.busy) {
      app.pendingSources.delete(id);
      const root = paths.get(id);
      if (ready.find(source => source.source_id === id)?.sharded) {
        enqueueLargeScan(workspace,id,root,false);
        return;
      }
      setBusy(true);
      status.textContent = `正在增量扫描 ${root}`;
      try {
        const { scan, summary, generation, reused } = await indexSource(root, profiles[sourceKey(workspace, root)], null, ready.find(source => source.source_id === id));
        app.lastMaintenance = `${new Date().toLocaleTimeString()} ${reused ? "索引无变化" : `已发布第 ${generation} 代`} · ${summary.replaceAll("\n", " · ")}${scan.failed_paths ? ` · 跳过 ${scan.failed_paths} 个路径` : ""}`;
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
  const visual = source.visual;
  let media = "";
  if (visual?.type === "video_frame") {
    const seconds = (visual.timestamp_ms / 1000).toFixed(3);
    media = visual.shot ? `镜头 · ${(visual.shot[0] / 1000).toFixed(2)}–${(visual.shot[1] / 1000).toFixed(2)} 秒 · 预览 ${seconds} 秒` : `视频帧 · ${seconds} 秒`;
  } else if (["video_subtitle", "external_subtitle", "transcript"].includes(visual?.type)) {
    const kind = visual.type === "external_subtitle" ? "外置字幕 " + visual.name :
      visual.type === "transcript" ? "本地转写" : "内嵌字幕";
    media = `${kind} · ${(visual.start_ms / 1000).toFixed(2)}–${(visual.end_ms / 1000).toFixed(2)} 秒`;
  } else if (visual?.tile) {
    const [x, y, width, height] = visual.tile;
    media = `图像区域 · (${x}, ${y}) · ${width} × ${height}`;
  } else if (visual) {
    media = `整张图像 · ${visual.width} × ${visual.height}`;
  }
  const lines = source.start_line && !visual
    ? `第 ${source.start_line}${source.end_line !== source.start_line ? `–${source.end_line}` : ""} 行`
    : "";
  const location = [media, source.page ? `第 ${source.page} ${source.offset_basis === "office-pptx-slide-utf8-v1" ? "张幻灯片" : "页"}` : null, lines, source.message_id ? `消息 ${source.message_id}` : null].filter(Boolean).join(" · ");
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
    if (record.source.visual?.type === "transcript") {
      const audio = await perform({ action: "audio_evidence", workspace, object_id: id, file_version: version });
      $("evidence-audio").src = `data:audio/wav;base64,${audio.audio_base64}`;
      $("evidence-audio").hidden = false;
    }
    if (record.source.visual && !record.source.visual.audio_only) {
      const request = { action: "visual_evidence", workspace, object_id: id, file_version: version };
      const image = await perform(request);
      $("evidence-image").src = `data:image/jpeg;base64,${image.image_base64}`;
      $("evidence-image").hidden = false;
      const form = $("visual-question");
      form.hidden = false;
      form.onsubmit = async (event) => {
        event.preventDefault();
        const question = $("visual-question-input").value.trim();
        if (!question) return;
        const button = $("send-visual");
        const result = $("visual-answer");
        button.disabled = true;
        result.textContent = "正在核对证据并请求模型…";
        try {
          const response = await perform({ ...request, question });
          if (form.onsubmit === submit) result.textContent = response.answer;
        } catch (error) {
          if (form.onsubmit === submit) result.textContent = String(error);
        } finally {
          if (form.onsubmit === submit) button.disabled = false;
        }
      };
      const submit = form.onsubmit;
    }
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
  if ($("retrieval-mode").value !== "vision") app.graphView?.add(data.evidence || [], !$("search-source").value);
  const offset = append ? app.evidence.length : 0;
  app.evidence = append ? app.evidence.concat(data.evidence) : data.evidence;
  $("multi-visual-open").hidden = !app.evidence.some(item => item.source.visual && !item.source.visual.audio_only);
  if (!append) app.checked.clear();
  const query = app.searchQuery.toLowerCase().trim();
  const identifiers = query.match(/[a-z0-9]+(?:[_-][a-z0-9]+)+/g) || [];
  const containsQuery = item => {
    const excerpt = item.excerpt?.toLowerCase();
    if (!excerpt || !query || item.depth > 0) return false;
    if (identifiers.length) {
      const tokens = new Set(excerpt.match(/[a-z0-9_-]+/g));
      return identifiers.every(id => tokens.has(id));
    }
    return excerpt.includes(query);
  };
  if (!append) {
    const direct = data.evidence.findIndex(containsQuery);
    if (direct >= 0) app.checked.add(direct);
    const hint = $("match-status");
    hint.hidden = !data.evidence.length || direct >= 0;
    hint.textContent = identifiers.length
      ? "返回的摘录中没有完整匹配该代号的原文。以下仅为相似资料，请核对后再引用。"
      : "以下是可能相关的资料，请核对原文后选择要引用的内容。";
  }
  app.searchGeneration = data.generation;
  const stale = data.stale_sources?.length;
  const decision = app.searchContext?.citations.find(item => item.decision)?.decision;
  const states = { confirmed: "已确认", withdrawn: "已撤回，后续待确认", conflict: "同日记录冲突", pending: "证据待核对" };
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
    include.setAttribute("aria-label", `将证据 ${index + 1} 加入引用`);
    include.addEventListener("change", () => {
      if (include.checked) app.checked.add(index);
      else app.checked.delete(index);
      $("copy-context").disabled = !app.checked.size;
    });
    const details = node("div");
    const mediaRelation = { REFERENCES_MEDIA: "引用媒体", REFERENCED_BY: "被原文引用",
      ALIGNED_MEDIA: "同一视频时间段", ADJACENT_TRANSCRIPT: "相邻语音片段", TARGET_MATCH: "定向检索命中" };
    const title = item.source.path.split(/[\\/]/).pop();
    const origin = containsQuery(item) ? "原文匹配" : mediaRelation[item.relation] || (item.depth ? "关联资料" : "相关资料");
    details.append(node("strong", title + " · " + origin),
      node("p", citation(item.source), "evidence-path"));
    if (item.excerpt) details.append(node("p", item.excerpt));
    if (item.path?.length) {
      const trace = node("details");
      trace.append(node("summary", "查看关联依据"));
      for (const step of item.path) {
        const label = mediaRelation[step.relation] || step.relation;
        const confidence = typeof step.confidence === "number" ? ` · 置信度 ${step.confidence.toFixed(2)}` : "";
        trace.append(button(label + confidence,
          () => previewEvidence(app.settings.workspace, step.evidence_id, step.evidence_version)));
      }
      details.append(trace);
    }
    const actions = node("div", undefined, "evidence-actions");
    actions.append(button("核对原文", () => previewEvidence(app.settings.workspace, item.object_id, item.source.version), "secondary"));
    if (item.excerpt?.trim()) actions.append(button("复制引用", () => copyContext([index])));
    if (currentProject() && item.excerpt?.trim()) actions.append(button("收藏到项目", () => pinEvidence(item)));
    row.append(include, details, actions);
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
  const partitioned = source ? app.largeSources.has(source) : [...app.largeSources.values()].some(entry => entry.enabled && entry.published > 0);
  app.searchQuery = query;
  const mode = $("retrieval-mode").value;
  const project = currentProject();
  if (project) return task("正在按来源搜索项目…", () => searchProject(project,query,mode));
  if (mode === "multimodal") return task("正在合并文字、画面和已验证的关系…", async () => {
    $("search-repair").hidden = true;
    const range = $("search-range").value;
    const result = await perform({
      action: "multimodal_search", workspace: app.settings.workspace, query, source_id: source,
      graph: { small: "off", medium: "media", large: "all" }[range],
      llm: $("multimodal-llm").value,
    });
    renderEvidence(result);
    const notes = [];
    if (result.stats.vision_status === "no_index") notes.push("当前范围没有视觉索引，可在数据源页更新。");
    if (result.stats.vision_status === "unavailable") notes.push("视觉模型暂不可用，已返回能够核对的其他证据。");
    if (result.stats.rerank_status === "fallback") notes.push("LLM 重排未完成，已使用本机排序。");
    if (result.stats.rerank_status === "text_fallback") notes.push("带图重排未完成，已用文字节选重排。");
    notify(notes.join("\n"));
  });
  if (mode === "vision") return task("正在本机匹配画面…", async () => {
    $("search-repair").hidden = true;
    const result = await perform({ action: "vision", query, workspace: app.settings.workspace, source_id: source });
    renderEvidence(result);
    if (!result.evidence.length) hideEmpty($("evidence"), "没有找到已建视觉索引的证据。请在数据源页更新视觉索引。");
    notify("");
  });
  const range = $("search-range").value;
  const request = !source && mode !== "prepared" && !partitioned
    ? { action: "related", query, workspace: app.settings.workspace, retrieval_mode: mode,
        ...searchRange[range] }
    : { action: "search", query, workspace: app.settings.workspace, top_k: 8,
        hops: (!source && mode === "prepared") || partitioned ? { small: 0, medium: 1, large: 2 }[range] : 0,
        retrieval_mode: mode, source_id: source };
  return task(repair ? "正在补建本地索引，完成后重新检索…" : "正在检索证据…", async () => {
    if (repair) {
      if (!app.settings.testModel) await prepareModel(request.workspace, app.settings.model);
      await perform({ action: "repair", workspace: request.workspace });
      await refreshStatus();
    }
    $("search-repair").hidden = true;
    try {
      if (mode !== "lexical" && !app.settings.testModel && !repair && !partitioned) {
        notify("正在准备本地语义模型…");
        await prepareModel(request.workspace, app.settings.model);
        notify("正在检索证据…");
      }
      const result = await perform(request);
      app.searchQuery = query;
      if (request.action === "related") renderRelated(result, request);
      else renderEvidence(result);
      if (!source && (!partitioned || app.publishedWorkspace)) {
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
function copyContext(single = null) {
  const indices = single || Array.from(app.checked).sort((a, b) => a - b);
  return task("正在逐条核对所选证据与关联依据…", async () => {
    const selected = [];
    const chosen = new Set(indices.map(index => app.evidence[index].object_id));
    const compiled = app.searchContext;
    const useCompiled = !single && compiled?.citations.length &&
      compiled.citations.every(item => chosen.has(item.context_for || item.object_id));
    const verified = new Map();
    const immutableWorkspace = app.settings.workspace;
    const partitioned = [...app.largeSources.values()].some(source => source.enabled && source.published);
    let generation = null;
    const check = async (id, version) => {
      const key = JSON.stringify([id, version]);
      if (!verified.has(key)) verified.set(key, await verifyEvidence(immutableWorkspace, id, version));
      const record = verified.get(key);
      if (!partitioned && generation !== null && record.generation !== generation) throw new Error("核对期间索引已更新，请重新检索。");
      generation = record.generation;
      return record;
    };
    for (const i of indices) {
      const item = app.evidence[i];
      const record = await check(item.object_id, item.source.version);
      if (!partitioned && item.depth > 0 && record.generation !== app.searchGeneration) throw new Error("关联索引已更新，请重新检索后复制。");
      await check(item.root_id, item.root_version);
      await check(item.relation_evidence_id, item.relation_evidence_version);
      for (const step of item.path || []) {
        await check(step.from_id ?? step.from, step.from_version);
        await check(step.to_id ?? step.to, step.to_version);
        await check(step.evidence_id, step.evidence_version);
      }
      const excerpt = record.excerpt ?? record.text;
      if (!excerpt?.trim()) throw new Error("当前对象缺少可复制的正文。");
      const fragment = compiled?.citations.find(c => c.object_id === item.object_id && c.file_version === item.source.version);
      if (!useCompiled && fragment?.message) {
        const m = fragment.message;
        const bytes = new TextEncoder().encode(record.text ?? excerpt);
        const quoted = new TextDecoder("utf-8", {fatal:true}).decode(bytes.slice(fragment.start_byte, fragment.end_byte));
        if (quoted !== fragment.excerpt) throw new Error("聊天原句已变化，请重新搜索。");
        const location = [m.conversation, m.speaker || m.role, m.time || "", m.message_id || ""].join(" · ");
        selected.push("[" + item.object_id + " v" + fragment.file_version + " " + fragment.start_byte + "–" + fragment.end_byte + "] " + location + "\n" + quoted);
        continue;
      }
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
    if (partitioned) {
      for (const key of verified.keys()) {
        const [id, version] = JSON.parse(key);
        await verifyEvidence(immutableWorkspace, id, version);
      }
    } else {
      const status = await perform({ action: "status", workspace: immutableWorkspace });
      if (status.active_generation !== generation) throw new Error("核对期间索引已更新，请重新检索。");
    }
    const text = useCompiled ? compiled.text.trimEnd() : selected.join("\n\n");
    await clipboard(`检索代际 ${app.searchGeneration}\n\n${text}`, "已核对并复制所选内容与出处。");
  });
}
function bind() {
  for (const [id, field] of [["add-folder","source-field"], ["add-chat","im-file"], ["add-db","manifest-field"]]) {
    $(id).onclick = () => {
      $(field).closest("section").scrollIntoView({block:"start"});
      $(field).focus();
    };
  }
  document.addEventListener("keydown", event => {
    if (event.ctrlKey && event.key.toLowerCase() === "k" && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      choosePage("search");
      $("question").focus();
      $("question").select();
    }
  });
  bindStorage({ $, api, app, node, button, clipboard, confirmProject });
  bindRemote({ $, api, node, button, task, perform, notify, storage, clipboard });
  app.refreshMcpServer = bindMcpServer({ $, api, node, button, clipboard, visiblePath, teamProjects: () => projects().map(descriptor), currentWorkspace: () => app.settings.workspace });
  app.graphView = bindKnowledgeGraph({
    $,
    openProof: item => previewEvidence(app.settings.workspace, item.id, item.version),
    expand: async item => {
      let records;
      await task("正在展开此节点…", async () => {
        const partitioned = [...app.largeSources.values()].some(source => source.enabled && source.published);
        if (partitioned) await verifyEvidence(app.settings.workspace, item.id, item.version);
        else if (!app.settings.testModel) await prepareModel(app.settings.workspace, app.settings.model);
        const scope = searchRange[$("search-range").value];
        const reply = await perform({ action: "search", workspace: app.settings.workspace,
          query: app.searchQuery, focus_object: item.id, retrieval_mode: "guided", hops: 2, top_k: scope.page_size });
        if (!partitioned && reply.generation !== app.searchGeneration) throw new Error("索引已更新，请重新检索再继续展开。");
        records = reply.evidence;
        notify("");
      });
      return records;
    }
  });
  $("more-related").addEventListener("click", loadRelated);
  $("speech-prepare").addEventListener("click", () => task("正在准备本地语音模型…", async () => {
    const status = $("speech-status");
    status.textContent = "正在校验本地模型文件，首次需要下载。";
    try {
      await perform({ action: "speech_prepare" });
      status.textContent = "本地转写可用。扫描录音或无字幕视频即可建立文字索引。";
      notify("");
    } catch (error) {
      status.textContent = String(error);
      throw error;
    }
  }));
  $("vision-index").addEventListener("click", () => task("正在准备本地视觉模型并更新索引…", async () => {
    const status = $("vision-index-status");
    status.textContent = "正在处理。首次需要下载模型，后续复用已计算的向量。";
    try {
      const report = await perform({ action: "vision", workspace: app.settings.workspace });
      status.textContent = [`新增 ${report.indexed} 项，复用 ${report.reused} 项，失败 ${report.failed} 项`, ...report.errors].join("\n");
      notify("");
    } catch (error) {
      status.textContent = String(error);
      throw error;
    }
  }));
  const multiDialog = $("multi-visual-dialog");
  $("multi-visual-open").addEventListener("click", () => {
    const sourceList = $("multi-visual-sources");
    const choices = app.evidence.filter(item => item.source.visual && !item.source.visual.audio_only).slice(0, 20);
    const workspace = app.settings.workspace;
    sourceList.replaceChildren(...choices.map((item, index) => {
      const check = node("input");
      check.type = "checkbox";
      check.checked = index < 4;
      check.value = String(index);
      const label = node("label", undefined, "check");
      label.append(check, node("span", citation(item.source)));
      return label;
    }));
    $("multi-visual-question").value = $("question").value.trim();
    const result = $("multi-visual-result");
    result.replaceChildren();
    const form = $("multi-visual-form");
    const submit = async event => {
      event.preventDefault();
      const chosen = [...sourceList.querySelectorAll("input:checked")].map(input => choices[Number(input.value)]);
      if (chosen.length < 1 || chosen.length > 4) {
        result.textContent = "请选择 1 到 4 张证据。";
        return;
      }
      const question = $("multi-visual-question").value.trim();
      if (!question) return;
      $("multi-visual-send").disabled = true;
      result.textContent = "正在核对并发送所选证据…";
      try {
        const response = await perform({ action: "visual_ask", workspace, question,
          references: chosen.map(item => [item.object_id, item.source.version]) });
        if (form.onsubmit !== submit) return;
        result.replaceChildren(...response.claims.map(claim => {
          const entry = node("div");
          entry.append(node("p", claim.text));
          for (const source of claim.sources) entry.append(button(citation(source.source), () => {
            multiDialog.close();
            return previewEvidence(workspace, source.object_id, source.file_version);
          }, "text-button"));
          return entry;
        }));
      } catch (error) {
        if (form.onsubmit === submit) result.textContent = String(error);
      } finally {
        if (form.onsubmit === submit) $("multi-visual-send").disabled = false;
      }
    };
    form.onsubmit = submit;
    multiDialog.showModal();
  });
  multiDialog.addEventListener("close", () => {
    $("multi-visual-form").onsubmit = null;
    $("multi-visual-send").disabled = false;
    $("multi-visual-result").replaceChildren();
  });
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
  $("scan-close").addEventListener("click", () => $("scan-dialog").close());
  void window.__TAURI__.event.listen("scan-progress", ({ payload }) => showScanProgress(payload)).catch(error => notify(String(error), true));
  $("large-scan-background").addEventListener("click", () => $("large-scan-dialog").close());
  void window.__TAURI__.event.listen("large-scan-progress",({payload}) => {
    if (app.largeWorker) { app.largeWorker.progress = payload; drawLargeScan(); }
  });
  void window.__TAURI__.event.listen("large-scan-status",({payload}) => {
    if (app.largeWorker?.id !== payload.id) return;
    app.largeWorker.status = payload;
    app.largeWorker.batchTotal = Math.max(app.largeWorker.batchTotal || 0,payload.remaining);
    if (app.largeWorker.workspace === app.settings.workspace) {
      app.largeSources.set(payload.id,payload);
      renderSources(app.sources);
    }
    drawLargeScan();
  });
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
    await clipboard(await response.text(), "已复制模板。请替换主机、数据库、用户名、密码和表，再保存为 .kb-engines.json 文件。");
  }));
  for (const id of ["watch-field", "watch-mode", "watch-interval"]) $(id).addEventListener("change", applyMonitoringSettings);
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
  $("manifest-add").addEventListener("click", () => task("正在核对数据库清单…", async () => {
    const path = $("manifest-field").value.trim();
    if (!path) throw new Error("请选择数据库清单文件。");
    await changeDatabase(path, true);
    $("manifest-field").value = "";
    $("manifest-result").hidden = false;
    $("manifest-result").textContent = "已登记。运行统一 SQL 时会连接数据库。";
    notify("");
  }));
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
        app.settings.databaseSources.push(...databaseSources(workspace).map(entry => ({ ...entry, workspace: backup })));
        localStorage.setItem(storage + ".projects." + pathKey(backup), JSON.stringify(projects()));
        $("workspace-field").value = backup;
        saveSettings();
        await refreshStatus();
        void refreshHostConnection(true);
        $("copy-workspace-result").textContent = `已切换到 ${backup} · 第 ${report.generation} 代 · 核对 ${report.verified_files} 个文件。旧工作区保留在 ${workspace}。`;
        notify("");
        return;
      }
      if (restore) {
        localStorage.setItem(storage + ".projects." + pathKey(workspace), JSON.stringify(report.desktop_projects || []));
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
  $("im-reset").addEventListener("click", () => resetConversationSelection());
  $("im-file").addEventListener("input", () => resetConversationSelection(false));
  $("source-field").addEventListener("input", () => {
    app.sourceWorkspace = pathKey($("workspace-field").value.trim());
  });
  $("workspace-field").addEventListener("input", discardForeignSource);
  for (const id of ["source-field", "ext-field", "workspace-field"]) {
    $(id).addEventListener("input", () => $("source-preview").replaceChildren());
  }
  $("ingest").addEventListener("click", () => {
    const root = $("source-field").value.trim();
    const extensions = $("ext-field").value.trim();
    const exists = app.sources.find(source => pathKey(source.root) === pathKey(root));
    if (exists?.sharded) return enqueueLargeScan(app.settings.workspace,exists.source_id,exists.root,true);
    if (!$("large-directory").checked) return scanWithDialog(root,extensions);
    return task("正在登记分批目录…", async () => {
      if (!root) throw new Error("请选择要扫描的目录。");
      const workspace = app.settings.workspace;
      const { source_id } = await perform({ action:"large_register", workspace, root, extensions:extensions || null,
        model:app.settings.testModel ? null : app.settings.model || null, test_model:app.settings.testModel });
      await refreshStatus();
      enqueueLargeScan(workspace,source_id,root,true);
      notify("");
    });
  });
  $("im-ingest").addEventListener("click", () => {
    const selection = selectedConversations();
    if (!selection.length) return notify("请先预览会话，并至少选择一个要导入的会话。", true);
    return scanWithDialog($("im-file").value.trim(), "", selection);
  });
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
  bindAnswer();
  bindDossier();
  bindProjects();
  $("search-form").addEventListener("submit", (event) => {
    event.preventDefault();
    searchEvidence();
  });
  $("search-repair").addEventListener("click", () => searchEvidence(true));
  $("retrieval-mode").addEventListener("change", () => {
    $("multimodal-options").hidden = $("retrieval-mode").value !== "multimodal";
  });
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
    $("evidence-image").hidden = true;
    $("evidence-image").removeAttribute("src");
    $("evidence-audio").pause();
    $("evidence-audio").removeAttribute("src");
    $("evidence-audio").load();
    $("evidence-audio").hidden = true;
    $("visual-question").onsubmit = null;
    $("visual-question").hidden = true;
    $("visual-question").reset();
    $("visual-answer").textContent = "";
    $("send-visual").disabled = false;
  });
  $("copy-context").addEventListener("click", () => copyContext());
}
async function loadLibrary() {
  try {
    const status = await refreshStatus();
    return Boolean(status.active_generation || [...app.largeSources.values()].some(source => source.enabled && source.published));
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
  const { agentKey: legacyKeyFile, agentModel: legacyModel, engineManifest: legacyManifest, ...localSettings } = existing;
  app.settings = {
    workspace: app.defaults.workspace, fraud: app.defaults.fraud, model: app.defaults.model,
    source: "", extensions: "", watch: true, testModel: false, agentQuery: true, agentMaintain: true, ...localSettings,
    watchMode: ["scan", "events"].includes(localSettings.watchMode) ? localSettings.watchMode : "events",
    watchInterval: ["60", "300", "900", "3600"].includes(localSettings.watchInterval) ? localSettings.watchInterval : "60",
  };
  app.settings.databaseSources ||= legacyManifest ? [{ path: legacyManifest, workspace: app.settings.workspace, enabled: true }] : [];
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
    resumeLargeScans();
  }
}
start().catch((error) => notify(String(error), true));

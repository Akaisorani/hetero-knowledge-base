import { bindInsights } from "./insights.js";
import { tr, initLanguage, bilingualError } from "./language.js";
import { bindWindowClose } from "./window-close.js";
import { bindGuides } from "./domain-guides.js";
import { bindMemoryTopics } from "./memory-topics.js";
import { createHostConnection } from "./host-connection.js";
import { bindQueryPlan } from "./query-plan.js";
import { bindComputeSettings } from "./compute-settings.js";
import { bindSynthesis, previewAnswerSetting } from "./synthesis.js";
import { initAppearance, showPageTitle } from "./appearance.js";
import { decorateResult } from "./result-format.js";
import { bindStorage } from "./storage.js";
import { bindCloudServer } from "./cloud-server.js";

import { bindKnowledgeGraph } from "./knowledge-graph.js";
import { bindUpdates } from "./updates.js";
import { bindLocalModels } from "./local-models.js";
import { bindLinks } from "./links.js";
import { bindModelProviders } from "./model-providers.js";
import { bindMarket } from "./market.js";
import { bindConnectors } from "./connectors.js";
const api = window.__TAURI__?.core;
const $ = (id) => document.getElementById(id);
const storage = "hetero-kb.settings.v03";
const visiblePath = (value) => typeof value === "string" ? value.replace(/^\\\\\?\\UNC\\/i, "\\\\").replace(/^\\\\\?\\(?=[a-z]:\\)/i, "") : value;
const pathKey = (value) => visiblePath(value).replaceAll("/", "\\").replace(/[\\]+$/, "").toLowerCase();
const sourceKey = (workspace, root) => `${pathKey(workspace)}|${pathKey(root)}`;
const app = {
  settings: {}, defaults: null, page: "library", output: "plan", busy: false, sources: [], imChoices: new Map(), libraryStatus: null,
  example: "demo",
  result: null, resultPage: 0, evidence: [], checked: new Set(), searchGeneration: null, searchContext: null,
  relatedSearch: null, graphView: null, searchQuery: "",
  llm: null, llmKeyFile: null, restoringRange: true,
  domainWorkspace: null,
  domainLoad: null,
  maintenanceTimer: null, lastMaintenance: "",
  hostTab: "dsh", enrichQueue: [], enrichTimer: null, enrichRunning: false,
  maintenanceEpoch: 0, pendingSources: new Set(), hostConnection: null, sourceWorkspace: "",
  scanReports: new Map(), activeScan: false,
  withBatchYield, batchHolds: 0, taskLabels: new Map(),
  largeSources: new Map(), largeQueue: new Map(), largeWorker: null, largeDialog: null,
};

initLanguage(app);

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
  banner.textContent = error ? bilingualError(message, "操作失败，请检查输入和运行环境。") : message;
  banner.hidden = !message;
  banner.classList.toggle("error", error);
}
function showPage(page) {
  app.page = page;
  showPageTitle(page);
  for (const key of ["sql", "search", "library", "sources", "plugins", "market", "remote", "llm", "general"]) $(key + "-page").hidden = key !== page;
  document.querySelectorAll(".nav-item").forEach((item) => {
    item.classList.toggle("active", item.dataset.page === page);
    if (item.dataset.page === page) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
}
function choosePage(page, startup = false) {
  if (app.page !== page && !app.busy) notify("");
  showPage(page);
  localStorage.setItem(storage + ".page", page);
  if (page === "library") void app.refreshComputeDevice?.();
  if (page === "general") void app.localModels?.refresh();
  if (page === "llm") void app.providers?.refresh();
  if (page === "llm" && app.domainWorkspace !== app.settings.workspace) void loadDomainContext();
  if (!startup && page === "plugins" && app.settings.workspace) void refreshHostConnection(true);
  if (!startup && ["plugins","library","remote","search"].includes(page)) void app.refreshLinks?.();
  if (page === "market") void app.refreshMarket?.();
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
  value = !!(value || app.maintaining || app.reading);
  app.busy = value;
  document.querySelector("main").setAttribute("aria-busy", String(value));
  $("cancel").hidden = !(value && cancellable === true);
  $("sql").readOnly = value;
  for (const id of ["plan-button", "run-button", "demo-create", "refresh", "save-settings", "repair", "reembed", "ingest", "discover-formats", "metadata-only", "preview-source", "example", "use-workspace", "ask-button", "copy-catalog", "sql-params", "search-source", "retrieval-mode", "start-workspace-move", "workspace-size", "watch-field", "watch-mode", "watch-interval", "git-add","git-titles","git-limit","manifest-add", "manifest-select", "engine-template", "im-ingest"]) {
    $(id).disabled = value;
  }
  for (const id of ["workspace-field", "source-field", "ext-field", "im-file", "manifest-field","exclude-field","git-root","git-exclude"]) $(id).readOnly = value;
  document.querySelectorAll('[data-folder="workspace-field"], [data-folder="source-field"]').forEach(item => { item.disabled = value; });
  document.querySelectorAll("[data-source-action]").forEach(item => { item.disabled = value; });
  hostButtons();
  $("search-form").querySelector("button[type=submit]").disabled = value;
  $("search-repair").disabled = value;
  $("ask-button").disabled = value || !app.settings.agentQuery;
  $("answer-go").disabled = value;
  $("answer-method").disabled = value || !!(app.libraryRange && !$("search-source").value);
  $("im-choose").disabled = value;
  $("im-preview").disabled = value;
  $("im-reset").disabled = value;
  updateScanMode();
  $("im-list").querySelectorAll("input").forEach(input => { input.disabled = value; });
  for (const field of $("llm-form").elements) field.disabled = value;
  for (const field of $("market-form").elements) field.disabled = value;
  updateDomainControls();
  for (const field of $("workspace-copy-form").elements) field.disabled = value;
  if (app.maintaining && !app.reading) {
    for (const id of ["plan-button","run-button","search-source","retrieval-mode","sql-params","answer-go"]) $(id).disabled=false;
    $("sql").readOnly=false;
    $("ask-button").disabled=!app.settings.agentQuery;
    $("search-form").querySelector("button[type=submit]").disabled=false;
  }
  app.onTasksChanged?.();
}
// Registration and the start of a partition both briefly lease the parent
// catalog. Only retry the explicit pre-write lock rejection, never lost replies.
async function withWriterRetry(operation) {
  for (let attempt = 0; ; attempt++) {
    try { return await operation(); }
    catch (error) {
      if (attempt >= 8 || !String(error).includes("another indexing/repair process is using this workspace")) throw error;
      await new Promise(resolve => setTimeout(resolve, Math.min(75 * 2 ** attempt, 800)));
    }
  }
}
async function perform(request, options = {}) {
  if (app.workspaceError && request.action !== "workspace_init" && request.workspace === app.settings.workspace) {
    throw new Error(app.workspaceError);
  }
  if (app.llm?.key_source === "provider_pending" &&
      (["ask", "grounded_answer", "visual_ask", "index_agent"].includes(request.action) ||
       (request.action === "visual_evidence" && request.question) ||
       (request.action === "multimodal_search" && request.llm !== "off"))) {
    throw new Error($("llm-state").textContent);
  }
  const manifests = ["sql", "ask", "catalog","insights"].includes(request.action) ?
    options.manifests ?? databaseSources().filter(entry => entry.enabled).map(entry => entry.path) : null;
  try {
    const useDraft=request.root && pathKey(request.root)===pathKey($("source-field").value.trim()) &&
      (request.action==="preview" || request.action==="large_register" || options.scanProgress && !request.expected_source_id);
    const scanExclude=useDraft ? $("exclude-field").value.trim() : request.root ? sourceRules(request.root) : "";
    const invoke = () => api.invoke("perform", { request, manifests, scanExclude, desktopProjects: request.action === "workspace_copy" && !request.restore ? projects() : null, scanProgress: options.scanProgress ?? false });
    const result = await (["large_register","ingest"].includes(request.action) ? withWriterRetry(invoke) : invoke());
    if(useDraft && ["ingest","large_register"].includes(request.action)){
      if (!request.file) {
        app.settings.formatPolicy ||= {};
        app.settings.formatPolicy[sourceKey(request.workspace,request.root)] = scanPolicy();
        if (request.action === "large_register") {
          app.settings.formatRoots ||= {};
          const key = sourceKey(request.workspace,request.root);
          app.settings.sourceProfiles ||= {};
          app.settings.sourceProfiles[key] = request.extensions || "";
          if (!request.extensions && (scanPolicy().unknown || scanPolicy().large)) app.settings.formatRoots[key] = true;
          else delete app.settings.formatRoots[key];
        }
      }
      app.settings.scanRules ||= {};
      app.settings.scanRules[sourceKey(app.settings.workspace,request.root)]=scanExclude;
      localStorage.setItem(storage,JSON.stringify(app.settings));
    }
    return result;
  } catch (error) {
    const detail = String(error);
    if (request.action === "remote" || request.action === "remote_push") {
      if (/permission_denied|unauthorized|device_revoked/i.test(detail)) throw new Error(tr("主机拒绝了此设备的访问。请检查知识库授权，或重新配对。"));
      if (/\bconflict\b/i.test(detail)) throw new Error(tr("提交的版本或内容与已有记录冲突。请查询主机上的最新版本再提交。"));
      if (/stale_evidence|evidence_unavailable/i.test(detail)) throw new Error(tr("这条远端证据已变化或不在可读范围内，请重新检索。"));
    }
    if (/local Git lookup failed|run local Git|pass a repository root/.test(detail)) throw new Error(tr("请确认本机安装了 Git，已选择仓库根目录且目标版本存在。也可以选择不核对 Git。"));
    if (/source has changed; rescan/i.test(detail)) throw new Error(tr("来源文件已经变化。请重新扫描该目录，再启用来源。"));
    if (/authorized source roots must not overlap/i.test(detail)) {
      const existing = detail.match(/already registered: (.+?)\. Reuse the registered folder/s)?.[1];
      if (request.file) {
        throw new Error(tr("此聊天文件与已登记数据源重叠@。如需单独管理，请先移除覆盖该文件的目录索引，或换一个知识库。", existing ? `（${existing}）` : ""));
      }
      throw new Error(tr("所选目录与已登记数据源重叠@。可以继续使用已登记数据源，或在独立知识库导入所选目录。", existing ? `（${existing}）` : ""));
    }
    if (/finish pending index repair/i.test(detail)) throw new Error(tr("本地有尚未完成的索引任务。请点击「重试 / 修复」，完成后再试。"));
    if (/scan byte budget exceeded|workspace object budget exceeded|workspace text budget exceeded/i.test(detail) && request.action === "ingest" && !request.file) {
      throw new Error(tr("所选资料超过普通索引的一次构建预算。请在「添加目录」勾选「分批建索引」后扫描。"));
    }
    if (/workspace disk has less than/.test(detail)) throw new Error(tr("知识库剩余空间不足 512 MiB，已暂停分批扫描。请释放空间后续扫。"));
    if (/large source scan is already running/i.test(detail)) throw new Error(tr("分批扫描进行中，请等扫描完成再备份或迁移。"));
    if (request.action === "index_agent" && String(error) === tr("查询已取消。")) {
      throw new Error(tr("索引 Agent 已取消。可读取当前代际的记录，或重新执行任务。"));
    }
    throw error;
  }
}
// Maintenance and a foreground read can overlap, and both can outlive the notice banner.
function setTaskLabel(key, label) {
  if (label) app.taskLabels.set(key, label);
  else app.taskLabels.delete(key);
  app.onTasksChanged?.();
}
const readTask = (label, callback, cancellable=false, silent=false) => task(label,callback,cancellable,"read",silent);
const scanTask = (label, callback) => task(label,callback,false,"maintenance");
async function task(label, callable, cancellable = false, kind="exclusive", silent=false) {
  if (app.busy && !(kind==="read" && app.maintaining && !app.reading)) return;
  if (kind==="maintenance") app.maintaining=true;
  if (kind==="read") app.reading=true;
  setBusy(true, cancellable);
  setTaskLabel(kind, label);
  notify(silent ? "" : label);
  try {
    await callable();
  } catch (error) {
    const text = String(error);
    notify(/knowledge workspace does not exist|no (active|published) (index|generation)/i.test(text) ?
      tr("当前知识库还没有可查询的索引。请在「数据源」添加目录或聊天记录，或从 SQL 编辑器载入预置示例。") :
      text, true);
  } finally {
    if (kind==="maintenance") {
      app.maintaining=false;
      void pumpLargeScans();
    }
    if (kind==="read") {
      app.reading=false;
      const preview=app.pendingPreview;
      app.pendingPreview=null;
      if (preview && preview.page===app.page && preview.generation===app.searchGeneration)
        queueMicrotask(preview.open);
    }
    if (!(kind==="maintenance" && app.reading)) setBusy(false);
    setTaskLabel(kind, null);
  }
}
const hideEmpty = (parent, text) => parent.replaceChildren(node("p", text, "empty"));

const installPlan = bindQueryPlan({
  $, node, button, hideEmpty, clipboard,
  metricsFor: id => app.result?.operator_metrics?.[id],
});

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
  app.result = null;
  installPlan(null);
  renderResults();
}
function showQueryTarget() {
  const usesSample = usesExampleKnowledge();
  const text = usesSample ? tr("目标：示例知识库") : app.example === "demo" ? tr("目标：银行合成数据") : tr("目标：我的知识库");
  $("query-target").textContent = text;
  $("query-target").title = usesSample ? app.defaults.example_workspace :
    app.example === "demo" ? app.settings.fraud : app.settings.workspace;
  $("demo-create").hidden = !app.example;
  $("use-workspace").hidden = !app.example;
}
async function prepareExample() {
  if (["demo", "hybrid", "multimodal"].includes(app.example)) {
  if (!app.settings.fraud) throw new Error(tr("请在「知识库管理 → SQL 示例数据位置」填写银行合成数据目录。"));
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
  if (!Array.isArray(params)) throw new Error(tr("SQL 参数必须是 JSON 数组。"));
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
  if (!sql) return notify(tr("请先输入 SQL。"), true);
  return readTask(tr("正在生成物理计划…"), async () => {
    clearQueryOutput();
    const params = sqlParams();
    installPlan(await perform(sqlRequest(sql, true, params)));
    chooseOutput("plan");
    notify("");
  }, true);
}
function runQuery() {
  const sql = $("sql").value.trim();
  if (!sql) return notify(tr("请先输入 SQL。"), true);
  return readTask(tr("正在运行查询…"), async () => {
    clearQueryOutput();
    const params = sqlParams();
    if (usesExampleKnowledge() || (app.example === "demo" && sql === sampleSql("demo"))) {
      setBusy(true);
      notify(tr("正在准备示例数据，首次构建向量索引可能需要一些时间…"));
      await prepareExample();
      setBusy(true, true);
      notify(tr("正在运行查询…"));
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
    notify(app.llm.key_source === "provider_pending" ? $("llm-state").textContent :
      tr("请先在这里填写或导入 API Key，然后保存配置。"), true);
    return;
  }
  readTask(tr("正在生成并校验查询…"), async () => {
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
  if (!app.result) return hideEmpty(parent, tr("查询结果会显示在这里。"));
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
  if (canPreview) heading.append(node("th", tr("出处")));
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
        cell.append(button(tr("核对原文"), () => previewEvidence(app.resultWorkspace, row.object_id, Number(row.file_version))));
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
  const batchInfo = calls?.some(Boolean) ? tr(" · 原生请求 @ 向量 / @ 图 / @ 回查", calls[0], calls[1], calls[2]) :
    fraud?.candidate_batches ? tr(" · @ 批 · @ 次图查询", fraud.candidate_batches, fraud.graph_calls) : "";
  const relation = multimodal?.relational;
  const relationInfo = relation?.native_requests ? tr(" · 关系源 @ 次请求 / @ 行", relation.native_requests, relation.output_rows) : "";
  footer.append(node("span", tr("@ 行 · @ ms@@", rows.length.toLocaleString(), elapsed_ms.toFixed(1), batchInfo, relationInfo), "subtle"));
  const pagesBox = node("div", undefined, "actions");
  const prev = button(tr("上一页"), () => { app.resultPage--; renderResults(); });
  const next = button(tr("下一页"), () => { app.resultPage++; renderResults(); });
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
  const state = enterprise ? (app.llm.signed_in ? tr("企业模型已登录") : tr("企业模型待登录")) :
    app.llm?.has_key ? tr("已配置") : tr("未配置 API Key");
  $("llm-enterprise-note").hidden = !enterprise;
  $("llm-state").textContent = dirty ? tr("@ · 有未保存的修改", state) : state;
  $("llm-endpoint").textContent = !dirty && app.llm?.endpoint ? tr("请求端点 @", app.llm.endpoint) : tr("可填写服务的 Base URL 或完整端点。");
  $("llm-key").placeholder = app.llm?.key_source === "stored" ? tr("已保存 · 留空保留当前密钥") : tr("粘贴 API Key");
  $("llm-key-note").textContent = draft.key_file ? tr("待导入 @", draft.key_file.split(/[\\/]/).pop()) :
    app.llm?.key_source === "environment" ? tr("当前使用环境变量中的 API Key。") : tr("密钥保存在当前 Windows 用户的凭据管理器。");
  $("llm-cancel-import").hidden = !draft.key_file;
  $("agent-open-settings").textContent = app.llm?.has_key ? tr("修改模型配置") : tr("配置模型");
}

function showLlmConfig(profile) {
  app.llm = profile;
  app.memoryTopics?.refresh();
  app.synthesis?.showPreference();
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
  task(mode === "save" ? tr("正在保存模型配置…") : tr("正在测试模型连接…"), async () => {
    const result = await perform({ action: "llm_config", mode, ...draft });
    if (mode === "save") {
      showLlmConfig(result);
      llmFeedback(tr("配置已保存。自然语言查询会立即使用此配置。"));
    } else {
      llmFeedback(tr("连接成功 · @ · @", result.model, result.endpoint));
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
  app.resetGuides?.();
  $("domain-text").value = "";
  $("domain-text").setCustomValidity("");
  $("domain-status").textContent = tr("正在读取领域知识…");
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
  app.syncTypes?.();
  $("exclude-field").value = sourceRules($("source-field").value.trim());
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
  $("exclude-field").value = "";
  $("git-root").value = "";
  loadGitOptions();
  $("ext-field").value = "";
  app.syncTypes?.();
  $("source-preview").replaceChildren();
  $("manifest-field").value = "";
  $("manifest-result").hidden = true;
  resetConversationSelection();
  app.sourceWorkspace = workspace;
}
async function prepareWorkspace(workspace) {
  const field = $("workspace-field"), error = $("workspace-error");
  try {
    if (!workspace) throw Error(tr("请填写知识库。"));
    await perform({action:"workspace_init", workspace});
    field.removeAttribute("aria-invalid");
    error.hidden = true;
  } catch (cause) {
    error.textContent = bilingualError(cause, "知识库无法打开，请检查存储路径和读写权限。");
    error.hidden = false;
    field.setAttribute("aria-invalid","true");
    throw Error(error.textContent);
  }
}
async function saveSettings() {
  discardForeignSource();
  const next = {};
  for (const [key, id] of Object.entries(fields)) {
    const input = $(id);
    next[key] = input.type === "checkbox" ? input.checked : input.value.trim();
  }
  next.model = visiblePath(next.model);
  next.resourceMode = app.settings.resourceMode;
  next.idleBoost = app.settings.idleBoost;
  next.agentQuery = app.settings.agentQuery;
  next.agentMaintain = app.settings.agentMaintain;
  next.sourceProfiles = app.settings.sourceProfiles || {};
  next.scanRules = app.settings.scanRules || {};
  next.metadataSources = app.settings.metadataSources || {};
  next.formatRoots = app.settings.formatRoots || {};
  next.formatPolicy = app.settings.formatPolicy || {};
  next.insights = app.settings.insights || [];
  next.databaseSources = app.settings.databaseSources || [];
  if (next.model && next.testModel) throw new Error(tr("请选择本地 E5 或测试向量中的一种。"));
  const scopeChanged = ["workspace", "source", "extensions", "model", "testModel"].some(key => next[key] !== app.settings[key]);
  const scheduleChanged = app.workspaceError || scopeChanged || ["watch", "watchMode", "watchInterval"].some(key => next[key] !== app.settings[key]);
  const workspaceChanged = !!app.workspaceError || pathKey(next.workspace) !== pathKey(app.settings.workspace);
  await prepareWorkspace(next.workspace);
  app.workspaceError = "";
  if (workspaceChanged) {
    $("vision-index-status").textContent = "";
    $("large-scan-dialog").close();
    $("analytic-result").hidden=true;
    app.publishedWorkspace = null;
    app.libraryStatus = null;
    app.pendingSources.clear();
    app.largeSources.clear();
    app.largeQueue.clear();
    void api.invoke("cancel_enrichment").catch(() => {});
    $("workspace-size-output").textContent = "";
    app.sources = [];
    hideEmpty($("index-status"), tr("点击刷新状态查看当前知识库。"));
  }
  if (next.workspace !== app.settings.workspace || next.fraud !== app.settings.fraud) {
    clearWorkspaceOutput();
  }
  app.settings = next;
  if (!app.connectors) app.connectors = bindConnectors({api,$,app,refreshStatus});
  else if (scopeChanged) void app.connectors.reset();
  if (workspaceChanged) void app.providers?.reset().catch(error=>notify(String(error),true));
  if (workspaceChanged) app.resetCloud?.();
  if (workspaceChanged) app.refreshServer?.();
  if (workspaceChanged) renderSources([]);
  localStorage.setItem(storage, JSON.stringify(next));
  showSettings();
  showQueryTarget();
  if (workspaceChanged) { app.memoryTopics?.refresh(); void refreshHostConnection(); scheduleEnrichment(); }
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
    [tr("发布代际"), reply.active_generation ?? "—"], [tr("文件"), reply.files], [tr("知识对象"), reply.objects],
    [tr("模型"), reply.model], [tr("向量维度"), reply.dimensions], [tr("任务"), jobs || "—"],
  ]) {
    list.append(node("dt", name), node("dd", value));
  }
  if (reply.vector_build) {
    list.append(node("dt", tr("本代向量")), node("dd", tr("新编码 @ · 复用 @", reply.vector_build.encoded, reply.vector_build.reused)));
  }
  const partitions = [...app.largeSources.values()];
  if (partitions.length) {
    const sum = (key) => partitions.reduce((count,source) => count + source[key],0).toLocaleString();
    list.append(node("dt", tr("分批索引")), node("dd", tr("已发布 @ 批 · @ 个文件 · @ 个知识对象", sum("published"), sum("files"), sum("objects"))));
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
  app.syncSoon?.();
  return status;
}
const skipReasons = {
  excluded: tr("规则排除"), unsupported: tr("格式不支持"), filtered: tr("类型未选中"), oversized: tr("超出大小限制"),
  invalid_text: tr("文本解码失败"), office_failed: tr("Office 解析失败"), pdf_failed: tr("PDF 解析失败"), pdf_empty_pages: tr("无可提取文字的 PDF 页"),
};
function skipSummary(report) {
  return Object.entries(skipReasons).filter(([key]) => report[key] > 0)
    .map(([key, reason]) => reason + " " + report[key]).join(" · ");
}
function speechScanSummary(report) {
  return [
    ["speech_windows_inferred", tr("新转写")],
    ["speech_windows_reused", tr("复用")],
    ["speech_windows_silent", tr("静音")],
  ].filter(([key]) => report[key] > 0)
    .map(([key, label]) => tr("@ @ 段", label, report[key])).join(" · ");
}
function showFailedPaths(panel, report, open = false) {
  if (!report.failed_paths) return;
  const failures = report.failures || [];
  const details = node("details", undefined, "scan-failures");
  details.open = open;
  details.append(node("summary", tr("未能处理 @ 个路径", report.failed_paths.toLocaleString())));
  const list = node("ul");
  for (const failure of failures) {
    const row = node("li");
    row.append(node("strong", visiblePath(failure.path)), node("div", failure.reason, "subtle"));
    list.append(row);
  }
  details.append(list);
  if (failures.length < report.failed_paths) details.append(node("p", tr("仅显示前 @ 项。", failures.length.toLocaleString()), "subtle"));
  panel.append(details);
}
function bindFileTypes() {
  const field = $("ext-field");
  const groups = [
    [tr("文档与表格"), "pdf docx pptx xlsx md markdown txt csv tsv tex ris bib ipynb"],
    [tr("图片"), "png jpg jpeg webp"],
    [tr("音视频"), "mp4 m4v mov webm mkv wav mp3 m4a aac flac ogg opus"],
    [tr("代码与数据"), "rs py sql json jsonl c cpp cc h hpp java js ts"],
  ];
  const choices = new Map();
  const selected = () => new Set(field.value.toLowerCase().split(",").map(v => v.trim()).filter(Boolean));
  const write = value => {
    field.value = value;
    field.dispatchEvent(new Event("input"));
  };
  for (const [label, list] of groups) {
    const group = node("fieldset");
    group.append(node("legend", label));
    for (const extension of list.split(" ")) {
      const check = node("input");
      check.type = "checkbox";
      check.value = extension;
      check.onchange = () => {
        const types = field.value.trim() ? selected() : new Set(choices.keys());
        if (check.checked) types.add(extension);
        else types.delete(extension);
        if (!types.size) {
          check.checked = true;
          return notify(tr("请至少保留一种文件类型。"), true);
        }
        write(types.size === choices.size && [...choices.keys()].every(t => types.has(t)) ? "" : [...types].join(","));
      };
      choices.set(extension,check);
      const option = node("label", undefined, "check");
      option.append(check, extension);
      group.append(option);
    }
    $("type-choices").append(group);
  }
  app.syncTypes = () => {
    const types = selected();
    for (const [ext,check] of choices) check.checked = !types.size || types.has(ext);
    $("type-summary").textContent = types.size ? tr("已选 @ 种", types.size) : tr("全部支持的类型");
  };
  $("all-types").onclick = () => write("");
  field.addEventListener("input", app.syncTypes);
  app.syncTypes();
}
function updateScanMode() {
  $("all-types").disabled = app.busy;
  for (const group of $("type-choices").children) group.disabled = app.busy;
  for (const id of ["large-directory","ext-field","discover-formats"]) $(id).disabled = app.busy;

}
function checkSourcePath(root) {
  if (app.workspaceError) throw Error(app.workspaceError);
  const source=pathKey(root)+"\\", workspace=pathKey(app.settings.workspace)+"\\";
  if (source.startsWith(workspace) || workspace.startsWith(source)) {
    throw Error(bilingualError("Workspace and source directory must not overlap."));
  }
}
async function previewSource() {
  const root = $("source-field").value.trim();
  const extensions = $("ext-field").value.trim();
  if (!root) throw new Error(tr("请先选择数据源目录。"));
  checkSourcePath(root);
  const data = await perform({ action: "preview", root, extensions: extensions || null });
  const types = Object.entries(data.extensions).map(([key, value]) => key + " " + value).join(" · ");
  const panel = $("source-preview");
  panel.replaceChildren(node("strong", tr("可导入 @ 个文件 · @ 字节", data.selected_files, data.selected_bytes.toLocaleString())));
  panel.append(node("p", importEstimate(data), "subtle"));
  if (types) panel.append(node("p", types));
  if ((data.unsupported || data.oversized) && !extensions && (scanPolicy().unknown || scanPolicy().large))
    panel.append(node("p",tr("正文统计不含大数据和未知格式。扫描时按高级设置逐个检查，跳过受保护文件。")));
  if (skipSummary(data)) panel.append(node("p", skipSummary(data), "subtle"));
  if (data.over_byte_budget) {
    const message = tr("可导入文件总大小超过普通扫描预算 @ MiB。可以勾选「分批建索引」。", data.max_total_bytes / (1024 * 1024));
    panel.append(node("p", message));
  }
  showFailedPaths(panel, data);
  notify(tr("预览完成。"));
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
  if (!file) throw new Error(tr("请选择聊天导出的 JSON 或 JSONL 文件。"));
  resetConversationSelection(false);
  const data = await perform({ action: "im_preview", file });
  for (const room of data.conversations) {
    if (app.imChoices.has(room.selection_id)) continue;
    const checkbox = node("input");
    checkbox.type = "checkbox";
    app.imChoices.set(room.selection_id, checkbox);
    const row = node("label", undefined, "check");
    const type = {group: tr("群聊"), direct: tr("私聊"), private: tr("私聊"), temporary: tr("临时会话"), channel: tr("频道")}[room.kind] || room.kind || tr("会话");
    const identity = [room.provider, room.tenant_id, room.account_id, room.conv_id].filter(Boolean).join(" / ");
    const counts = [];
    if (room.base_messages || !room.event_count) counts.push(tr("@ 条消息", room.base_messages));
    if (room.event_count) counts.push(tr("@ 条事件", room.event_count));
    row.append(checkbox, node("span", `${room.title || room.conv_id} · ${type} · ${counts.join(" · ")} · ${identity}`));
    $("im-list").append(row);
    checkbox.addEventListener("change", showConversationCount);
  }
  $("im-reset").hidden = !app.imChoices.size;
  showConversationCount();
  notify(data.conversations.length ? tr("会话已列出，请勾选本次来源范围。") : tr("该文件未列出可选择的会话。"));
}
function selectedConversations() {
  return [...app.imChoices].filter(([, check]) => check.checked).map(([id]) => id);
}
function showConversationCount() {
  $("im-count").textContent = tr("已选择 @ / @ 个会话", selectedConversations().length, app.imChoices.size);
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
  $("analytic-result").hidden=true;
  if (!enabled && existing) await app.insights?.disconnect(path);
  app.settings.databaseSources = entries;
  localStorage.setItem(storage, JSON.stringify(app.settings));
  clearQueryOutput();
  renderSources(app.sources);
}
function renderSources(sources) {
  app.sources = sources;
  app.insights?.render();
  const scope = $("search-source");
  const previous = scope.value;
  scope.replaceChildren(new Option(tr("全部已启用数据源"), ""));
  const list = $("source-list");
  list.replaceChildren();
  for (const source of sources) {
    const meta = metadataSource(source.root);
    const title = sourceLabel(source);
    if (source.enabled) scope.add(new Option(title, source.source_id));
    const row = node("div", undefined, "source-row");
    row.dataset.kind = meta?.git ? "git" : source.file ? "chat" : meta ? "file" : "folder";
    const details = node("div");
    details.append(node("strong", title), node("p", `${meta ? meta.summary : source.sharded ? tr("分批目录") : source.file ? tr("聊天记录") : tr("目录")} · ${source.enabled ? tr("已启用") : tr("已停用")}`, "subtle"));
    const large = app.largeSources.get(source.source_id);
    if (large) {
      const summary = node("p", largeScanSummary(large), "subtle");
      summary.dataset.batchSummary = source.source_id;
      details.append(summary);
      if (large.error) details.append(node("p", large.error, "subtle"));
    } else if (source.scan_state) {
      const states = { idle: tr("尚无扫描记录"), scanning: tr("扫描中"), building: tr("索引构建中"), interrupted: tr("扫描中断"), failed: tr("扫描失败"), succeeded: tr("扫描完成") };
      const entries = [states[source.scan_state] || source.scan_state,
        source.last_success_utc && tr("最近成功 ") + localTime(source.last_success_utc), source.pending_jobs > 0 && tr("待处理 ") + source.pending_jobs,
        source.retryable_failures > 0 && tr("可重试 ") + source.retryable_failures];
      details.append(node("p", entries.filter(Boolean).join(" · "), "subtle"));
      if (source.last_error) details.append(node("p", source.last_error, "subtle"));
    }
    const actions = node("div", undefined, "actions");
    if (source.enabled && !source.file && !meta && !source.connector_commit) {
      actions.append(button(tr("文件状态"), () => openCoverage(source)));
      actions.append(sourceAction(tr("排除规则"),()=>{
        selectSourceForScan(source.root);

        updateScanMode();
        $("large-directory").checked=!!source.sharded;
        $("source-options").open=true;
        $("exclude-field").focus();
      }));
    }
    if(source.enabled && meta?.git) actions.append(sourceAction(tr("Git 设置"),()=>{ $("git-root").value=meta.root; loadGitOptions(); $("git-root").focus(); }));
    if (source.enabled && large && (large.paused || large.phase !== "idle")) actions.append(button(large.paused ? tr("继续") : tr("暂停"), () => toggleBatch(source,large)));
    if (source.enabled && (large?.published || source.last_success_generation != null)) {
      actions.append(sourceAction(tr("搜索"), () => searchSource(source.source_id)));
    }
    if (source.enabled && !large?.paused && !source.connector_commit) actions.append(sourceAction(tr("扫描"), () => {
      if (source.sharded) {
        enqueueLargeScan(app.settings.workspace, source.source_id, source.root, true);
        return;
      }
      const extensions = app.settings.sourceProfiles?.[sourceKey(app.settings.workspace, source.root)];
      scanWithDialog(source.root, extensions, null, source);
    }));
    if (source.enabled && meta?.discover) actions.append(sourceAction(tr("重新分析"), () => scanTask(tr("正在重新分析文件格式…"), async () => {
      const data = await prepareCatalog(meta,true);
      const result = await indexSource(source.root,"txt",null,source,false,data);
      notify(result.summary);
    })));
    const report = app.scanReports.get(sourceKey(app.settings.workspace, source.root));
    if (large) actions.append(button(tr("扫描进度"), () => showLargeDialog(large.id, large.root)));
    if (report) actions.append(button(tr("扫描报告"), () => showPreviousScan(source.root, report)));
    if (source.connector_commit) actions.append(button(tr("管理连接器"), () => {
      $("connectors").open = true;
      $("connectors").scrollIntoView();
    }));
    else actions.append(sourceAction(source.enabled ? tr("停用") : tr("启用"), () => changeSource(source, false)),
      sourceAction(tr("移除索引"), () => {
        if (app.busy) return;
        const dialog = $("remove-dialog");
        $("remove-scope").textContent = tr("知识库：@\n来源：@\n将移除该来源的文件索引、关系与检索证据。原件会保留。", app.settings.workspace, source.root);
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
    details.append(node("strong", entry.path), node("p", tr("数据库清单 · @", entry.enabled ? tr("已启用") : tr("已停用")), "subtle"));
    const actions = node("div", undefined, "actions");
    actions.append(sourceAction(entry.enabled ? tr("停用") : tr("启用"), () => task(tr("正在更新数据库来源…"), async () => {
      await changeDatabase(entry.path, !entry.enabled);
      notify(entry.enabled ? tr("已停用数据库来源。") : tr("已启用数据库来源。"));
    })), sourceAction(tr("移除"), () => task(tr("正在移除数据库来源…"), async () => {
      if(!await confirmProject(tr("移除数据库登记"),tr("将从本知识库移除连接，保留外部数据库中的数据。"))) return notify("");
      await changeDatabase(entry.path, null);
      activity(tr("移除数据库登记"),entry.path);
      notify(tr("已移除数据库登记，清单和数据库中的数据仍保留。"));
    })));
    row.append(details, actions);
    list.append(row);
  }
  if (!sources.length && !databases.length) list.append(node("p", tr("尚未添加数据源。"), "subtle"));

  scope.value = Array.from(scope.options).some(option => option.value === previous) ? previous : "";
  updateSearchScope();
}
function selectSourceForScan(root) {
  const previous = pathKey(root) === pathKey(app.settings.source || "") ? app.settings.extensions : "";
  const saved = app.settings.sourceProfiles?.[sourceKey($("workspace-field").value.trim(), root)];
  $("source-field").value = root;
  $("source-field").dispatchEvent(new Event("input"));
  $("ext-field").value = saved ?? previous ?? "";
  app.syncTypes();
  const policy=app.settings.formatPolicy?.[sourceKey(app.settings.workspace,root)];
  $("metadata-only").checked=policy?.large ?? true;
  $("discover-formats").checked=policy?.unknown ?? true;
}
async function chooseScanSource() {
  if (app.busy) return;
  setBusy(true);
  setTaskLabel("exclusive", tr("正在选择扫描目录…"));
  let selected = false;
  try {
    const path = await api.invoke("choose_folder");
    if (path) {
      checkSourcePath(path);
      selectSourceForScan(visiblePath(path));
      selected = true;
    }
  } catch (error) { notify(String(error), true); }
  finally { setBusy(false); setTaskLabel("exclusive", null); }
  if (selected) $("ingest").focus();
}
function projectStorage() { return storage + ".projects." + pathKey(app.settings.workspace); }
function projects() { return JSON.parse(localStorage.getItem(projectStorage()) || "[]"); }
function bindAnswer() {
  const policy = $("answer-method");
  const output = $("method-output");
  const key = storage + ".answer-policy";
  if (["reuse","off"].includes(localStorage.getItem(key))) policy.value = localStorage.getItem(key);
  policy.onchange = () => localStorage.setItem(key,policy.value);
  $("search-source").addEventListener("change", () => output.replaceChildren());
  $("method-list").onclick = () => task(tr("正在核对方法的原始依据…"), async () => {
    const workspace = app.settings.workspace;
    const scope = $("search-source").value;
    const sources = scope ? [scope] : [];
    const args = { action:"methods", workspace, sources };
    const result = await perform(args);
    output.replaceChildren();
    for (const method of result.citations) {
      const row = node("details");
      row.append(node("summary",method.title));
      const proc = method.procedure;
      row.append(node("p",proc.trigger),node("p",tr("证据类型 · ") + (proc.evidence_roles || []).join("、")));
      const steps = node("ol");
      for (const step of proc.steps) steps.append(node("li",step));
      row.append(steps,node("p",tr("核对方法 · ") + proc.verify));
      for (const [index,ref] of method.evidence.entries()) {
        row.append(button(tr("依据 ") + (index+1),() => previewEvidence(workspace,ref.object_id,ref.file_version)));
      }
      row.append(button(tr("停用此方法"),() => task(tr("正在停用…"), async () => {
        if (workspace !== app.settings.workspace || scope !== $("search-source").value) throw new Error(tr("范围已变更。"));
        await perform({...args,withdraw:method.object_id,revision:method.file_version});
        row.remove();
        notify(tr("方法已停用，原件与历史记录仍保留。"));
      })));
      output.append(row);
    }
    if (!result.citations.length) output.append(node("p",tr("此范围内还没有可复用的方法。"),"subtle"));
    notify(result.truncated ? tr("仅显示最近 30 条方法。") : tr("已核对可用方法。"));
  });
  app.synthesis = bindSynthesis({$, app, storage, pathKey, node, button, choosePage,
    notify, perform, readTask, searchEvidence, previewEvidence, verifyEvidence, citation, clipboard, api});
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
function updateSearchScope() {
  app.synthesis?.refresh();
  updateCoverage();
  const scoped = Boolean($("search-source").value);
  $("search-range").disabled = scoped;
  $("search-range").title = scoped ? tr("按单一来源仅检索直接命中。") : "";
}
function clearWorkspaceOutput() {
  $("analytic-result").hidden=true;
  app.feedbackTask=app.correction=null;
  showCorrection();
  activity();
  if ($("coverage-dialog").open) $("coverage-dialog").close();
  app.synthesis?.reset();
  $("method-output").replaceChildren();
  app.evidence = [];
  app.searchContext = null;
  app.checked.clear();
  setRelatedSearch();
  app.graphView?.reset(); app.memoryTopics?.reset();
  $("hit-count").textContent="";
  $("evidence-generation").textContent = "";
  $("match-status").hidden = true;
  $("copy-context").disabled = true;
  $("search-repair").hidden = true;
  hideEmpty($("evidence"), tr("输入问题，搜索已选范围。"));
  clearQueryOutput();
}
function repairWorkspace(workspace) {
  return withBatchYield(async () => {
    if (!app.settings.testModel) await prepareModel(workspace, app.settings.model);
    await perform({ action: "repair", workspace });
    await refreshStatus();
  });
}
function changeSource(source, remove) {
  task(tr("正在更新来源索引…"), () => withBatchYield(async () => {
    const workspace = app.settings.workspace;
    if (source.enabled) await api.invoke("cancel_enrichment");
    const request = remove ? { action: "source_remove" } : { action: "source_set", enabled: !source.enabled };
    await perform({ ...request, workspace, source_id: source.source_id });
    app.pendingSources.delete(source.source_id);
    if (source.sharded && (remove || source.enabled)) {
      app.largeQueue.delete(source.source_id);
      persistLargeJobs();
    }
    activity(remove ? tr("移除索引") : source.enabled ? tr("停用来源") : tr("启用来源"), source.root);
    if (remove) {
      const key = sourceKey(workspace, source.root);
      app.insights?.forget(source.root);
      app.scanReports.delete(key);
      if (app.settings.sourceProfiles) delete app.settings.sourceProfiles[key];
      if (app.settings.scanRules) delete app.settings.scanRules[key];
      const companion = metadataSource(source.root);
      if (app.settings.formatRoots) {
        delete app.settings.formatRoots[key];
        if (companion?.discover) delete app.settings.formatRoots[sourceKey(workspace,companion.root)];
      }
      if (app.settings.metadataSources) delete app.settings.metadataSources[key];
      if (pathKey(app.settings.source) === pathKey(source.root)) {
        app.settings.source = "";
        app.settings.extensions = "";
        selectSourceForScan("");
      }
      localStorage.setItem(storage, JSON.stringify(app.settings));
    }
    clearWorkspaceOutput();
    await refreshStatus();
    if (!remove && !source.enabled) {
      if (source.sharded) enqueueLargeScan(workspace,source.source_id,source.root);
      else enqueueEnrichment(workspace, source.root);
    }
    notify(remove ? tr("已移除该来源的索引，原件仍保留。") : source.enabled ? tr("已停用来源。") : tr("已启用数据源。"));
  },source.source_id));
}
const scanStages = {
  reconcile: tr("正在核对已有索引"), discover: tr("正在查找文件"), read: tr("正在核对文件变化"),
  parse: tr("正在解析并复用已索引文件"), transcribe: tr("正在转写语音并复用已完成片段"),
  publish: tr("正在构建索引"), embed: tr("正在计算语义向量"), vectors: tr("正在写入向量"),
  graph: tr("正在构建关联图谱"), lexical: tr("正在写入全文索引"), commit: tr("正在发布本批索引"),
  complete: tr("正在核对扫描结果")
};
function showScanProgress(update) {
  if (!app.activeScan) return;
  const meter = $("scan-meter");
  const position = update.completed ?? 0;
  if(app.progressStage!==update.stage){app.progressStage=update.stage;app.progressStart=performance.now();}
  const eta=position>1 && update.total>position && performance.now()-app.progressStart>1000 ?
    tr(" · 当前阶段约剩 ")+Math.ceil((performance.now()-app.progressStart)*(update.total-position)/position/1000)+tr(" 秒"):"";
  const bounds = {read:[0,15],parse:[15,45],transcribe:[15,45],publish:[45,45],embed:[45,90],vectors:[90,92],graph:[92,95],lexical:[95,98],complete:[99,99]}[update.stage];
  if (bounds && (update.total > 0 || bounds[0])) {
    meter.hidden=false; meter.max=100;
    meter.value=Math.max(meter.value,Math.floor(bounds[0]+(bounds[1]-bounds[0])*Math.min(1,position/(update.total || Infinity))));
  }
  const count = update.total ? ` · ${position.toLocaleString()} / ${update.total.toLocaleString()}` : position ? tr(" · @ 项", position.toLocaleString()) : "";
  $("scan-stage").textContent = (scanStages[update.stage] || update.stage) + count + eta + (meter.hidden ? "" : tr(" · 总体约 ") + meter.value + "%");
  $("scan-current").textContent = visiblePath(update.path || "");
}
function searchSource(id) {
  if (!app.sources.some(source => source.enabled && source.source_id === id)) return notify(tr("该来源已停用，请先启用。"), true);
  $("scan-dialog").close();
  $("large-scan-dialog").close();
  $("search-source").value = id;
  $("search-source").dispatchEvent(new Event("change"));
  choosePage("search");
  $("question").focus();
  $("question").select();
}
function setScanDialogResult(summary, scan, error = false) {
  $("scan-meter").hidden = error;
  $("scan-meter").max=100; $("scan-meter").value=100;
  $("scan-estimate").textContent="";
  $("scan-current").textContent = "";
  $("scan-stage").textContent = error ? tr("扫描失败") : scan?.failed_paths ? tr("扫描完成，有路径被跳过") : tr("扫描完成");
  $("scan-close").textContent = tr("关闭");
  const panel = $("scan-result");
  panel.replaceChildren(node("p", summary, error ? "scan-error" : ""));
  if (scan) {
    const root = pathKey($("scan-root").textContent);
    const source = app.sources.find(entry => entry.enabled && pathKey(entry.root) === root);
    if (source) panel.append(button(tr("搜索这批资料"), () => searchSource(source.source_id), "primary"));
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
  return scanTask(tr("正在扫描数据源…"), async () => {
    if (!root) throw new Error(tr("请选择要扫描的目录或聊天记录文件。"));
    checkSourcePath(root);
    setTaskLabel("maintenance", tr("正在扫描 @", root));
    $("scan-close").textContent = tr("收起");
    $("scan-root").textContent = root;
    $("scan-result").replaceChildren();
    $("scan-meter").hidden = true; $("scan-meter").value=0;
    $("scan-estimate").textContent=tr("正在盘点文件，数量确定后显示进度。");
    app.activeScan = true;
    if (!$("scan-dialog").open) $("scan-dialog").show();
    try {
      if (!source && !conversations && !app.sources.some(entry => pathKey(entry.root) === pathKey(root))) {
        const preview = await perform({ action: "preview", root, extensions: extensions || null });
        app.lastEstimate=importEstimate(preview);
        $("scan-estimate").textContent=importEstimate(preview);
        if (!preview.selected_files && !extensions && needsCompanion(root,preview)) {
          app.settings.formatPolicy ||= {};
          app.settings.scanRules ||= {};
          const key=sourceKey(app.settings.workspace,root);
          app.settings.formatPolicy[key]=scanPolicy();
          app.settings.scanRules[key]=$("exclude-field").value.trim();
          const detail=await discoverUnknown(root);
          if (detail) {
            setScanDialogResult(detail,preview,!formatCompanion(root));
            return;
          }
        }
        if (preview.over_byte_budget || preview.selected_files > 2000 || preview.selected_bytes > 128 * 1024 * 1024) {
          const workspace = app.settings.workspace;
          const result = await perform({ action: "large_register", workspace, root, extensions: extensions || null,
            model: app.settings.testModel ? null : app.settings.model || null, test_model: app.settings.testModel });
          await refreshStatus();
          const foreground = $("scan-dialog").open;
          $("scan-dialog").close();
          enqueueLargeScan(workspace,result.source_id,root,foreground,true,app.lastEstimate);
          notify(tr("目录较大，已自动分批。可在数据源中查看进度。"));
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
      setScanDialogResult(bilingualError(error, "扫描失败，请检查数据源路径和读取权限。"), null, true);
      throw error;
    } finally { app.activeScan = false; }
  });
}

const largeJobsKey = storage + ".large-scans";
function largeScanSummary(status) {
  const running = app.largeWorker?.id === status.id ? app.largeWorker : null;
  const phase = app.largeQueue.has(status.id) ? tr("等待扫描") : running ? largeStage(running) :
    { queued: tr("等待扫描"), planning: tr("正在盘点文件"), building: tr("正在建索引"), idle: tr("扫描完成") }[status.phase] || status.phase;
  const warning = status.free_bytes != null && status.free_bytes < 2 ** 31 ? tr(" · 剩余空间不足 2 GiB，请及时清理") : "";
  return tr("@ · 已发布 @ 批 · 剩余 @ 批 · @ 个文件@", status.paused ? tr("已暂停") : phase, status.published, status.remaining, status.files, warning);
}
function largeStage(job) {
  const update = job.progress;
  if (!update) return job.testModel || job.finished ? tr("正在准备本地索引") : tr("正在准备语义索引模型，首次使用可能需要下载 E5");
  const position = update.completed || 0;
  const count = update.total ? " · " + position.toLocaleString() + " / " + update.total.toLocaleString() :
    position ? tr(" · @ 项", position.toLocaleString()) : "";
  return (scanStages[update.stage] || update.stage) + count;
}
function drawLargeScan() {
  const dialog = app.largeDialog;
  if (!dialog || !$("large-scan-dialog").open) return;
  const running = !dialog.completed && app.largeWorker?.id === dialog.id ? app.largeWorker : null;
  const waiting = !dialog.completed && app.largeQueue.get(dialog.id);
  const job = running || waiting;
  const status = dialog.completed ?? job?.status ?? app.largeSources.get(dialog.id);
  const update = running?.progress;
  const meter = $("large-scan-meter");
  const idle = !job && status?.phase === "idle";
  const total = job ? (status ? job.batchTotal : 0) : status?.passTotal ?? status?.total_parts ?? 0;
  meter.hidden=!!status?.error || !!status?.paused && !total;
  const control=$("large-pause");
  control.hidden=!status || (!status.paused && idle);
  control.textContent=status?.paused?tr("继续"):tr("暂停");
  control.onclick=()=>toggleBatch({source_id:dialog.id,root:dialog.root},status);
  if (total > 0) { meter.max = total; meter.value = Math.max(0,total - status.remaining); }
  else if (idle) { meter.max = 1; meter.value = 1; }
  else meter.removeAttribute("value");
  const stage = running ? largeStage(running) : waiting ? tr("等待扫描") : "";
  $("large-scan-root").textContent = dialog.root;
  const lines = $("large-scan-stage");
  const pct = total ? Math.round(100*meter.value/total)+"%" : "";
  const eta = running && running.finished > 1 && status?.remaining && !status.paused
    ? tr("预计还需约 @ 秒",Math.ceil(running.activeMs*status.remaining/running.finished/1000)) : "";
  lines.replaceChildren(node("strong",status?.error ? tr("扫描中断") :
    status?.paused ? tr("已暂停") : idle ? tr("扫描完成") :
    stage || (total ? tr("正在建索引") : tr("正在盘点文件"))));
  if (waiting && app.largeWorker && !status?.paused) {
    lines.append(node("span",tr("队列第 @ 位，当前目录每完成一批就会轮换。正在处理 @",
      [...app.largeQueue.keys()].indexOf(dialog.id)+1, visiblePath(app.largeWorker.root)),"subtle"));
  }
  if (running && !status?.paused) {
    const seconds = Math.floor((performance.now()-running.since)/1000);
    lines.append(node("span", tr("本批已用 @ 秒，发布后更新入库数量。可转到后台继续操作。",seconds),"subtle"));
  }
  if (total) lines.append(node("span",[tr("已完成 @ / @ 批",meter.value,total),pct,
    tr("@ 个文件已入库",status.files),eta].filter(Boolean).join(" · ")));
  if (running && update?.path && pathKey(update.path)!==pathKey(dialog.root))
    lines.append(node("span", visiblePath(update.path),"subtle"));
  if (running?.estimate && !total) lines.append(node("span",running.estimate,"subtle"));
  const panel = $("large-scan-result");
  const reportKey = JSON.stringify([idle, status?.phase, !!status?.published, status?.report?.failed_paths, status?.report?.read_files, status?.error]);
  if (panel.dataset.report !== reportKey) {
    panel.dataset.report = reportKey;
    panel.replaceChildren();
    if (status?.error) {
      const reason = /failed to persist temp file|failed to shutdown local writer/i.test(status.error) && /os error 3/.test(status.error)
        ? tr("索引路径可能过长。请把知识库存储位置迁移到更短的路径后重试。") : status.error;
      panel.append(node("p",reason,"scan-error"));
    }
    if (status?.published) panel.append(button(idle ? tr("搜索这批资料") : tr("搜索已入库文件"), () => searchSource(status.id), "primary"));
    if (idle && status.report) {
      panel.append(node("p", tr("本轮读取 @ 个变化文件 · 新增 @ · 更新 @ · 删除 @", status.report.read_files, status.report.added, status.report.updated, status.report.deleted)));
      const speech = speechScanSummary(status.report);
      if (speech) panel.append(node("p", speech, "subtle"));
    }
    if (status?.report && (!job || job.status)) showFailedPaths(panel,status.report,true);
  }
  $("large-scan-background").textContent = running || (!dialog.completed && app.largeQueue.has(dialog.id)) ? tr("转到后台") : tr("关闭");
}
function showLargeDialog(id, root) {
  clearInterval(app.scanClock);
  app.scanClock = setInterval(() => {
    if (!$("large-scan-dialog").open || (!app.largeWorker && !app.largeQueue.size)) clearInterval(app.scanClock);
    else drawLargeScan();
  }, 1000);
  app.largeDialog = { id, root };
  $("large-scan-result").removeAttribute("data-report");
  if (!$("large-scan-dialog").open) $("large-scan-dialog").show();
  drawLargeScan();
}
// Hold the queue through the foreground operation, including its failure path.
// The backend only acknowledges this ticket. Wait for the outstanding IPC call
// to settle before taking the source lock or starting the installer.
async function withBatchYield(operation, sourceId=null, leave=false, label=null) {
  app.batchHolds++;
  const hold = Symbol();
  if (label) setTaskLabel(hold, label);
  let completed=false;
  try {
    const job=app.largeWorker;
    if (job && (!sourceId || job.id===sourceId)) {
      job.interrupt=true;
      // The stop request can reach Rust before the scan registers, or during
      // a writer retry. A delayed request cannot cancel a later batch.
      while (app.largeWorker===job && job.inFlight) {
        if (await api.invoke("cancel_large_scan",{ticket:job.ticket})) break;
        await Promise.race([job.done,new Promise(resolve=>setTimeout(resolve,25))]);
      }
      await job.done;
    }
    const value=await operation();
    completed=true;
    return value;
  } finally {
    app.batchHolds--;
    if (label) setTaskLabel(hold, null);
    if (leave && completed) app.restarting=true;
    void pumpLargeScans();
  }
}
function savedLargeJobs() {
  try {
    const saved=JSON.parse(localStorage.getItem(largeJobsKey) || "[]");
    return Array.isArray(saved) ? saved.filter(job=>job?.workspace && job.id && job.root) : [];
  } catch { return []; }
}
function persistLargeJobs() {
  const jobs = [...app.largeQueue.values()];
  if (app.largeWorker) jobs.unshift(app.largeWorker);
  jobs.push(...savedLargeJobs().filter(job=>job.workspace!==app.settings.workspace));
  localStorage.setItem(largeJobsKey,JSON.stringify(jobs.map(({ workspace,id,root,refresh,batchTotal,testModel }) => ({ workspace,id,root,refresh,batchTotal,testModel }))));
}
function enqueueLargeScan(workspace, id, root, foreground = false, refresh = true,estimate = "", batchTotal = 0, testModel = app.settings.testModel) {
  const previous = workspace === app.settings.workspace && app.largeSources.get(id);
  if (previous?.paused) return;
  if (previous?.phase === "building") batchTotal ||= previous.passTotal ?? previous.total_parts;
  if (app.largeWorker?.id !== id && !app.largeQueue.has(id)) app.largeQueue.set(id,{ workspace,id,root,refresh,estimate,batchTotal,testModel,finished:0,activeMs:0 });
  if (foreground) showLargeDialog(id,root);
  persistLargeJobs();
  void pumpLargeScans();
}
async function pumpLargeScans() {
  if (app.largeWorker || app.maintaining || app.batchHolds || app.restarting || !app.largeQueue.size) return;
  const job = app.largeQueue.values().next().value;
  app.largeQueue.delete(job.id);
  app.largeWorker = job;
  let finish;
  job.done = new Promise(resolve=>{finish=resolve;});
  job.interrupt=false;
  job.ticket=crypto.randomUUID();
  job.since=performance.now();
  persistLargeJobs();
  drawLargeScan();
  try {
    const status = await withWriterRetry(async () => {
      if (job.interrupt) return {interrupted:true};
      job.inFlight=true;
      try {
        return await api.invoke("scan_large_source",{
          workspace:job.workspace,sourceId:job.id,refresh:job.refresh,ticket:job.ticket
        });
      } finally { job.inFlight=false; }
    });
    if (status.interrupted) {
      job.progress=null;
      app.largeQueue.set(job.id,job);
      return;
    }
    status.passTotal = job.batchTotal || status.total_parts;
    // The CLI returns only after a durable partition commit, pause or completion.
    // Reinsert at the tail without restarting inventory or losing the pass total.
    if (status.phase === "building" && status.remaining > 0 && !status.paused) {
      job.activeMs += performance.now() - job.since;
      job.finished++;
      job.refresh = false;
      app.largeQueue.set(job.id,job);
    }
    if (job.workspace === app.settings.workspace) app.largeSources.set(job.id,status);
    if (status.report?.visual_files && (status.phase === "idle" || status.paused || !job.startedVision)) {
      job.startedVision = true;
      scheduleVision(job.workspace, job.id);
    }
    if (job.workspace===app.settings.workspace && status.phase==="idle" && !status.paused) {
      activity(tr("分批扫描完成"),job.root);
      enqueueEnrichment(job.workspace,job.root);
      const key = sourceKey(job.workspace,job.root);
      if (app.settings.formatRoots?.[key] && !formatCompanion(job.root) && needsCompanion(job.root,status.report)) {
        // Reuse the native pass's inventory instead of blocking registration on
        // a second complete traversal of every explicitly batched folder.
        void discoverUnknown(job.root, true).then(detail => {
          if (!detail || app.settings.workspace !== job.workspace) return;
          if (pathKey($("source-field").value.trim()) === pathKey(job.root)) $("source-preview").textContent = detail;
          activity(detail,job.root);
          applyMonitoringSettings();
        });
      }
    }
    job.status = status;
    job.progress = null;
  } catch (error) {
    const status = { id:job.id,root:job.root,published:0,remaining:0,files:0,...app.largeSources.get(job.id),...job.status,error:String(error) };
    if (job.workspace === app.settings.workspace) app.largeSources.set(job.id,status);
    job.status = status;
  } finally {
    // A watcher refresh must not overwrite the report of the scan the user just started.
    const dialog = app.largeDialog;
    if (dialog?.id === job.id && !dialog.completed && job.workspace === app.settings.workspace &&
        job.status?.phase === "idle" && !job.status.paused && !job.status.error) dialog.completed = job.status;
    app.largeWorker = null;
    finish();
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
  for (const job of savedLargeJobs()) {
    const status=app.largeSources.get(job.id);
    if (job.workspace===app.settings.workspace && status?.enabled && !status.paused)
      enqueueLargeScan(job.workspace,job.id,job.root,false,!!job.refresh,"",job.batchTotal,job.testModel);
  }
  for (const status of app.largeSources.values()) {
    if (status.enabled && !status.paused && status.phase !== "idle") enqueueLargeScan(app.settings.workspace,status.id,status.root,false,false);
  }
}
function sourceRules(root) {
  return app.settings.scanRules?.[sourceKey(app.settings.workspace,root)] || "";
}
function metadataSource(root) {
  return app.settings.metadataSources?.[sourceKey(app.settings.workspace,root)];
}

function sourceLabel(source) {
  if (source.connector_commit) return tr("连接器") + " · " + visiblePath(source.root).split(/[\\/]/).at(-2);
  const meta = metadataSource(source.root);
  return meta ? meta.root + (meta.git ? tr("（Git 历史）") : meta.discover ? tr("（格式发现）") : tr("（旧版目录清单，不含正文）")) : source.root;
}

function scanPolicy() {
  return {large:$("metadata-only").checked,unknown:$("discover-formats").checked};
}
function needsCompanion(root, report) {
  const policy=app.settings.formatPolicy?.[sourceKey(app.settings.workspace,root)] ?? scanPolicy();
  return formatCompanion(root) || (report.unsupported && (policy.unknown || policy.large)) || (report.oversized && policy.large);
}
function formatCompanion(root) {
  return app.sources.find(s => {
    const m = metadataSource(s.root);
    return m?.discover && pathKey(m.root) === pathKey(root);
  });
}
async function discoverUnknown(root, background = false) {
  const workspace = app.settings.workspace;
  const prior = formatCompanion(root);
  if (prior && !prior.enabled) return tr("格式发现来源已停用。");
  const policy=app.settings.formatPolicy?.[sourceKey(workspace,root)] ?? scanPolicy();
  const meta = {...(prior ? metadataSource(prior.root) : { root, scope:pathKey(workspace), discover:true }), ...policy};
  try {
    const data = await prepareCatalog(meta);
    if (background) {
      while (app.busy && app.settings.workspace === workspace) await new Promise(resolve => setTimeout(resolve, 500));
      if (app.settings.workspace !== workspace || !app.sources.some(s => s.enabled && pathKey(s.root) === pathKey(root)) ||
          !app.settings.formatRoots?.[sourceKey(workspace,root)]) return "";
    }
    const source = app.sources.find(s => pathKey(s.root) === pathKey(data.directory));
    if (!source && !data.cards) return "";
    if (source && !source.enabled) return tr("格式发现来源已停用。");
    app.settings.metadataSources ||= {};
    app.settings.metadataSources[sourceKey(workspace,data.directory)] = meta;
    const publish = () => indexSource(data.directory,"txt",null,source,false,data);
    if (background) {
      let published = false;
      await scanTask(tr("正在分析未知格式…"), async () => { await publish(); published = true; });
      if (!published) return "";
    } else await publish();
    return data.summary;
  } catch (error) {
    return tr("格式发现未完成，原生扫描结果保留。")+String(error);
  }
}

async function prepareCatalog(meta, refresh = false) {
  const data = await api.invoke("object_storage", {request:{
    action:"metadata_catalog", root:meta.root, scope:meta.scope, discover:!!meta.discover, refresh,large:!!meta.large,unknown:meta.unknown!==false,
    exclude:meta.discover ? sourceRules(meta.root) : meta.exclude || "",git_history:!!meta.git,limit:meta.limit,titles:meta.titles,
    allow_model:!!(meta.discover && app.settings.agentMaintain && (app.llm?.has_key || app.llm?.key_source==="enterprise")),
  }});
  if(meta.git){
    const summary = ["Git",data.branch,data.head.slice(0,12),data.commits+tr(" 条提交"),data.reused+tr(" 条复用"),
      data.remotes.length?tr("远端 ")+data.remotes.join(" / "):"",data.truncated?tr("部分变更路径已截断"):""].filter(Boolean).join(" · ");
    return {directory:data.directory,summary,cards:data.commits+1};
  }
  const usage = data.resources;
  const peak = usage?.peak_job_bytes ? tr(" · 进程组峰值 @ MiB", Math.ceil(usage.peak_job_bytes/1048576)) : "";
  const cost = usage ? tr(" · 受控读写量 @ KiB · 只读映射 @ 个 · 限速等待 @ 秒@", Math.ceil(usage.paced_bytes/1024), usage.mapped_files, (usage.waited_ms/1000).toFixed(1), peak) : "";
  if (meta.discover) {
    const a = data.agent;
    const summary = tr("格式发现 · @ 个文件 → @ 条记录 · 原文节选 @ · 只含元数据 @ · 结构解析 @ · 复用记录 @ · 新生成程序 @ · 复用程序 @ · 本地规则 @ · 拒绝或失败 @ · 截断 @ · 读取预算不足 @", data.files, data.cards, a.extracted||0, data.cards-(a.extracted||0), data.structures, data.reused, a.generated||0, a.cached||0, a.local||0, a.rejected||0, a.partial||0, a.budget||0);
    const extra = a.wasm || a.wasm_failed ? tr(" · 扩展解析 @ · 扩展失败 @", a.wasm||0, a.wasm_failed||0) : "";
    return {directory:data.directory,summary:summary+extra+cost+(a.learned||a.transferred ? tr(' · 学会格式 ')+(a.learned||0)+tr(' · 迁移复用 ')+(a.transferred||0) : '')+(usage?.yielded ? tr(' · 已自动降速') : ''),cards:data.cards};
  }
  const summary = tr("@ 个文件 → @ 条元数据 · 复用 @ · 已解析结构 @ · 仅读属性 @ 个容器 · 跳过 @ 项 · 清单正文 @ KiB", data.files, data.cards, data.reused, data.structures, data.fallbacks, data.skipped, Math.ceil(data.card_bytes/1024));
  return {directory:data.directory, summary:summary+cost};
}

async function indexSource(root, extensions, conversations = null, source = null, showProgress = false, prepared = null) {
  const config = app.settings;
  const meta = metadataSource(root);
  if (meta) {
    const data = prepared || await prepareCatalog(meta);
    if (pathKey(data.directory) !== pathKey(root)) throw new Error(tr("清单位置已改变，请重新添加元数据来源。"));
    meta.summary = data.summary;
    extensions = "txt";
  }
  // Rescans use the model already published in this workspace.
  const reusingModel = Boolean(source?.last_success_generation != null || (source && app.publishedWorkspace));
  if (showProgress) showScanProgress({ stage: reusingModel ? tr("正在打开现有索引") : tr("正在准备语义索引模型，首次使用可能需要下载 E5"), path: root });
  const model = reusingModel || config.testModel ? null : await prepareModel(config.workspace, config.model, true);
  const report = await perform({
    action: "ingest", workspace: config.workspace, root, file: Boolean(source?.file || conversations),
    extensions: extensions || null, model, test_model: !reusingModel && config.testModel,
    im_conversations: conversations, expected_source_id: source?.source_id ?? null,
  }, { scanProgress: showProgress });
  const { added, updated, moved, deleted, unchanged } = report.scan;
  const summary = [meta?.summary,tr("新增 @ · 更新 @ · 移动 @ · 删除 @ · 未变化 @", added, updated, moved, deleted, unchanged), speechScanSummary(report.scan), skipSummary(report.scan)].filter(Boolean).join("\n");
  const result = { summary, scan: report.scan, generation: report.generation, reused: report.reused_generation };
  await refreshStatus();
  const registered = app.sources.find(source => source.source_id === report.source_id);
  const registeredPath = registered?.root || root;
  if (report.scan.visual_files && (!report.reused_generation || showProgress)) scheduleVision(config.workspace, report.source_id);
  const key = sourceKey(config.workspace, registeredPath);
  app.scanReports.set(key, result);
  if (!report.reused_generation) enqueueEnrichment(config.workspace, registeredPath);
  if (showProgress || !report.reused_generation) activity(tr("扫描完成 · 新增 ")+added+tr(" · 更新 ")+updated,registeredPath);
  if (showProgress) void refreshHostConnection(true);
  app.settings.sourceProfiles ||= {};
  app.settings.sourceProfiles[key] = extensions || "";
  app.settings.formatRoots ||= {};
  if (!meta && !source && !conversations && showProgress) {
    if (!extensions && (scanPolicy().unknown || scanPolicy().large)) app.settings.formatRoots[key] = true;
    else delete app.settings.formatRoots[key];
  }
  localStorage.setItem(storage, JSON.stringify(app.settings));
  renderSources(app.sources);
  const companion = !meta && formatCompanion(root);
  if (!meta && !conversations && (showProgress && companion || !extensions && app.settings.formatRoots[key] && needsCompanion(root,report.scan))) {
    // Once registered the companion watches the original directory itself.
    if (showProgress || !companion) {
      if (showProgress) $("scan-stage").textContent = tr("正在分析未知格式…");
      const detail = await discoverUnknown(root);
      if (detail) result.summary += "\n"+detail;
      if (detail && !companion) applyMonitoringSettings();
    }
  }
  if (showProgress && !app.reading) notify(tr("已扫描 @\n@@", registeredPath, summary, report.scan.failed_paths ? tr("\n跳过 @ 个路径，详见扫描报告。", report.scan.failed_paths) : ""));
  return result;
}

async function prepareModel(workspace, model, forIndex = false) {
  const key=JSON.stringify([workspace,model]);
  if (!forIndex && app.prepared?.key===key && performance.now()<app.prepared.until
      && (await api.invoke("resource_policy",{mode:null})).model_worker) return app.prepared.directory;
  const result = await perform({ action: "model_prepare", workspace, model: model || null, for_index: forIndex })
    .catch(error => { app.localModels?.interrupted("e5", error); throw error; });
  app.prepared=!forIndex && result.directory ? {key,directory:result.directory,until:performance.now()+60000} : null;
  return result.directory;
}

// Merge requests per source. An import finishing during inference gets a
// second pass because the running reader sees only the previous generation.
const visionJobs = new Map();
let visionBusy = false;
function scheduleVision(workspace, source_id = null) {
  if (!workspace || !app.localModels?.enabled("vision")) return;
  const key = JSON.stringify([workspace,source_id]);
  visionJobs.set(key,{workspace,source_id});
  void pumpVision();
}
async function pumpVision() {
  if (visionBusy || !visionJobs.size) return;
  const [key, request] = visionJobs.entries().next().value;
  visionJobs.delete(key);
  const { workspace } = request;
  const show = message => {
    if (app.settings.workspace === workspace) $("vision-index-status").textContent = message;
  };
  visionBusy = true;
  $("vision-index").disabled = true;
  try {
    if (!app.localModels.enabled("vision")) return;
    show(tr("正在后台准备视觉模型，可继续添加目录。"));
    await app.localModels.prepare("vision");
    if (!app.localModels.enabled("vision")) {
      show("");
      return;
    }
    show(tr("正在后台更新视觉索引，可继续添加目录。"));
    const report = await perform({ action:"vision", workspace, source_id:request.source_id });
    show([tr("新增 @ 项，复用 @ 项，失败 @ 项", report.indexed, report.reused, report.failed), ...report.errors].join("\n"));
  } catch (error) {
    if (/index changed; retry/.test(String(error)) && !request.retried) {
      if (!visionJobs.has(key)) visionJobs.set(key,{ ...request, retried:true });
    } else {
      show(tr("视觉索引未完成，文字检索仍可用。@ ", String(error)));
    }
  } finally {
    visionBusy = false;
    $("vision-index").disabled = false;
    void pumpVision();
  }
}

const enrichmentKey = storage + ".enrichment";
function saveEnrichment() {
  localStorage.setItem(enrichmentKey, JSON.stringify(app.enrichQueue));
}
function enqueueEnrichment(workspace, root) {
  if (!app.settings.agentMaintain || metadataSource(root)) return;
  app.enrichQueue = app.enrichQueue.filter(job => pathKey(job.workspace) !== pathKey(workspace) || pathKey(job.root) !== pathKey(root));
  app.enrichQueue.push({ workspace, root });
  saveEnrichment();
  scheduleEnrichment();
}
function scheduleEnrichment(delay = 8000) {
  clearTimeout(app.enrichTimer);
  const status = $("agent-maintain-status");
  const jobs = app.enrichQueue.filter(item => pathKey(item.workspace) === pathKey(app.settings.workspace));
  const runnable = jobs.filter(item => !item.slidesReady || app.llm?.has_key);
  const job = runnable.find(item => !item.retryAt || item.retryAt <= Date.now());
  if (!app.settings.agentMaintain || !job || app.enrichRunning) {
    if (app.enrichRunning) return;
    if (!app.settings.agentMaintain) status.textContent = tr("已暂停。");
    else if (runnable.length) app.enrichTimer = setTimeout(scheduleEnrichment, Math.max(0, Math.min(...runnable.map(item => item.retryAt)) - Date.now()));
    else if (!app.llm?.has_key && jobs.length) status.textContent = tr("已完成本地处理。配置大模型后可继续整理标题和知识。");
    else if (!status.textContent) status.textContent = tr("等待来源扫描。");
    return;
  }
  app.enrichTimer = setTimeout(async () => {
    if (app.busy || app.reading || app.largeWorker || app.maintaining || app.batchHolds || app.restarting) { scheduleEnrichment(); return; }
    if (!app.sources.some(source => source.enabled && pathKey(source.root) === pathKey(job.root))) {
      app.enrichQueue = app.enrichQueue.filter(item => item !== job);
      saveEnrichment();
      scheduleEnrichment();
      return;
    }
    app.enrichRunning = true;
    status.textContent = tr("后台维护 @", job.root);
    let retryAt = 0;
    let remaining = true;
    try {
      const slides = !job.slidesReady;
      const report = await api.invoke("enrich_source", { workspace: job.workspace, root: job.root, slides });
      if (slides) {
        job.slidesReady = !report.remaining;
        status.textContent = report.remaining ? tr("课件索引 · 本批 @ 张图片，@ 条公式", report.images, report.formulas) : tr("课件图片处理完成");
      } else {
        remaining = Boolean(report.remaining);
        status.textContent = report.titles!=null ? (report.remaining ? tr("后台整理片段标题 · 本批 @ 个",report.titles) : tr("片段标题已整理")) : tr("已处理 @ 个片段 · @ 条有原文支持的知识记录@", report.objects, report.claims || 0, report.remaining ? tr(" · 还有片段待处理") : "");
      }
    } catch (error) {
      retryAt = Date.now() + 120_000;
      status.textContent = tr("维护暂缓 · @", String(error));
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
    status.textContent = tr("正在监控已登记数据源…");
    void watchSourceChanges(epoch);
    return;
  }
  app.pendingSources.clear();
  void api.invoke("observe_sources", { sources: [], takeChanges: false }).catch(() => {});
  if (!app.settings.watch) return;
  const interval = Number(app.settings.watchInterval) * 1000;
  const due = new Date(Date.now() + interval).toLocaleTimeString();
  status.textContent = [app.lastMaintenance, tr("下次维护 @", due)].filter(Boolean).join(" · ");
  app.maintenanceTimer = setTimeout(async () => {
    if (app.busy || app.batchHolds || app.restarting) {
      app.lastMaintenance = tr("本轮已有任务运行，维护顺延");
    } else {
      await scanTask(tr("正在定时维护数据源…"), async () => {
        const workspace = app.settings.workspace;
        const profiles = app.settings.sourceProfiles || {};
        const sources = app.sources.filter(source => source.enabled && (source.sharded || Object.hasOwn(profiles, sourceKey(workspace, source.root))));
        let completed = 0;
        const failures = [];
        for (const source of sources) {
          if (source.sharded) { enqueueLargeScan(workspace,source.source_id,source.root,false); continue; }
          status.textContent = tr("正在维护 @", source.root);
          setTaskLabel("maintenance", status.textContent);
          try {
            await indexSource(source.root, profiles[sourceKey(workspace, source.root)], null, source);
            completed++;
          } catch (error) { failures.push(`${source.root} · ${String(error)}`); }
        }
        app.lastMaintenance = [new Date().toLocaleTimeString(), tr("已维护 @ 个来源", completed), ...failures].join(" · ");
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
  const sources=ready.map(s=>{
    const meta=metadataSource(s.root);
    return {id:s.source_id,root:meta?.git?meta.root+"/.git":meta?.root || s.root,file:s.file};
  });
  const paths = new Map(ready.map(s => [s.source_id, s.root]));
  try {
    const changes = await api.invoke("observe_sources", { sources, takeChanges: !app.busy });
    if (epoch !== app.maintenanceEpoch) return;
    for (const id of changes.changed) app.pendingSources.add(id);
    for (const id of app.pendingSources) if (!paths.has(id) || changes.unavailable.includes(id)) app.pendingSources.delete(id);
    const notices = [ready.length ? tr("监控 @ 个来源", ready.length - changes.unavailable.length) : tr("暂无可监控来源")];
    if (enabled.length > ready.length) notices.push(tr("@ 个来源需先手动扫描一次，确认文件类型", enabled.length - ready.length));
    if (changes.unavailable.length) notices.push(tr("来源不可用，保留现有索引：@", changes.unavailable.map(id => paths.get(id)).join("、")));
    const warning = changes.warnings[0];
    if (warning) notices.push(warning + tr("。可改用定时增量扫描。"));
    const id = [...app.pendingSources].find(id => id !== app.largeWorker?.id);
    if (id && !app.busy && !app.batchHolds && !app.restarting) {
      app.pendingSources.delete(id);
      const root = paths.get(id);
      const target=ready.find(s=>s.source_id===id);
      // Prefer the last saved path only after the watcher's quiet period. Ambiguous
      // operations (renames, deletes, several paths) require full reconciliation.
      const edit=changes.edits?.[id];
      if (edit && target && !target.file && !metadataSource(root) && (target.sharded || edit[1])) {
        try {
          const result=await libraryRequest("priority",target,{relative:edit[0]});
          if (workspace!==app.settings.workspace || epoch!==app.maintenanceEpoch) return;
          if(result.done){
            app.lastMaintenance=tr("已合并保存并优先更新 ")+edit[0]+tr(" · 第 ")+result.generation+tr(" 代");
            activity(tr("合并保存并更新"),edit[0]);
            await refreshStatus();
            status.textContent=app.lastMaintenance;
            return;
          }
        } catch { /* fall through to a normal incremental pass */ }
      }
      if (target?.sharded) {
        enqueueLargeScan(workspace,id,root,false);
        return;
      }
      app.maintaining=true;
      setBusy(true);
      status.textContent = tr("正在增量扫描 @", root);
      setTaskLabel("maintenance", status.textContent);
      try {
        const { scan, summary, generation, reused } = await indexSource(root, profiles[sourceKey(workspace, root)], null, ready.find(source => source.source_id === id));
        app.lastMaintenance = `${new Date().toLocaleTimeString()} ${reused ? tr("索引无变化") : tr("已发布第 @ 代", generation)} · ${summary.replaceAll("\n", " · ")}${scan.failed_paths ? tr(" · 跳过 @ 个路径", scan.failed_paths) : ""}`;
      } catch (error) {
        app.lastMaintenance = tr("更新 @ 失败 · @", root, String(error));
      } finally {
        app.maintaining=false;
        if(!app.reading) setBusy(false);
        setTaskLabel("maintenance", null);
        void pumpLargeScans();
      }
    }
    if (app.pendingSources.size) notices.push(tr("@ 个来源待更新", app.pendingSources.size));
    if (epoch === app.maintenanceEpoch) status.textContent = [...notices, app.lastMaintenance].filter(Boolean).join(" · ");
  } catch (error) {
    if (epoch === app.maintenanceEpoch) status.textContent = tr("无法读取文件监控状态 · @", String(error));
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

const { hostButtons, refreshHostConnection, bindHostConnection } = createHostConnection({
  $, api, app, task, notify, visiblePath, confirmProject, clipboard,
});

function catalogForCitation(source) {
  const directory = source.path.replace(/[\\/][^\\/]+$/, "");
  return metadataSource(directory);
}
function localTime(s) {
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return s;
  const pad = n => String(n).padStart(2,"0");
  return (d.getFullYear()!==new Date().getFullYear() ? d.getFullYear()+"/" : "") +
    (d.getMonth()+1)+"/"+d.getDate()+" "+pad(d.getHours())+":"+pad(d.getMinutes());
}
// The graph joins only visible results within this query. It never loads adjacent sources.
function gitHit(item) {
  const meta = catalogForCitation(item.source);
  if (!meta?.git) return null;
  const lines = (item.excerpt || "").trimEnd().split(/\r?\n/);
  const root = pathKey(meta.root);
  const name = item.source.path.split(/[\\/]/).pop();
  if (name === "repository.txt") {
    const head = lines.find(line=>/^HEAD [a-f0-9]{40,64}$/.test(line))?.slice(5);
    return {title:lines[0], root, head, summary:lines.slice(1).map(l=>l.startsWith("HEAD ") ? l.slice(0,17) : l).join("  ·  ")};
  }
  const oid = name.replace(/\.txt$/,"");
  const paths = lines.slice(5).filter(Boolean);
  const date = lines[3]?.replace(/^提交时间 /,"");
  const title = lines[1] && lines[1]!==tr("未收录提交标题") ? lines[1] : tr("提交 ")+oid.slice(0,12);
  return {title,root,oid,paths,summary:[date && localTime(date),paths.length && tr("变更 ")+paths.slice(0,4).join("、")+(paths.length>4 ? tr(" 等") : "")].filter(Boolean).join("  ·  ")};
}
function graphHit(item) {
  const git = gitHit(item);
  return git ? {...item,label:git.title,git} : {...item,documentPath:pathKey(item.source.path)};
}
function citation(source) {
  const visual = source.visual;
  let media = "";
  if (visual?.type === "video_frame") {
    const seconds = (visual.timestamp_ms / 1000).toFixed(3);
    media = visual.shot ? tr("镜头 · @–@ 秒 · 预览 @ 秒", (visual.shot[0] / 1000).toFixed(2), (visual.shot[1] / 1000).toFixed(2), seconds) : tr("视频帧 · @ 秒", seconds);
  } else if (["video_subtitle", "external_subtitle", "transcript"].includes(visual?.type)) {
    const kind = visual.type === "external_subtitle" ? tr("外置字幕 ") + visual.name :
      visual.type === "transcript" ? tr("本地转写") : tr("内嵌字幕");
    media = tr("@ · @–@ 秒", kind, (visual.start_ms / 1000).toFixed(2), (visual.end_ms / 1000).toFixed(2));
  } else if (visual?.tile) {
    const [x, y, width, height] = visual.tile;
    media = tr("图像区域 · (@, @) · @ × @", x, y, width, height);
  } else if (visual) {
    media = tr("整张图像 · @ × @", visual.width, visual.height);
  }
  const lines = source.start_line && !visual
    ? tr("第 @@ 行", source.start_line, source.end_line !== source.start_line ? `–${source.end_line}` : "")
    : "";
  const location = [media, source.page ? tr("第 @ @", source.page, source.offset_basis === "office-pptx-slide-utf8-v1" ? tr("张幻灯片") : tr("页")) : null, lines, source.message_id ? tr("消息 @", source.message_id) : null].filter(Boolean).join(" · ");
  const meta = catalogForCitation(source);
  if (meta?.git) {
    const file = source.path.split(/[\\/]/).pop();
    return [meta.root, file==="repository.txt" ? tr("Git 仓库概览") : tr("Git 提交 ")+file.slice(0,12), lines, tr("快照版本 ")+source.version].filter(Boolean).join(" · ");
  }
  if (meta) return [meta.root, (meta.discover ? tr("格式发现快照 ") : tr("元数据清单 ")) + source.path.slice(-68, -56), lines, tr("清单版本 ") + source.version].filter(Boolean).join(" · ");
  return tr("@@ · 版本 @", source.path, location ? " · " + location : "", source.version);
}
const citationStatus = {
  stale: tr("原件已变更，请重新扫描数据源。"),
  missing: tr("引用无法读取。请检查来源是否已停用、移除，或原件是否已删除。"),
  disabled: tr("此来源已停用。"),
  version_mismatch: tr("引用版本已变更，请重新检索。"),
};
async function verifyEvidence(workspace, id, version, pictures=false) {
  if (!id || !Number.isSafeInteger(version) || version < 1) throw new Error(tr("引用缺少对象或版本，请重新检索。"));
  if (id.startsWith("linked:")) return app.links.verify(id, version);
  const record = await perform({ action: "evidence", workspace, object_id: id, file_version: version, pictures });
  if (record.status !== "current" || !record.source || record.source.version !== version) {
    throw new Error(citationStatus[record.status] || tr("无法核对这条引用，请重新检索。"));
  }
  return record;
}
function renderOriginal(text,pictures) {
  const body=$("evidence-text"), images=$("slide-pictures");
  body.replaceChildren();
  images.replaceChildren();
  let table;
  for (const line of (text || tr("该对象仅包含位置记录。")).split("\n")) {
    if (line.startsWith("|") && line.endsWith("|") && line.length>2) {
      if (!table) { table=node("table"); body.append(table); }
      const tag=table.rows.length?"td":"th";
      const row=table.insertRow();
      for(const value of line.slice(1,-1).split(/(?<!\\)\|/u))row.append(node(tag,value.replaceAll("\\|","|")));
    } else {
      table=null;
      body.append(document.createTextNode(line+"\n"));
    }
  }
  const expected=Number(text.match(/\[嵌入图片 × (\d+)\]/u)?.[1] || 0);
  if(expected>pictures.length) images.append(node("p",tr("已显示 @ / @ 张图片，其他图片请打开原件查看。",pictures.length,expected),"subtle"));
  for(const pic of pictures) {
    if (!["image/png","image/jpeg"].includes(pic.mime)) continue;
    const figure=node("figure"), img=node("img");
    img.src="data:"+pic.mime+";base64,"+pic.base64;
    img.alt=tr("幻灯片原图");
    figure.append(img);
    if(pic.formula){
      const details=node("details");
      details.append(node("summary",tr("公式识别 · 请对照原图核实")),node("code",pic.formula));
      figure.append(details);
    }
    images.append(figure);
  }
}
function previewEvidence(workspace, id, version, quote = null) {
  // Search matches can paint before the supplementary memory query returns.
  if (app.reading) {
    app.pendingPreview={page:app.page,generation:app.searchGeneration,
      open:()=>{if (!$("evidence-dialog").open) void previewEvidence(workspace,id,version,quote);}};
    notify(tr("正在完成当前检索，随后核对原文…"));
    return;
  }
  return readTask(tr("正在核对原件与引用版本…"), async () => {
    const record = await verifyEvidence(workspace, id, version,true);
    const text = record.text ?? record.excerpt ?? "";
    if (quote && !text.includes(quote)) throw new Error(tr("当前对象中未能核对这段引句，请重新扫描。"));
    $("evidence-location").textContent = citation(record.source) +
      (catalogForCitation(record.source) ? tr(" · 仅验证扫描时的快照，未校验原始文件") : "");
    const info = $("message-info");
    info.replaceChildren();
    info.hidden = !record.message;
    if (record.message) {
      const message = record.message;
      for (const [label, value] of [
        [tr("会话"), message.conversation_title], [tr("会话 ID"), message.raw_conversation_id],
        [tr("发送者"), [message.display_name, message.author_id].filter(Boolean).join(" · ")],
        [tr("角色"), message.role], [tr("发送时间"), message.created_at_utc || message.created_at],
        [tr("回复消息"), message.reply_to_id], [tr("线程根消息"), message.thread_root_id],
      ]) {
        if (value) info.append(node("dt", label), node("dd", value));
      }
    }
    renderOriginal(text,record.pictures || []);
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
        result.textContent = tr("正在核对证据并请求模型…");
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
    $("locate-evidence").hidden=id.startsWith("linked:");
    $("open-original").hidden=$("locate-evidence").hidden || !!catalogForCitation(record.source);
    $("open-original").onclick=async()=>{
      try { notify(await api.invoke("open_original",{workspace,objectId:id,version})); }
      catch(error){$("evidence-dialog").close();notify(String(error),true);}
    };
    $("locate-evidence").onclick = () => readTask(tr("正在验证原件位置…"), async () => {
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
    $("evidence-dialog").scrollTop=0;
    notify("");
  });
}
function renderEvidence(data, append = false) {
  if (!append) {
    app.searchContext = data.context || null;
    app.graphView?.reset(); app.memoryTopics?.reset();
    if ($("search-source").value) $("graph-memory-guide").textContent=tr("切到全部已启用数据源，可同时检索记忆");
    $("proactive-results").hidden = true;
    $("proactive-items").replaceChildren();
  }
  app.graphView?.add((data.evidence || []).map(graphHit), !$("search-source").value && $("retrieval-mode").value!=="vision");
  // Keep container edges in the graph, but never offer an empty file
  // vertex as a separate citation when the actual passage is visible.
  const passages=new Set((data.evidence || []).filter(r=>r.excerpt?.trim()).map(r=>r.object_id));
  data={...data,evidence:(data.evidence || []).filter(r=>!(r.kind==="file" && !r.excerpt && passages.has(r.root_id)))};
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
      ? tr("返回的摘录中没有完整匹配该代号的原文。以下仅为相似资料，请核对后再引用。")
      : tr("以下是可能相关的资料，请核对原文后选择要引用的内容。");
  }
  app.searchGeneration = data.generation;
  $("hit-count").textContent = $("result-count").textContent = app.evidence.length || "";
  const stale = data.stale_sources?.length;
  const decision = app.searchContext?.citations.find(item => item.decision)?.decision;
  const states = { confirmed: tr("已确认"), withdrawn: tr("已撤回，后续待确认"), conflict: tr("同日记录冲突"), pending: tr("证据待核对") };
  const temporal = decision ? tr(" · 截至 @，@", decision.as_of, states[decision.state]) : "";
  $("evidence-generation").textContent = data.generation == null ? "" : tr("检索快照 · 第 @ 代@@", data.generation, stale ? " · " + stale + tr(" 处原件已变更") : "", temporal);
  $("copy-context").disabled = !app.checked.size;
  const holder = $("evidence");
  if (!app.evidence.length) return hideEmpty(holder, data.stale_sources?.length ? tr("原件已变更，请重新扫描数据源后检索。") : emptySearchHint());
  const excerptOrigins = new Map();
  const records = (append ? data.evidence : app.evidence).map((item, pageIndex) => {
    const index = offset + pageIndex;
    const row = node("article", undefined, "evidence-item");
    const include = node("input");
    include.type = "checkbox";
    include.checked = app.checked.has(index);
    include.disabled = !item.excerpt?.trim();
    include.setAttribute("aria-label", tr("将证据 @ 加入引用", index + 1));
    include.addEventListener("change", () => {
      if (include.checked) app.checked.add(index);
      else app.checked.delete(index);
      $("copy-context").disabled = !app.checked.size;
    });
    const details = node("div");
    const mediaRelation = { VISUAL_MATCH: tr("画面匹配"), REFERENCES_MEDIA: tr("引用媒体"), REFERENCED_BY: tr("被原文引用"),
      ALIGNED_MEDIA: tr("同一视频时间段"), ADJACENT_TRANSCRIPT: tr("相邻语音片段"), TARGET_MATCH: tr("定向检索命中") };
    const catalog = catalogForCitation(item.source);
    const git = gitHit(item);
    const title = git ? git.title || tr("Git 快照") : catalog ? (/^(仅元数据|格式解析)快照 · /.test(item.excerpt) ? item.excerpt.split("\n")[0] : catalog.discover ? tr("格式发现快照") : tr("元数据快照")) : item.source.path.split(/[\\/]/).pop();
    const origin = catalog?.git ? tr("Git 版本快照") : item.feedback_recall ? tr("按漏召反馈补回") : catalog ? tr("仅核对快照") : containsQuery(item) ? tr("原文匹配") : mediaRelation[item.relation] || (item.depth ? tr("关联资料") : tr("相关资料"));
    decorateResult(row, {...item,git:catalog?.git});
    const location = citation(item.source);
    const rawPath = catalog?.root || item.source.path;
    const pathLabel = rawPath.split(/[\\/]/).filter(Boolean).slice(-2).join(" / ");
    const pathNote = node("p",location.replace(rawPath,pathLabel),"evidence-path");
    pathNote.title = location;
    details.append(node("strong", (git || catalog ? title : item.summary_title || title)), node("span",origin,"result-type"),pathNote);
    if (item.excerpt) {
      const body=git?.summary || item.excerpt;
      const first=excerptOrigins.get(body);
      if (first!=null && !item.source.message_id) {
        const duplicate=node("details");
        duplicate.append(node("summary",tr("与第 @ 条摘录相同，展开查看",first+1)),node("p",body,"excerpt"));
        details.append(duplicate);
      } else {
        if(!item.source.message_id) excerptOrigins.set(body,index);
        const visible=body.startsWith(item.summary_title+"\n")?body.slice(item.summary_title.length+1):body;
        if(visible.trim())details.append(node("p",visible,"excerpt"));
      }
    }
    if (item.domain_fields?.length) {
      const fields = node("details", undefined, "domain-fields");
      fields.append(node("summary", tr("原文字段 · ") + item.domain_fields.length));
      for (const field of item.domain_fields) fields.append(node("p", field.quote, "subtle"));
      details.append(fields);
    }
    if (item.path?.length) {
      const trace = node("details");
      trace.append(node("summary", tr("查看关联依据")));
      for (const step of item.path) {
        const label = mediaRelation[step.relation] || step.relation;
        const confidence = typeof step.confidence === "number" ? tr(" · 置信度 @", step.confidence.toFixed(2)) : "";
        trace.append(button(label + confidence,
          () => previewEvidence(app.settings.workspace, step.evidence_id, step.evidence_version)));
      }
      details.append(trace);
    }
    const actions = node("div", undefined, "evidence-actions");
    actions.append(button(tr("核对原文"), () => previewEvidence(app.settings.workspace, item.object_id, item.source.version), "secondary"));
    if (app.graphView?.has(item.object_id,item.source.version)) {
      actions.append(button(tr("在图谱中显示"),()=>app.graphView.locate(item.object_id,item.source.version)));
    }
    if (item.excerpt?.trim()) actions.append(button(tr("复制引用"), () => copyContext([index])));
    if (item.share) actions.append(button(tr("提取共享记忆"),item.share));
    if (item.contribute) actions.append(button(tr("添加关联记忆"),item.contribute));
    if (app.feedbackTask && !$("search-source").value && !catalog) feedbackButtons(actions,item,app.feedbackTask);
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
    throw new Error(tr("资料或检索结果已变化，请重新检索。"));
  }
  const related = result.related.map(item => ({
    ...item, relation: tr("相关实体"), depth: item.path.length,
    root_id: item.path[0].from_id, root_version: item.path[0].from_version,
    relation_evidence_id: item.path.at(-1).evidence_id,
    relation_evidence_version: item.path.at(-1).evidence_version,
  }));
  renderEvidence({ ...result, evidence: [...result.matches, ...related] }, append);
  setRelatedSearch(request, result.next_cursor);
}
function loadRelated() {
  const page = app.relatedSearch;
  if (!page || (app.busy && !app.maintaining) || page.request.workspace !== app.settings.workspace) return;
  return readTask(tr("正在加载更多相关实体…"), async () => {
    const result = await perform({ ...page.request, cursor: page.cursor });
    if (app.relatedSearch !== page) return;
    renderRelated(result, page.request, true);
    notify(result.graph_truncated ? tr("关联分析达到本次计算上限。") : "");
  });
}
function searchEvidence(repair = false) {
  const query = $("question").value.trim();
  if (!query) return;
  setRelatedSearch();
  const source = $("search-source").value || null;
  const partitioned = source ? app.largeSources.has(source) : [...app.largeSources.values()].some(entry => entry.enabled && entry.published > 0);
  app.searchQuery = query;
  const linked=app.libraryRange && !source;
  const canLearn=!linked && !source && ["lexical","hybrid","vector"].includes($("retrieval-mode").value);
  app.feedbackTask=canLearn ? {query,workspace:app.settings.workspace,task_id:crypto.randomUUID()} : null;
  if (!canLearn) app.correction=null;
  showCorrection();
  const mode = $("retrieval-mode").value;
  $("analytic-result").hidden=true;
  const searchTask=(label,operation)=>(repair ? task : readTask)(label,()=>app.links.withProgress(linked,operation));
  if (linked) return searchTask(tr("正在分别检索并合并引用…"),async id=>{
    $("search-repair").hidden=true;
    const range=app.libraryRange;
    const limit=searchRange[$("search-range").value].top_k;
    const result=await app.links.search(query,mode,limit,null,id);
    if(range!==app.libraryRange || $("search-source").value || $("question").value.trim()!==query) return;
    renderEvidence(result);
    notify("");
  });
  if (!repair && !source && mode==="hybrid" && app.insights?.tryRoute(query)) return;
  if (mode === "multimodal") return searchTask(tr("正在合并文字、画面和已验证的关系…"), async () => {
    $("search-repair").hidden = true;
    const range = $("search-range").value;
    const result = await perform({
      action: "multimodal_search", workspace: app.settings.workspace, query, source_id: source,
      graph: { small: "off", medium: "media", large: "all" }[range],
      llm: $("multimodal-llm").value,
    });
    renderEvidence(result);
    if (!source) void app.memoryTopics.search(app.settings.workspace,query);
    const notes = [];
    if (result.stats.vision_status === "no_index") notes.push(tr("当前范围暂无视觉索引，可在数据源页查看后台进度。"));
    if (result.stats.vision_status === "unavailable") notes.push(tr("视觉模型暂不可用，已返回能够核对的其他证据。"));
    if (result.stats.rerank_status === "fallback") notes.push(tr("LLM 重排未完成，已使用本机排序。"));
    if (result.stats.rerank_status === "text_fallback") notes.push(tr("带图重排未完成，已用文字节选重排。"));
    notify(notes.join("\n"));
  });
  if (mode === "vision") return searchTask(tr("正在本机匹配画面…"), async () => {
    $("search-repair").hidden = true;
    const result = await perform({ action: "vision", query, workspace: app.settings.workspace, source_id: source });
    renderEvidence(result);
    if (!result.evidence.length) hideEmpty($("evidence"), tr("未找到匹配的画面。可在数据源页查看后台进度，或在通用设置检查视觉模型。"));
    notify("");
  });
  const range = $("search-range").value;
  const request = !source && mode !== "prepared" && !partitioned
    ? { action: "related", query, workspace: app.settings.workspace, retrieval_mode: mode,
        ...searchRange[range] }
    : { action: "search", query, workspace: app.settings.workspace,
        top_k: partitioned && mode==="hybrid" && $("answer-auto").checked ? 16 : 8,
        hops: (!source && mode === "prepared") || partitioned ? { small: 0, medium: 1, large: 2 }[range] : 0,
        retrieval_mode: mode, source_id: source };
  return searchTask(repair ? tr("正在补建本地索引，完成后重新检索…") : tr("正在检索证据…"), async () => {
    if (repair) await repairWorkspace(request.workspace);
    $("search-repair").hidden = true;
    try {
      if (mode !== "lexical" && !app.settings.testModel && !repair && !partitioned) {
        notify(tr("正在准备本地语义模型…"));
        await prepareModel(request.workspace, app.settings.model);
        notify(tr("正在检索证据…"));
      }
      const result = await perform(request);
      app.searchQuery = query;
      if (request.action === "related") renderRelated(result, request);
      else renderEvidence(result);
      if (result.table_analysis) app.insights.showTable(result.table_analysis);
      // Memory access is scoped by the local bridge, independent of whether
      // a regular (non-sharded) document generation has been published.
      if (!source) void app.memoryTopics.search(request.workspace, query);
      if (!source && (!partitioned || app.publishedWorkspace)) {
        try {
          const derived = await perform({ action: "proactive", workspace: request.workspace, query,
            graph: $("search-range").value !== "small", limit: searchRange[$("search-range").value].page_size });
          if (derived.generation === result.generation) renderProactive(derived.memories, request.workspace);
        } catch (error) {
          $("proactive-results").hidden = false;
          $("proactive-items").textContent = tr("暂时无法读取派生记忆 · @", String(error));
        }
      }
      notify(result.test_embedding ? tr("当前知识库使用测试向量。") :
        request.action === "related" && result.graph_truncated ? tr("关联分析达到本次计算上限。") : "");
    } catch (error) {
      if (!/lexical index unavailable/i.test(String(error))) throw error;
      renderEvidence({ evidence: [], generation: null });
      hideEmpty($("evidence"), tr("这个知识库尚缺关键词索引。补建后即可按关键词或混合方式检索。"));
      $("search-repair").hidden = false;
      notify(tr("仍可选择向量检索读取已有索引。"));
    }
  });
}
function renderProactive(memories, workspace) {
  if (!memories.length) return;
  const kinds = { preference: tr("自述偏好"), observed_activity: tr("已发生事件"),
    ownership_conflict: tr("负责人冲突"), successor_unverified: tr("待补证"), confirmed_handoff: tr("已核对的交接"), current_owner: tr("当前负责人") };
  const read = proof => previewEvidence(workspace, proof.evidence_id, proof.source.version);
  const list = memories.map(item => {
    const row = node("article", undefined, "source-row");
    const content = node("div");
    content.append(node("strong", `${kinds[item.kind] || item.kind} · ${item.summary}`));
    for (const claim of item.supports) {
      const proof = claim.evidence;
      const date = claim.reported_date_only ? tr("报告于 @，发生日期未确认", claim.effective_from) : claim.effective_from;
      content.append(button(`${date} · ${proof.quote}`, () => read(proof), "text-button"));
    }
    for (const proof of item.candidates) content.append(button(tr("待核对材料 · @", proof.quote), () => read(proof), "text-button"));
    content.append(button(tr("在图谱中显示"),()=>app.graphView.locate(item.id,1)));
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
    notify(copied ? done : tr("复制失败，请手动选择文本。"), !copied);
  }
}
function copyContext(single = null) {
  const indices = single || Array.from(app.checked).sort((a, b) => a - b);
  return readTask(tr("正在逐条核对所选证据与关联依据…"), async () => {
    const selected = [];
    if (indices.length && app.evidence[indices[0]].linked) {
      const items = indices.map(i=>app.evidence[i]);
      for (const item of items) {
        const proof = await app.links.verify(item.object_id,item.source.version);
        if (!proof.text?.trim()) throw Error(tr("当前对象缺少可复制的正文。"));
        for (const step of item.path || []) {
          await app.links.verify(step.evidence_id,step.evidence_version);
        }
        selected.push(tr("[@] @\n对象 @ · @\n@",selected.length+1,citation(proof.source),item.object_id,item.relation,proof.text.trim()));
      }
      return clipboard(selected.join("\n\n"),tr("已核对并复制所选内容与出处。"));
    }
    const chosen = new Set(indices.map(index => app.evidence[index].object_id));
    const compiled = app.searchContext;
    const useCompiled = !single && compiled?.citations.length &&
      compiled.citations.every(item => chosen.has(item.context_for || item.object_id));
    const verified = new Map();
    const immutableWorkspace = app.settings.workspace;
    const partitioned = [...app.largeSources.values()].some(source => source.enabled && source.published);
    let generation = null;
    const includePictures = new Set(indices.slice(0,3).map(i=>app.evidence[i].object_id));
    const check = async (id, version) => {
      const key = JSON.stringify([id, version]);
      if (!verified.has(key)) verified.set(key, await verifyEvidence(immutableWorkspace, id, version,includePictures.has(id)));
      const record = verified.get(key);
      if (!partitioned && generation !== null && record.generation !== generation) throw new Error(tr("核对期间索引已更新，请重新检索。"));
      generation = record.generation;
      return record;
    };
    for (const i of indices) {
      const item = app.evidence[i];
      const record = await check(item.object_id, item.source.version);
      if (!partitioned && item.depth > 0 && record.generation !== app.searchGeneration) throw new Error(tr("关联索引已更新，请重新检索后复制。"));
      await check(item.root_id, item.root_version);
      await check(item.relation_evidence_id, item.relation_evidence_version);
      for (const step of item.path || []) {
        await check(step.from_id ?? step.from, step.from_version);
        await check(step.to_id ?? step.to, step.to_version);
        await check(step.evidence_id, step.evidence_version);
      }
      const transcriptions=(record.pictures || []).flatMap(pic=>pic.formula?[tr("公式识别 · 请对照原图核实")+" — "+pic.formula]:[]);
      const excerpt = [record.text ?? record.excerpt, ...transcriptions].join("\n");
      if (!excerpt?.trim()) throw new Error(tr("当前对象缺少可复制的正文。"));
      const fragment = compiled?.citations.find(c => c.object_id === item.object_id && c.file_version === item.source.version);
      if (!useCompiled && fragment?.message) {
        const m = fragment.message;
        const bytes = new TextEncoder().encode(record.text ?? excerpt);
        const quoted = new TextDecoder("utf-8", {fatal:true}).decode(bytes.slice(fragment.start_byte, fragment.end_byte));
        if (quoted !== fragment.excerpt) throw new Error(tr("聊天原句已变化，请重新搜索。"));
        const location = [m.conversation, m.speaker || m.role, m.time || "", m.message_id || ""].join(" · ");
        selected.push("[" + item.object_id + " v" + fragment.file_version + " " + fragment.start_byte + "–" + fragment.end_byte + "] " + location + "\n" + quoted);
        continue;
      }
      selected.push(tr("[@] @\n对象 @ · @\n@", selected.length + 1, citation(record.source), item.object_id, item.relation, excerpt.trim()));
    }
    if (useCompiled) {
      const encode = new TextEncoder();
      const decode = new TextDecoder("utf-8", { fatal: true });
      for (const item of compiled.citations) {
        const record = await check(item.object_id, item.file_version);
        const text = encode.encode(record.text ?? record.excerpt ?? "");
        if (record.generation !== compiled.generation ||
            decode.decode(text.slice(item.start_byte, item.end_byte)) !== item.excerpt) {
          throw new Error(tr("无法核对会话上下文的原文引句，请重新检索。"));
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
      if (status.active_generation !== generation) throw new Error(tr("核对期间索引已更新，请重新检索。"));
    }
    const text = useCompiled ? compiled.text.trimEnd() : selected.join("\n\n");
    await clipboard(tr("检索代际 @\n\n@", app.searchGeneration, text), tr("已核对并复制所选内容与出处。"));
  });
}
function bind() {
  initAppearance({locals:()=>app.localLibraries||[], choosePage, busy:() => app.busy});
  bindLibraryTools();
  bindSourcePolicies();
  if (!app.workspaceError) app.connectors = bindConnectors({ api, $, app, refreshStatus });
  for (const [id, field] of [["add-folder","source-field"], ["add-git","git-root"], ["add-chat","im-file"], ["add-db","manifest-field"]]) {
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
  bindCloudServer({ $, api, app, node, button, clipboard, confirmProject });
  app.refreshLinks = bindLinks({ $, api, app, node, button, clipboard, choosePage });
  app.resetGuides = bindGuides($);
  app.memoryTopics = bindMemoryTopics({ $, app, api, node, button, previewEvidence });
  app.graphView = bindKnowledgeGraph({
    $,
    openProof: item => previewEvidence(app.settings.workspace, item.id, item.version),
    reveal: item => {
      if ($("knowledge-graph").classList.contains("wide")) $("graph-full").click();
      if (item.showTopic) return item.showTopic();
      const ref = item.proof || item;
      const index = app.evidence.findIndex(e => e.object_id===ref.id && e.source.version===ref.version);
      const row = $("evidence").children[index];
      if (!row) return previewEvidence(app.settings.workspace,ref.id,ref.version);
      if ($("all-hits").hidden) $("show-hits").click();
      row.tabIndex=-1;
      row.focus({preventScroll:true});
      row.scrollIntoView({block:"center"});
    },
    expand: async item => {
      let records;
      await readTask(tr("正在展开此节点…"), async () => {
        if (item.id.startsWith("linked:")) {
          const result=await app.links.search(app.searchQuery,"guided",searchRange[$("search-range").value].page_size,item);
          records=result.evidence.map(graphHit);
          notify("");
          return;
        }
        const partitioned = [...app.largeSources.values()].some(source => source.enabled && source.published);
        if (partitioned) await verifyEvidence(app.settings.workspace, item.id, item.version);
        else if (!app.settings.testModel) await prepareModel(app.settings.workspace, app.settings.model);
        const scope = searchRange[$("search-range").value];
        const reply = await perform({ action: "search", workspace: app.settings.workspace,
          query: app.searchQuery, focus_object: item.id, retrieval_mode: "guided", hops: 2, top_k: scope.page_size });
        if (!partitioned && reply.generation !== app.searchGeneration) throw new Error(tr("索引已更新，请重新检索再继续展开。"));
        records = reply.evidence.map(graphHit);
        notify("");
      });
      return records;
    }
  });
  $("more-related").addEventListener("click", loadRelated);
  app.scheduleVision = scheduleVision;
  $("vision-index").addEventListener("click", () => {
    if (!app.localModels.enabled("vision")) return notify(tr("请先在通用设置启用视觉模型。"), true);
    scheduleVision(app.settings.workspace);
  });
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
        result.textContent = tr("请选择 1 到 4 张证据。");
        return;
      }
      const question = $("multi-visual-question").value.trim();
      if (!question) return;
      $("multi-visual-send").disabled = true;
      result.textContent = tr("正在核对并发送所选证据…");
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
  for (const field of ["search-form","search-options"]) $(field).addEventListener("input", () => setRelatedSearch());
  document.querySelectorAll("button[data-page]").forEach((item) => item.addEventListener("click", () => choosePage(item.dataset.page)));
  app.providers = bindModelProviders({api,$,app,showLlmConfig,pathKey,
    registry: () => afterPreviousTask(() => perform({ action:"market", operation:{kind:"list"} }))});
  app.refreshMarket = bindMarket({ perform, task, afterPreviousTask,
    resetProvider: op => app.providers.reset(op),
    locateCatalog: () => api.invoke("choose_file"), notify });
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
    const job = app.largeWorker;
    if (!job || job.interrupt) return;
    job.progress = payload;
    if (job.workspace === app.settings.workspace) {
      const status = job.status || app.largeSources.get(job.id);
      const row = document.querySelector('[data-batch-summary="' + CSS.escape(job.id) + '"]');
      if (row && status) row.textContent = largeScanSummary(status);
    }
    drawLargeScan();
  });
  void window.__TAURI__.event.listen("large-scan-status",({payload}) => {
    if (app.largeWorker?.id !== payload.id || app.largeWorker.interrupt) return;
    app.largeWorker.status = payload;
    app.largeWorker.batchTotal = Math.max(app.largeWorker.batchTotal || 0,app.largeWorker.finished + payload.remaining);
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
      app.memoryTopics?.refresh();
      app.synthesis?.showPreference();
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
  $("engine-template").addEventListener("click", () => task(tr("正在读取模板…"), async () => {
    const response = await fetch("./postgres-template.json");
    if (!response.ok) throw new Error(tr("无法读取 PostgreSQL 模板。"));
    await clipboard(await response.text(), tr("已复制模板。请替换主机、数据库、用户名、密码和表，再保存为 .kb-engines.json 文件。"));
  }));
  for (const id of ["watch-field", "watch-mode", "watch-interval"]) $(id).addEventListener("change", applyMonitoringSettings);
  $("llm-form").addEventListener("submit", (event) => { event.preventDefault(); configureLlm("save"); });
  $("domain-text").addEventListener("input", () => {
    const input = $("domain-text");
    input.setCustomValidity(new TextEncoder().encode(input.value).length > 8192 ? tr("领域知识最多 8192 个 UTF-8 字节。") : "");
  });
  $("domain-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const workspace = app.settings.workspace;
    if (app.domainWorkspace !== workspace) return;
    const text = $("domain-text").value;
    task(tr("正在保存领域知识…"), async () => {
      const updated = await perform({ action: "agent_context", workspace, text });
      $("domain-text").value = updated.text;
      $("domain-status").textContent = updated.text ? tr("已保存。下一次本机 Agent 请求会使用这段文字。") : tr("领域知识已清空。");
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
  $("manifest-add").addEventListener("click", () => task(tr("正在核对数据库清单…"), async () => {
    const path = $("manifest-field").value.trim();
    if (!path) throw new Error(tr("请选择数据库清单文件。"));
    await changeDatabase(path, true);
    $("manifest-field").value = "";
    $("manifest-result").hidden = false;
    $("manifest-result").textContent = tr("已登记。运行统一 SQL 时会连接数据库。");
    notify("");
  }));
  $("copy-catalog").addEventListener("click", () => task(tr("正在读取 Catalog…"), async () => {
    const catalog = await perform({ action: "catalog", workspace: queryWorkspace(), fraud: app.settings.fraud || null });
    await clipboard(JSON.stringify(catalog, null, 2), tr("已复制当前 Catalog。"));
  }));
  $("cancel").addEventListener("click", () => api.invoke("cancel_query").catch((error) => notify(String(error), true)));
  $("sql").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); runQuery(); }
  });
  for (const id of ["sql", "sql-params"]) $(id).addEventListener("input", clearQueryOutput);
  $("example").addEventListener("change", ({ target }) => {
    if (sampleSql(target.value)) {
      selectExample(target.value);
      target.selectedIndex = 0;
      planQuery();
    }
  });
  $("use-workspace").addEventListener("click", () => selectExample(null));
  $("demo-create").addEventListener("click", () => task(tr("正在准备示例数据…"), async () => {
    await prepareExample();
    notify(tr("示例数据已就绪，可以运行查询。"));
  }));
  $("save-settings").addEventListener("click", () => task(tr("正在保存设置…"), async () => {
    const previous = app.settings.workspace;
    if (app.workspaceError || pathKey(previous)!==pathKey($("workspace-field").value.trim())) {
      await withBatchYield(async ()=>{
        await saveSettings();
        await loadLibrary();
        resumeLargeScans();
        await refreshHostConnection(true);
        await app.refreshLinks();
      });
    } else await saveSettings();
    notify(tr("设置已保存。"));
  }));
  $("preview-source").addEventListener("click", () => task(tr("正在本地预览目录…"), previewSource));
  bindHostConnection();
  const restoring = () => $("workspace-copy-mode").value === "restore";
  const moving = () => $("workspace-copy-mode").value === "move";
  $("workspace-copy-mode").addEventListener("change", () => {
    $("restore-fields").hidden = !restoring();
    $("restore-field").required = restoring();
    $("backup-select").textContent = restoring() ? tr("选择备份目录") : tr("选择上级目录");
    $("workspace-move-note").hidden = !moving();
    $("backup-label").textContent = moving() ? tr("迁移到新目录") : tr("备份目录");
    $("backup-field").placeholder = moving() ? tr("填写尚不存在的新知识库目录") : restoring() ? tr("含 backup-manifest.json 的目录") : tr("填写尚不存在的备份目录");
    $("copy-workspace-submit").textContent = moving() ? tr("迁移并切换") : restoring() ? tr("恢复并打开新知识库") : tr("创建备份");
  });
  $("start-workspace-move").addEventListener("click", () => {
    $("copy-workspace-panel").open = true;
    $("workspace-copy-mode").value = "move";
    $("workspace-copy-mode").dispatchEvent(new Event("change"));
    $("backup-field").value = "";
    $("backup-field").focus();
  });
  $("workspace-size").addEventListener("click", () => task(tr("正在核对知识库占用…"), async () => {
    const usage = await perform({ action: "workspace_size", workspace: app.settings.workspace });
    const mib = bytes => `${(bytes / 1024 ** 2).toLocaleString(undefined, { maximumFractionDigits: 2 })} MiB`;
    $("workspace-size-output").textContent = tr("总计 @ · Catalog @ · 当前向量 @ · 图 @ · 关键词 @", mib(usage.total_bytes), mib(usage.catalog_bytes), mib(usage.vector_bytes), mib(usage.graph_bytes), mib(usage.lexical_bytes));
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
    task(move ? tr("正在复制并核对知识库…") : restore ? tr("正在核对备份并恢复新知识库…") : tr("正在备份已发布的知识库…"), () => withBatchYield(async () => {
      $("copy-workspace-result").textContent = "";
      const backup = $("backup-field").value.trim();
      const workspace = restore ? $("restore-field").value.trim() : app.settings.workspace;
      const report = await perform(move ? { action: "workspace_migrate", workspace, destination: backup } : { action: "workspace_copy", workspace, backup_dir: backup, restore });
      if (move) {
        const prefix = `${pathKey(workspace)}|`;
        const profiles = app.settings.sourceProfiles || {};
        for (const [key, value] of Object.entries(profiles)) {
          if (key.startsWith(prefix)) {
            const movedKey = `${pathKey(backup)}|${key.slice(prefix.length)}`;
            profiles[movedKey] = value;
            if (app.settings.scanRules?.[key]) app.settings.scanRules[movedKey]=app.settings.scanRules[key];
            if (app.settings.formatRoots?.[key]) app.settings.formatRoots[movedKey] = true;
            const meta = app.settings.metadataSources?.[key];
            if (meta) app.settings.metadataSources[movedKey] = meta;
          }
        }
        app.settings.databaseSources.push(...databaseSources(workspace).map(entry => ({ ...entry, workspace: backup })));
        localStorage.setItem(storage + ".projects." + pathKey(backup), JSON.stringify(projects()));
        $("workspace-field").value = backup;
        await saveSettings();
        await refreshStatus();
        resumeLargeScans();
        void refreshHostConnection(true);
        $("copy-workspace-result").textContent = tr("已切换到 @ · 第 @ 代 · 核对 @ 个文件。旧知识库保留在 @。", backup, report.generation, report.verified_files, workspace);
        notify("");
        return;
      }
      if (restore) {
        localStorage.setItem(storage + ".projects." + pathKey(workspace), JSON.stringify(report.desktop_projects || []));
        $("workspace-field").value = workspace;
        $("source-field").value = "";
        $("watch-field").checked = false;
        resetConversationSelection();
        await saveSettings();
        await refreshStatus();
        resumeLargeScans();
        void refreshHostConnection(true);
      }
      $("copy-workspace-result").textContent = tr("@第 @ 代 · @ 个文件 · @", restore ? tr("已恢复") : tr("已备份"), report.generation, report.verified_files, restore ? workspace : backup);
      notify("");
    }));
  });
  $("im-preview").addEventListener("click", () => task(tr("正在读取会话清单…"), previewConversations));
  $("im-choose").addEventListener("click", () => task(tr("正在选择聊天导出…"), async () => {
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
  $("workspace-field").addEventListener("input", () => {
    $("workspace-error").hidden = true;
    $("workspace-field").removeAttribute("aria-invalid");
    discardForeignSource();
  });
  for (const id of ["source-field", "ext-field", "workspace-field"]) {
    $(id).addEventListener("input", () => $("source-preview").replaceChildren());
  }
  $("metadata-only").addEventListener("change", () => {
    $("source-preview").replaceChildren();
    updateScanMode();
  });
  $("ingest").addEventListener("click", () => {

    const root = $("source-field").value.trim();
    const extensions = $("ext-field").value.trim();
    const exists = app.sources.find(source => pathKey(source.root) === pathKey(root));
    if(exists?.sharded) $("large-directory").checked=true;
    if (!$("large-directory").checked) return scanWithDialog(root,extensions);
    return scanTask(tr("正在登记分批目录…"), () => withBatchYield(async () => {
      if (!root) throw new Error(tr("请选择要扫描的目录。"));
      checkSourcePath(root);
      const workspace = app.settings.workspace;
      const { source_id } = await perform({ action:"large_register", workspace, root, extensions:extensions || null,
        model:app.settings.testModel ? null : app.settings.model || null, test_model:app.settings.testModel });
      await refreshStatus();
      if (app.largeQueue.delete(source_id)) persistLargeJobs();
      enqueueLargeScan(workspace,source_id,root,true);
      notify("");
    },exists?.source_id ?? "new"));
  });
  $("im-ingest").addEventListener("click", () => {
    const selection = selectedConversations();
    if (!selection.length) return notify(tr("请先预览会话，并至少选择一个要导入的会话。"), true);
    return scanWithDialog($("im-file").value.trim(), "", selection);
  });
  $("refresh").addEventListener("click", () => task(tr("正在读取状态…"), async () => { await refreshStatus(); notify(""); }));
  $("repair").addEventListener("click", () => task(tr("正在重试索引构建…"), async () => {
    await repairWorkspace(app.settings.workspace);
    notify(tr("索引修复完成。"));
  }));
  $("reembed").addEventListener("click", () => scanTask(tr("正在重建向量索引…"), () => withBatchYield(async () => {
    await saveSettings();
    const model = await prepareModel(null, app.settings.model, true);
    await perform({ action: "reembed", workspace: app.settings.workspace, model });
    await refreshStatus();
    resumeLargeScans();
    notify(tr("模型已应用，新索引已发布。"));
  })));
  bindAnswer();
  $("retrieval-mode").addEventListener("change", () => {
    $("multimodal-options").hidden = $("retrieval-mode").value !== "multimodal";
  });
  $("search-source").addEventListener("change", () => {
    updateSearchScope();
    setRelatedSearch();
    renderEvidence({ evidence: [], generation: null });
    hideEmpty($("evidence"), $("search-source").value ? tr("将在所选数据源内检索直接命中，请重新检索。") : tr("输入问题，搜索已选范围。"));
  });
  $("evidence-dialog").addEventListener("close", () => {
    $("evidence-location").textContent = "";
    $("evidence-text").textContent = "";
    $("slide-pictures").replaceChildren();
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
    hideEmpty($("index-status"), tr("导入来源后即可查看索引状态。"));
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
  if (!api) return notify(tr("请从 Hetero KB 桌面应用打开此界面。"), true);
  void bindWindowClose($, notify).catch(error => notify(String(error), true));
  let existing = {};
  try { existing = JSON.parse(localStorage.getItem(storage) || "{}") || {}; }
  catch { localStorage.removeItem(storage); }
  const last = localStorage.getItem(storage + ".page");
  previewAnswerSetting($, storage, existing);
  if (last === "search") {
    $("search-form").querySelector("button[type=submit]").disabled = $("answer-go").disabled = true;
    showPage(last);
  }
  app.defaults = await api.invoke("defaults", { savedWorkspace: existing.workspace || null });
  $("app-version").textContent = `V${app.defaults.version}`;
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
  try {
    await prepareWorkspace(app.settings.workspace);
  } catch (error) {
    app.workspaceError = error.message;
  }
  [app.localModels, app.refreshComputeDevice] = await Promise.all([
    bindLocalModels({ app, api, $, node }),
    bindComputeSettings({ $, app, api, storage, notify }),
  ]);
  app.insights=bindInsights({$,app,perform,pathKey,databaseSources,storage,scanTask,readTask,indexSource,previewEvidence,notify,refreshStatus});
  bind();
  setBusy(true);
  if (["search", "general", "remote"].includes(last)) showPage(last);
  void bindUpdates({app,api,$,choosePage}).catch(()=>{
    $("update-state").textContent = tr("检查失败，请检查网络或稍后重试。");
  });
  try {
    showLlmConfig(await afterPreviousTask(() => perform({ action: "llm_config", mode: "show" })));
    if (!app.llm.has_key && legacyKeyFile) {
      app.llmKeyFile = legacyKeyFile;
      if (legacyModel) $("llm-model").value = legacyModel;
      updateLlmForm();
      llmFeedback(tr("已找到旧版保存的密钥文件路径。点击保存配置即可导入。"));
    }
  } catch (error) {
    app.llmReadFailed = true;
    app.synthesis.showPreference();
    $("llm-state").textContent = tr("读取配置失败");
    $("llm-url").value = "https://api.deepseek.com";
    $("llm-model").value = "deepseek-flash";
    llmFeedback(String(error));
  }
  if (!app.workspaceError) await app.providers.resume();
  selectExample(null);
  $("sql").value = "SELECT object_id, file_version, path, excerpt\nFROM knowledge.objects\nWHERE kind = 'chunk'\nLIMIT 20";
  chooseOutput("plan");
  try {
    if (app.workspaceError) {
      app.restoringRange = false;
      choosePage("library", true);
      notify(app.workspaceError, true);
      $("workspace-field").focus();
      return;
    }
    const ready = await afterPreviousTask(loadLibrary).catch(error => {
      notify(String(error), true);
      return false;
    });
    // Plugin provisioning may be slow. Keep it before catalog discovery for
    // newly published workspaces, but off the critical path for local UI.
    void refreshHostConnection(true).then(()=>app.refreshLinks(true)).finally(()=>{
      app.restoringRange = false;
      app.synthesis.showPreference();
    });
    const page = localStorage.getItem(storage + ".page");
    choosePage(page === "general" || page === "remote" ? page :
      ready ? (["sql", "search", "library", "sources", "plugins", "market", "llm"].includes(page) ? page : "search") : "sources", true);
    scheduleMaintenance();
    scheduleEnrichment();
  } finally {
    setBusy(false);
    document.body.dataset.ready = "true";
    void startLibraryTools().catch(e=>notify(String(e),true));
    if (!app.workspaceError) resumeLargeScans();
  }
}
start().catch((error) => notify(String(error), true));

function importEstimate(data) {
  const mb=data.selected_bytes/1048576;
  const heavy=Object.keys(data.extensions).some(k=>!/^(md|txt|rs|py|java|c|cpp|h|ts|js|sql|json|log|csv)$/i.test(k));
  const size=mb<1?tr("不足 1"):Math.ceil(mb).toLocaleString();
  const counts=data.selected_files;
  const basis=tr("候选 ")+counts.toLocaleString()+tr(" 个文件，原件共 ")+size+tr(" MiB（不复制原件）。")+
    (!app.publishedWorkspace && !app.settings.testModel?tr("本机未缓存时还需准备 E5 模型。"):"");
  if (!counts) return tr("没有可直接导入的文件。");
  if (heavy) return basis+tr("含复杂格式，解析耗时和索引大小取决于提取内容。");
  return basis+tr("按纯文本每 MiB 约 1,000 个片段、每片段 384 维浮点向量，粗估原始向量约 ")+
    Math.max(1,Math.ceil(Math.max(counts,mb*1000)*384*4/1048576))+tr(" MiB，另需正文、关系和临时空间。");
}
function activity(label,path="") {
  const key=projectStorage()+".activity";
  let entries=[];
  try{entries=JSON.parse(localStorage.getItem(key)||"[]");}catch{entries=[];}
  if(!Array.isArray(entries)) entries=[];
  if (label) {
    entries.unshift([Date.now(),label,path.split(/[\\/]/).pop()]);
    try{localStorage.setItem(key,JSON.stringify(entries.slice(0,30)));}catch{ /* A successful scan must not fail on local history quota. */ }
  }
  $("local-activity").replaceChildren(...entries.slice(0,30).map(([at,label,name])=>
    node("li",new Date(at).toLocaleString()+" · "+label+(name?" · "+name:""))));
  if (!entries.length) $("local-activity").append(node("li",tr("暂无本机活动。")));
}
function updateCoverage(){
  const scope=$("search-source").value;
  const sources=(app.sources||[]).filter(s=>s.enabled && (!scope || (s.source_id===scope)));
  let ready=0, snapshots=0, updating=0;
  const times=[];
  for(const s of sources){
    const part=app.largeSources.get(s.source_id);
    if (s.last_success_generation!=null || part?.published) ready++;
    if(metadataSource(s.root)) snapshots++;
    if(s.pending_jobs || ["scanning","building"].includes(s.scan_state) || part && part.phase!=="idle") updating++;
    if(s.last_success_utc) times.push(s.last_success_utc);
  }
  const coverage=$("coverage-note");
  coverage.textContent=(ready===sources.length ? ready+tr(" 个来源") : ready+" / "+sources.length+tr(" 个来源已索引"))+
    (updating ? " · "+updating+tr(" 个更新中") : "");
  coverage.title=[snapshots && tr("含 ")+snapshots+tr(" 个快照"), times.length && tr("最近成功 ")+localTime(times.sort().at(-1))].filter(Boolean).join(" · ");
}
function libraryRequest(action,source,fields={}){
  const workspace=app.settings.workspace;
  return api.invoke("library_action",{request:{workspace,action,source_id:source?.source_id,
    exclude:source ? sourceRules(source.root) : "",extensions:source && app.settings.sourceProfiles?.[sourceKey(workspace,source.root)] || "",...fields}});
}
async function toggleBatch(source,status){
  const workspace=app.settings.workspace;
  const resume=status.paused;
  try{
    await withBatchYield(async()=>{
      if(workspace!==app.settings.workspace) return;
      await libraryRequest(resume?"resume":"pause",source);
      if(workspace!==app.settings.workspace) return;
      status.paused=!resume;
      const latest=app.largeSources.get(source.source_id);
      if(latest) latest.paused=!resume;
      if (!resume && app.largeQueue.delete(source.source_id)) persistLargeJobs();
      if(resume) enqueueLargeScan(workspace,source.source_id,source.root,false,true);
      activity(resume?tr("继续分批扫描"):tr("暂停分批扫描"),source.root);
      renderSources(app.sources);drawLargeScan();
      notify(resume?tr("已继续扫描。"):tr("已暂停。已发布的批次会保留。"));
    },source.source_id,false,resume ? tr("正在恢复分批扫描 @", source.root) : tr("正在暂停分批扫描 @", source.root));
  }catch(e){notify(String(e),true);}
}
function openCoverage(source,dir="",term=""){
  app.coverage={workspace:app.settings.workspace,source,dir,offset:0};
  $("coverage-term").value=term;
  $("coverage-state").value="";
  $("coverage-message").textContent="";
  if(!$("coverage-dialog").open) $("coverage-dialog").showModal();
  void loadCoverage();
}
async function loadCoverage(){
  const c=app.coverage;
  if (!c || c.workspace!==app.settings.workspace) return;
  const {source,dir,offset}=c;
  const token=c.token=Symbol();
  const panel=$("coverage-rows");
  panel.replaceChildren();
  $("coverage-count").textContent=tr("正在核对文件状态…");
  $("coverage-dir").textContent=visiblePath(source.root)+(dir?"\\"+dir:"");
  $("coverage-up").disabled=!dir;
  $("coverage-prev").disabled=$("coverage-next").disabled=true;
  try{
    const result=await libraryRequest("browse",source,{relative:dir,offset,term:$("coverage-term").value,filter:$("coverage-state").value});
    if(app.coverage!==c || c.token!==token || c.workspace!==app.settings.workspace) return;
    const names={folder:tr("文件夹"),new:tr("未索引"),changed:tr("原件有变化"),indexed:tr("已索引"),unverified:tr("旧索引待核对"),pending:tr("待处理"),other:tr("不在扫描范围")};
    $("coverage-count").textContent=tr("本层 · ")+Object.entries(result.counts).map(([k,n])=>names[k]+" "+n).join(" · ")+
      (result.skipped?tr(" · 跳过 ")+result.skipped:"")+tr(" · 匹配 ")+result.matched+tr(" 项");
    $("coverage-up").onclick=()=>openCoverage(source,result.parent || "");
    $("coverage-prev").disabled=!offset;
    $("coverage-next").disabled=offset+result.rows.length>=result.matched;
    for(const entry of result.rows){
      const row=node("div",undefined,"source-row");
      row.append(entry.state==="folder"?button(entry.name,()=>openCoverage(source,entry.relative)):node("span",entry.name),node("span",names[entry.state],"subtle"));
      if(entry.eligible && entry.state!=="indexed"){
        const control=button(source.sharded?tr("优先处理这批"):tr("优先索引"),async()=>{
          control.disabled=true;
          const out=$("coverage-message");
          out.textContent=tr("正在提交 ")+entry.name;
          try{
            await withBatchYield(async()=>{
              const response=await libraryRequest("priority",source,{relative:entry.relative});
              if(c.workspace!==app.settings.workspace) return;
              activity(tr("优先索引"),entry.name);
              if(response.done){
                await refreshStatus();
                if(app.coverage===c){await loadCoverage();out.textContent=tr("已完成，请重新检索以使用新版本。");}
              }else{
                const status=app.largeSources.get(source.source_id);
                if(!status?.paused) enqueueLargeScan(c.workspace,source.source_id,source.root,false,true);
                const job=app.largeQueue.get(source.source_id);
                if(job) app.largeQueue=new Map([[job.id,job],...app.largeQueue]);
                out.textContent=status?.paused?tr("已排到前面，继续扫描后处理。"):tr("已安排优先批次。盘点后新增的文件将在下次增量扫描时处理。");
              }
            },null,false,tr("正在优先索引 @", entry.name));
          }catch(error){control.disabled=false;out.textContent=String(error);}
        });
        row.append(control);
      }
      panel.append(row);
    }
    if(!result.rows.length) panel.append(node("p",tr("本层没有匹配项，请调整筛选或返回上一级。")));
  }catch(error){$("coverage-count").textContent=String(error);}
}
function showCorrection(){
  $("fix-search").hidden=!app.feedbackTask;
  $("fix-search").textContent=app.correction?tr("取消纠正"):tr("纠正漏召");
  $("fix-note").hidden=!app.correction;
  $("fix-note").textContent=app.correction?tr("原问题「")+app.correction.query+tr("」。换关键词搜索并核对原文，再点「这条被漏掉了」。找不到文件时先查看覆盖范围。"):"";
}
function feedbackButtons(container,item,taskInfo){
  function submit(label,outcome,reason,job){
    const btn=button(label,async()=>{
      if (job.workspace!==app.settings.workspace || $("search-source").value || app.feedbackTask!==taskInfo) return;
      if(outcome==="missed" && job!==app.correction) return notify(tr("这次纠正已结束，请重新检索。"));
      btn.disabled=true;
      try{
        const r=await libraryRequest("feedback",null,{query:job.query,task_id:job.task_id,outcome,reason,
          object_id:item.object_id,file_version:item.source.version});
        activity(tr("检索反馈 · ")+label);
        if(outcome==="missed"){app.correction=null;showCorrection();$("question").value=job.query;}
        notify(!r.changed?tr("这条反馈已记录。"):tr("已记录。相同问题至少两次独立反馈一致时才调整，原件变化后失效。"));
        for(const sibling of container.querySelectorAll("button")) {
          if (sibling.textContent.endsWith(" ✓")) {sibling.disabled=false;sibling.textContent=sibling.textContent.slice(0,-2);}
        }
        btn.textContent=label+" ✓";
      }catch(error){notify(String(error),true);btn.disabled=false;}
    });
    container.append(btn);
  }
  if(app.correction && app.correction.query!==taskInfo.query) submit(tr("这条被漏掉了"),"missed","missing",app.correction);
  else {submit(tr("有用"),"helpful","verified",taskInfo);submit(tr("无关"),"irrelevant","wrong_topic",taskInfo);}
}
function bindLibraryTools(){
  $("coverage-filter").onsubmit=e=>{e.preventDefault();app.coverage.offset=0;void loadCoverage();};
  for (const [id,delta] of [["coverage-prev",-80],["coverage-next",80]])
    $(id).onclick=()=>{app.coverage.offset=Math.max(0,app.coverage.offset+delta);void loadCoverage();};
  $("coverage-jump").onclick=()=>{choosePage("sources");$("source-list").scrollIntoView();};
  $("search-source").addEventListener("change",()=>{updateCoverage();app.feedbackTask=app.correction=null;showCorrection();});
  $("fix-search").onclick=()=>{
    app.correction=app.correction?null:app.feedbackTask;
    showCorrection();$("question").select();
  };
}
async function startLibraryTools(){
  activity();updateCoverage();
  $("idle-boost").checked=app.settings.idleBoost!==false;
  async function activityOptions(){
    const state=await api.invoke("activity_options",{boost:$("idle-boost").checked,quiet:$("manual-quiet").checked});
    $("activity-hint").textContent=state.low?tr("后台索引已减速，为当前操作留出资源。"):state.away && app.settings.resourceMode==="balanced"?tr("已接电且空闲，负载允许时加快索引。"):tr("前台检索优先。电池供电或系统演示时自动降速。");
  }
  $("manual-quiet").onchange=activityOptions;
  $("idle-boost").onchange=()=>{
    app.settings.idleBoost=$("idle-boost").checked;
    localStorage.setItem(storage,JSON.stringify(app.settings));
    void activityOptions();
  };
  await activityOptions();
  setInterval(activityOptions,15000);
  const menu=$("explorer-enable");
  menu.checked=await api.invoke("explorer_menu",{enable:null});
  menu.onchange=async()=>{
    try{menu.checked=await api.invoke("explorer_menu",{enable:menu.checked});}
    catch(error){menu.checked=!menu.checked;notify(String(error),true);}
  };
  const target=await api.invoke("explorer_target");
  if(target){
    const source=app.sources.find(s=>s.enabled && !s.file && !metadataSource(s.root) && pathKey(target).startsWith(pathKey(s.root)+"\\"));
    choosePage("sources");
    if(!source) return notify(tr("此文件不属于当前知识库已启用的目录，未自动添加。"));
    const pieces=visiblePath(target).slice(pathKey(source.root).length+1).split("\\");
    const term=pieces.pop();
    openCoverage(source,pieces.join("\\"),term);
  }
}

function emptySearchHint(){
  const scope=$("search-source").value;
  if(!scope && app.libraryRange) return tr("未检索到可引用的原文，请换个关键词或扩大搜索范围。");
  const sources=app.sources.filter(s=>s.enabled && (!scope || (s.source_id===scope)));
  if(!sources.length) return tr("当前范围没有启用的数据源。请先添加或启用来源。");
  if (sources.every(s=>metadataSource(s.root))) return tr("这里仅有快照。原件正文未必在索引中，请搜索文件名或已提取字段。");
  if(sources.some(s=>{const l=app.largeSources.get(s.source_id);return l && (l.paused||l.remaining || l.phase!=="idle") || s.pending_jobs || s.scan_state==="scanning";}))
    return tr("已发布的索引中没有命中，部分来源仍待处理。可以在文件状态中优先索引目标文件。");
  if(sources.some(s=>s.retryable_failures || s.scan_state==="failed" || s.last_error)) return tr("没有命中，部分资料未能处理。请先检查数据源的扫描报告。");
  return tr("没有找到证据。可在「查看覆盖范围」核对文件状态，或用「纠正漏召」换关键词找到正确的原文。");
}

function gitSource(root) {
  return app.sources.find(s => {
    const meta = metadataSource(s.root);
    return meta?.git && pathKey(meta.root) === pathKey(root);
  });
}
function loadGitOptions() {
  const source = gitSource($("git-root").value.trim());
  const meta = source && metadataSource(source.root);
  $("git-limit").value = String(meta?.limit ?? 50);
  $("git-titles").checked = meta?.titles !== false;
  $("git-exclude").value = meta?.exclude || "";
  $("git-status").textContent = meta?.summary || "";
  $("git-add").textContent = source ? tr("更新 Git 索引") : tr("建立 Git 索引");
}
function bindSourcePolicies() {
  bindFileTypes();
  $("source-field").addEventListener("input", () => {
    const root = $("source-field").value.trim();
    $("exclude-field").value = sourceRules(root);
    $("ext-field").value = app.settings.sourceProfiles?.[sourceKey(app.settings.workspace,root)] || "";
    app.syncTypes();
  });
  $("git-root").addEventListener("input", loadGitOptions);
  $("git-add").onclick = () => scanTask(tr("正在读取本地提交记录…"), async () => {
    const root = $("git-root").value.trim();
    if (!root) throw new Error(tr("请先选择本地仓库。"));
    const workspace = app.settings.workspace;
    const prior = gitSource(root);
    if (prior && !prior.enabled) throw new Error(tr("请先启用 Git 来源。"));
    const meta = {git:true, root, scope:prior ? metadataSource(prior.root).scope : pathKey(workspace),
      limit:Number($("git-limit").value), titles:$("git-titles").checked, exclude:$("git-exclude").value.trim()};
    const data = await prepareCatalog(meta);
    const source = app.sources.find(s => pathKey(s.root) === pathKey(data.directory));
    if (source && !source.enabled) throw new Error(tr("请先启用 Git 来源。"));
    app.settings.metadataSources ||= {};
    app.settings.metadataSources[sourceKey(workspace,data.directory)] = meta;
    await indexSource(data.directory, "txt", null, source, false, data);
    loadGitOptions();
    notify(tr("Git 历史已索引，可按提交号和变更路径检索。"));
    applyMonitoringSettings();
  });
}

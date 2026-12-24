import { tr } from "./language.js";

export function bindModelProviders({api, $, app, showLlmConfig, pathKey, registry}) {
  const el = name => $("provider-" + name);
  const mode = el("mode");
  const send = (binding, request) => api.invoke("model_provider", {binding, request});
  const tell = message => {
    el("feedback").textContent = message || "";
    el("feedback").hidden = !message;
  };
  let binding, original, busy = false, providers = new Map(), state = {};
  function clear() {
    el("fields").replaceChildren();
    el("list").replaceChildren();
    for (const key of ["output","description","hint","profile","info"]) el(key).textContent = "";
    el("model").value = el("prompt").value = el("effort").value = "";
    el("confirm").checked = false;
    el("panel").hidden = true;
    $("llm-form").hidden = false;
    if (original && app.llm?.key_source === "provider") showLlmConfig(original);
    original = binding = null;
    mode.value = "";
    state = {};
    tell("");
  }
  async function reset(op) {
    if (!binding || (op && (op.kind === "authorize" || (op.id && op.id !== binding.id)))) return;
    clear();
    await send(null,{op:"disconnect"});
  }
  async function refresh() {
    const workspace = app.settings.workspace;
    try {
      const list = await registry();
      if (workspace !== app.settings.workspace) return;
      providers = new Map();
      for (const [id,entry] of Object.entries(list)) {
        const pkg = entry.versions[entry.active];
        if (pkg?.model_auth_protocol !== 1) continue;
        const digest = pkg.source.sha256;
        if (Object.entries(entry.grants).some(([dir,hashes]) =>
          pathKey(dir) === pathKey(workspace) && hashes.includes(digest))) {
          providers.set(id,{name:pkg.source.name, binding:{id,digest,workspace}});
        }
      }
      if (binding && (binding.workspace !== workspace || providers.get(binding.id)?.binding.digest !== binding.digest)) await reset();
      mode.replaceChildren(new Option(tr("API Key / 原有连接"),""),
        ...Array.from(providers, ([id,p]) => new Option(p.name+" · "+id,id)));
      mode.value = binding?.id || "";
      el("settings").hidden = !providers.size;
    } catch (error) {
      el("settings").hidden = false;
      tell(String(error));
    }
  }

  function fields(schema) {
    const parent = el("fields");
    parent.replaceChildren();
    for (const field of schema || []) {
      if (!["text","password","checkbox","select"].includes(field.type) ||
          !/^[a-z][a-z0-9_]{0,39}$/.test(field.key)) throw Error(tr("无效的插件登录字段"));
      const control = document.createElement(field.type==="select" ? "select" : "input");
      const label = document.createElement("label");
      control.id = "provider-field-"+field.key;
      control.dataset.key = field.key;
      label.htmlFor = control.id;
      label.textContent = field.label;
      if (field.type==="select") {
        for (const [value,name] of field.options) control.add(new Option(name,value));
      } else {
        control.type = field.type;
        control.autocomplete = "off";
        control.spellcheck = false;
        control.maxLength = 1024;
      }
      if (field.type==="checkbox") {
        control.checked = field.value === true;
        label.className = "check";
        label.prepend(control);
        parent.append(label);
      } else {
        control.required = field.required !== false;
        if (field.type !== "password") control.value = field.value || "";
        parent.append(label,control);
      }
    }
  }
  function selection() {
    const id = el("model").value.trim();
    const m = state.models.find(item => item.id === id);
    el("description").textContent = m ? [m.description,m.maxTokens && tr("最大输出 @",m.maxTokens),
      m.images ? tr("支持图片") : tr("纯文本")].filter(Boolean).join(" · ") : tr("可手填有权使用的模型 ID");
    el("warning").hidden = !id || Boolean(m && !m.external);
    el("confirm").checked = false;
    el("list").value = m?.id || "";
  }
  function render(s,op) {
    state = s;
    el("login").hidden = !!s.account;
    el("signed").hidden = !s.account;
    el("restore").hidden = !s.saved;
    el("restore").textContent = tr("使用已保存账号 @",s.saved || "");
    el("logout").hidden = !s.account && !s.saved;
    if (!s.account) {
      fields(s.fields);
      el("hint").textContent = s.hint || "";
    } else {
      el("fields").replaceChildren();
      el("profile").textContent = [s.account,s.summary,
        s.remaining != null && tr("令牌剩余 @ 分钟",Math.floor(s.remaining/60))].filter(Boolean).join(" · ");
      el("info").textContent = tr("可选 @ 个，探测未通过 @ 个。",s.models.length,s.denied || 0);
      if (["login","restore","refresh"].includes(op) || !el("list").options.length) {
        const options = s.models.map(m => new Option([m.name || m.id,m.contextWindow && tr("上下文 @",m.contextWindow),
          m.images && tr("图文"),m.external && tr("外部"),!m.verified && tr("未验证")].filter(Boolean).join(" · "),m.id));
        el("list").replaceChildren(...options,new Option(tr("手动输入模型 ID"),""));
        el("model").value = s.active || s.models.find(m=>!m.external)?.id || s.models[0]?.id || "";
        selection();
      }
    }
    const last = s.last || {};
    tell([s.notice, s.errorHint, s.account && (s.active ? tr("当前使用 @",s.active) : tr("测试并启用前仍使用原有连接。")),
      last.model && [last.model,last.status,last.elapsed_ms+" ms",tr("净输入 @，输出 @",last.input,last.output)].join(" · ")].filter(Boolean).join("　"));
    if (s.active && op==="activate") {
      original ||= app.llm;
      showLlmConfig({protocol:"chat_completions",api_url:"",model:s.active,endpoint:binding.id,
        has_key:true,key_source:"provider",signed_in:true});
      $("llm-state").textContent = tr("已登录 @ · @",s.account,s.active);
    }
    el("panel").hidden = false;
  }
  async function run(op) {
    if (busy || !binding) return;
    const target = binding;
    const request = {op};
    if (op==="login") {
      request.values = Object.create(null);
      for (const field of el("fields").querySelectorAll("[data-key]")) {
        request.values[field.dataset.key] = field.type==="checkbox" ? field.checked : field.value;
        if (field.type==="password") field.value = "";
      }
    }
    if (op==="preview" || op==="activate") {
      if (!el("warning").hidden && !el("confirm").checked) return tell(tr("请先确认模型的数据使用权限。"));
      Object.assign(request,{model:el("model").value,effort:el("effort").value,confirm:el("confirm").checked});
      if (op==="preview") { request.prompt=el("prompt").value; el("output").textContent=""; }
    }
    busy = true;
    const controls = el("settings").querySelectorAll("button,input,select,textarea");
    controls.forEach(c=>c.disabled=true);
    tell(tr("正在连接模型插件…"));
    try {
      const result = await send(target,request);
      if (target !== binding) return;
      if (result.error) return tell(result.error);
      if (op==="logout") {
        await reset();
        tell(result.notice || tr("已退出，原有连接已恢复。"));
      } else render(result,op);
    } catch (error) {
      if (target===binding) {
        await reset().catch(()=>{});
        tell(String(error));
      }
    } finally {
      delete request.values;
      busy = false;
      controls.forEach(c=>c.disabled=false);
    }
  }
  window.__TAURI__.event.listen("provider-delta",e=>{
    if (binding) el("output").append(document.createTextNode(e.payload));
  });
  mode.onchange = async () => {
    const next = mode.value;
    mode.disabled = true;
    try { await reset(); } finally { mode.disabled = false; }
    if (!next || !providers.has(next)) return;
    mode.value = next;
    binding = providers.get(next).binding;
    $("llm-form").hidden = true;
    $("llm-key").value = "";
    app.llmKeyFile = null;
    await run("status");
  };
  el("login").onsubmit=e=>{e.preventDefault();void run("login");};
  el("list").onchange=()=>{el("model").value=el("list").value;selection();};
  el("model").oninput=selection;
  for (const op of ["restore","logout","refresh","activate","preview","status"]) el(op).onclick=()=>run(op);
  return {refresh,reset};
}

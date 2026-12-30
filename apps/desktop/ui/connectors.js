const samples = {
  web:{url:"https://docs.example.org/guide/",selector:"main",page_limit:20,every_minutes:30},
  http_json:{url:"https://docs.example.org/api/pages",items:"items",id:"id",text:"text",next:"next",authoritative:false,every_minutes:30},
  plugin:{plugin:"demo.handbook",source:"handbook",every_minutes:30},
  "im.push":{port:8181,senders:[{id:"bot",token_env:"HKB_IM_TOKEN",source:{platform:"qq",tenant_id:"personal",account_id:"bot"},conversations:[{kind:"group",id:"release-room"}]}]},
  "wiki.rest":{endpoint:"https://wiki.example.org/api",token_env:"HKB_WIKI_TOKEN"},
  "wiki.mediawiki":{endpoint:"https://wiki.example.org/w/api.php"},
  "wiki.mcp":{endpoint:"https://wiki.example.org/mcp",search_tool:"search",read_tool:"read"},
};
function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
function button(text, fn) {
  const b = el("button",text,"secondary");
  b.type = "button";
  b.onclick = fn;
  return b;
}

export function bindConnectors({ api, $, app, refreshStatus }) {
  const config = $("connector-config"), report = $("connector-report"), wiki = $("wiki-results");
  const select = $("connector-template"), add = $("connector-add"), develop = $("connector-develop");
  const description = $("connector-description");
  let epoch=0, task=null, working=false, published="", signature="", online="";
  async function call(op, fields={}) {
    const token=epoch;
    const {workspace,model,testModel} = app.settings;
    const value = await api.invoke("connector", {workspace,model:model||null,testModel:!!testModel,request:{op,...fields}});
    if (token !== epoch) throw Error("工作区已切换");
    return value;
  }
  function action(fn, target=report) {
    return async () => {
      if (working) return;
      const token=epoch;
      working=true;
      target.textContent="处理中…";
      try {
        const value = await fn();
        if (epoch===token && value !== undefined) target.textContent=typeof value === "string" ? value : JSON.stringify(value,null,2);
      } catch (error) {
        if (epoch===token) target.textContent=String(error);
      } finally { working=false; }
    };
  }
  function load(cfg) {
    select.value=cfg.template;
    config.value=JSON.stringify(cfg,null,2);
    add.disabled=true;
    $("connector-hint").textContent=cfg.template==="plugin" ? "在插件市场安装并启用来源插件。预览将以当前用户权限运行它。" :
      cfg.adapter ? "填写机器人账号和会话白名单。token_env 只填专用环境变量名。QQ 需配置 HTTPS 回调转发，微信使用 iLink 长轮询。" :
      cfg.template==="im.push" ? "仅监听本机。填入发送端令牌的环境变量名和会话白名单。" :
      cfg.template.startsWith("wiki.") ? "仅在线查询。token_env 可选，只填专用环境变量名。启用后在「知识检索」选择站点。" :
      "预览将访问配置中的地址。启用后会保存正文并加入当前知识库，适用该库的共享和备份设置。";
  }
  function change(name, op) {
    return action(async () => {
      if (op==="remove" && !window.confirm("移除 " + name + " 的本地索引、待处理事件与同步状态？上游不受影响。")) return "已取消";
      if (op==="rebuild" && !window.confirm("重新抓取并替换 " + name + " 已发布的内容？本轮未发现的旧文档将从索引移除。")) return "已取消";
      const result=await call(op,{name});
      await refresh();
      if (op==="remove" && !app.busy) await refreshStatus().catch(()=>{});
      return result.generation ? "已发布到索引代际 " + result.generation : "已完成";
    });
  }
  async function refresh() {
    const {instances}=await call("list");
    const newSignature=JSON.stringify(instances);
    if (signature===newSignature) return;
    signature=newSignature;
    const items=instances.map(row=>{
      const kind=row.config.template, name=row.name, remote=kind.startsWith("wiki.");
      const card=el("article"), buttons=el("div",null,"actions");
      card.append(el("strong",name),el("small",kind+" · "+(!row.enabled?"已暂停":remote?"按需查询":row.url?"监听中":row.last_success?"定时同步":"待同步")));
      const info=[row.config.endpoint||row.config.url||row.url, row.config.every_minutes && "每 "+row.config.every_minutes+" 分钟",
        row.generation && "代际 "+row.generation, row.objects && row.objects+" 个文档",
        row.pending!=null && "已收 "+row.received+" · 已发布 "+row.published+" · 积压 "+row.pending,
        row.last_success && new Date(row.last_success*1000).toLocaleString(),row.error,row.listen_error];
      card.append(el("p",info.filter(Boolean).join(" · "),"subtle"));
      if (!remote && row.enabled) buttons.append(button("立即同步",change(name,"run")),button("重建",change(name,"rebuild")));
      buttons.append(button(row.enabled?"暂停":"恢复",change(name,row.enabled?"pause":"resume")),
        button("查看配置",()=>{load(row.config); $("connector-name").value=name;}),
        button("移除",change(name,"remove")));
      card.append(buttons);
      return card;
    });
    $("connector-list").replaceChildren(...items);
    const sources=instances.filter(i=>i.enabled && i.config.template.startsWith("wiki."));
    const ids=JSON.stringify(sources.map(i=>[i.name,i.config]));
    if (ids!==online) {
      online=ids;
      wiki.replaceChildren();
      $("wiki-search").hidden=!sources.length;
      $("wiki-choices").replaceChildren(...sources.map(i=>{
        const label=el("label",null,"check"), box=el("input");
        box.type="checkbox"; box.value=i.name;
        label.append(box,i.name+" · "+new URL(i.config.endpoint).host);
        return label;
      }));
    }
    const generation=JSON.stringify(instances.map(i=>i.generation));
    if (generation!==published && !app.busy && instances.some(i=>i.generation)) {
      published=generation;
      await refreshStatus().catch(()=>{});
    }
  }
  select.onchange=()=>load({template:select.value,...samples[select.value]});
  select.onchange();
  config.oninput=()=>{add.disabled=true;};
  description.oninput=()=>{task=null; develop.disabled=true; add.disabled=true;};
  $("connector-plan").onclick=action(async()=>{
    const plan=await call("plan",{description:description.value,local:$("connector-local").checked});
    if (plan.config.template==="custom") {
      $("connector-handoff").open=true;
      $("connector-capability").value=plan.config.capability || "pull";
      add.disabled=true;
      if(plan.config.provider) return "已选择 "+plan.config.provider+" 消息接入。可安装 IM 适配包，或导出任务交给外部 Agent 开发。";
      return "请选用模板或导出开发任务。";
    }
    load(plan.config);
    return (plan.planner==="llm"?"模型已生成配置。":"使用本地规则生成配置。")+"请核对范围后验证。";
  });
  $("connector-install-im").onclick=action(async()=>{
    const file=await api.invoke("choose_file");
    if (!file) return "已取消";
    const installed=await call("install-im",{package:file});
    load(installed.config);
    return installed.provider+" 已安装，请替换 CHANGE_ME 并验证。\nSHA-256 "+installed.sha256;
  });
  $("connector-preview").onclick=action(async()=>{
    add.disabled=true;
    const raw=config.value;
    const result=await call("preview",{config:JSON.parse(raw)});
    if(config.value!==raw) return "配置已变化，请再次验证。";
    load(result.config);
    add.disabled=false;
    return result.sample || "配置有效，启用后可使用。";
  });
  add.onclick=action(async()=>{
    const name=$("connector-name").value.trim();
    await call("add",{name,config:JSON.parse(config.value)});
    add.disabled=true;
    await refresh();
    return name+" 已启用";
  });
  $("connector-refresh").onclick=action(async()=>{await refresh(); return "状态已刷新";});
  $("connector-export").onclick=action(async()=>{
    task=await call("export",{description:description.value,capability:$("connector-capability").value});
    develop.disabled=false;
    return task;
  });
  develop.onclick=action(async()=>{
    if (!task || !window.confirm("由外部 Agent 读取并执行此任务？\n"+task.task)) return "已取消";
    develop.disabled=true;
    const result=await call("develop",{agent:$("connector-agent").value,destination:task.directory});
    if(result.provider && result.packages?.length===1) {
      const pkg=result.packages[0];
      if(window.confirm("安装 "+result.provider+" 消息映射？仅安装字段映射，不执行包内代码。\nSHA-256 "+pkg.sha256)) {
        const installed=await call("install-im",{package:result.directory+"/"+pkg.name,sha256:pkg.sha256});
        load(installed.config);
        return installed.provider+" 已安装。请替换 CHANGE_ME 后验证并启用。\nSHA-256 "+installed.sha256;
      }
    }
    return result;
  });
  $("wiki-run").onclick=action(async()=>{
    const sources=[...$("wiki-choices").querySelectorAll("input:checked")].map(e=>e.value);
    if (!sources.length) return "请先勾选站点。";
    const query=$("question").value.trim();
    if (!query) return "请先在上方输入问题。";
    const result=await call("search",{sources,query});
    wiki.replaceChildren(el("p",result.sources.map(s=>s.id+" · "+(s.status==="ok"?s.count+" 条":s.status)).join("　"),"subtle"));
    for (const hit of result.evidence) {
      const row=el("article");
      row.append(el("strong",hit.title||hit.source?.path||hit.object_id),el("p",hit.excerpt),
                 el("p",hit.locator||hit.source?.path,"subtle"));
      if (hit.kind==="online") {
        const proof=el("pre");
        row.append(button("核对在线原文",action(async()=>{
          const current=await call("read",{citation:hit.citation});
          return [current.status,current.text].filter(Boolean).join("\n");
        },proof)),proof);
      }
      wiki.append(row);
    }
  },wiki);
  async function reset() {
    epoch++;
    signature=online=published="";
    task=null; develop.disabled=true; add.disabled=true;
    $("wiki-search").hidden=true;
    for(const id of ["wiki-results","wiki-choices","connector-list","connector-report"]) $(id).replaceChildren();
    description.value=$("connector-name").value="";
    load({template:"web",...samples.web});
    try {await refresh();} catch(error){report.textContent=String(error);}
  }
  void reset();
  setInterval(()=>{
    if(!working && !app.busy && (app.page==="sources" || app.page==="search") && (signature!=="[]" || $("connectors").open))
      void refresh().catch(error=>{report.textContent=String(error);});
  },5000);
  return {reset};
}

import { tr } from "./language.js";

const element = (tag, text, style = "") => {
  const e = document.createElement(tag);
  e.textContent = text;
  e.className = style;
  return e;
};
const button = (text, action) => {
  const b = element("button", text, "secondary");
  b.type = "button";
  b.onclick = action;
  return b;
};

// Only route an unambiguous, ranking for one period or its increase over the previous period to a live database.
// No question text is interpolated into SQL.
export function routeMetric(query, views) {
  const increase = /环比增长额|环比增加额|increase over (?:the )?previous period/i;
  const growth = increase.test(query);
  if (growth) query=query.replace(increase," ");
  const period = query.match(/(?:第\s*(\d+)\s*期|(\d+)\s*月|(?:month|period)\s*(\d+))/i);
  const highest = /最高|最大|最多|highest|largest|most/i.test(query);
  const lowest = /最低|最小|最少|lowest|smallest|least/i.test(query);
  if (!period || highest === lowest || query.match(/\d+/g)?.length !== 1 ||
      /原因|解释|文档|记录|为什么|平均|增长|变化|去年|今年|同比|环比|占比|排除|除了|为什么|why|average|change|growth|excluding|except|document|only/i.test(query)) return;
  const value = Number(period[1] || period[2] || period[3]);
  // Unknown filters or groupings must fall back to evidence retrieval.
  const labels = v => {
    const stem = v.label.split(/[（(]/)[0].trim();
    return [v.label, stem, v.metric, stem.endsWith("额") && !stem.endsWith("总额") ? stem.slice(0,-1)+"总额" : ""];
  };
  const matches = views.filter(v => labels(v).some(name => {
    if (!name) return false;
    const text=query.toLowerCase().replace(period[0].toLowerCase()," ").replace(name.toLowerCase()," @ ")
      .replace(/哪一个|哪个|哪一|分组|最高|最大|最多|最低|最小|最少|是多少|谁|的|是|请问|多少|排名/g," ")
      .replace(/\b(which|what|group|in|for|the|has|is|highest|largest|most|lowest|smallest|least|was|of)\b/g," ");
    const rest=/region/i.test(v.dimension)?text.replace(/地区|区域|\bregion\b/g," "):text;
    return rest.replace(/[\s?？,，。！!]/g,"")==="@";
  }));
  if (matches.length !== 1 || !Number.isSafeInteger(value)) return;
  const view = matches[0];
  const { table, dimension, metric, period: col } = view;
  if ((period[2] || /month/i.test(period[0])) && !/month/i.test(col)) return;
  if (growth && (!highest || value<1)) return;
  const parts = table.split(".");
  if (parts.length !== 2 || ![...parts, dimension, metric, col].every(s=>/^[a-z_][a-z_0-9]*$/i.test(s))) return;
  if (growth) {
    const sql = `WITH totals AS (
      SELECT "${dimension}" AS bucket,
        SUM(CASE WHEN "${col}"=$1 THEN "${metric}" END) AS total,
        SUM(CASE WHEN "${col}"=$2 THEN "${metric}" END) AS prior_total
      FROM "${parts[0]}"."${parts[1]}"
      WHERE "${col}" IN ($1,$2) AND "${dimension}" IS NOT NULL
      GROUP BY "${dimension}"
    ) SELECT bucket,total,prior_total,total-prior_total AS gain
      FROM totals WHERE total>prior_total ORDER BY gain DESC,bucket ASC LIMIT 1`;
    return {view,sql,value,params:[value,value-1]};
  }
  const sql = 'SELECT "' + dimension + '" AS bucket, SUM("' + metric + '") AS total FROM "' +
    parts.join('"."') + '" WHERE "' + col + '"=$1 AND "' + dimension + '" IS NOT NULL AND "' +
    metric + '" IS NOT NULL GROUP BY "' + dimension + '" ORDER BY total ' +
    (highest ? "DESC" : "ASC") + ', bucket ASC LIMIT 1';
  return { view, sql, value,params:[value] };
}

export function bindInsights({ $, app, perform, pathKey, databaseSources, storage, scanTask, readTask, indexSource, previewEvidence, notify, refreshStatus }) {
  let tables = [], loaded = "", active = false;
  const field = name => $("insight-" + name);
  const save = () => localStorage.setItem(storage, JSON.stringify(app.settings));
  const all = () => app.settings.insights ||= [];
  const views = () => all().filter(v=>v.workspace === app.settings.workspace);
  const enabled = v => databaseSources().some(e=>e.enabled && e.path === v.manifest);
  const source = v => app.sources.find(s=>pathKey(s.root) === pathKey(v.directory));
  const message = text => { field("status").textContent = text; };
  const catalogKey = () => JSON.stringify([app.settings.workspace,databaseSources()]);
  async function refresh(v, create = false) {
    if (!enabled(v) || app.settings.workspace !== v.workspace || active) return;
    active = true;
    const {workspace, table, dimension, period, metric, label} = v;
    try {
      if (v.directory && !source(v)?.enabled) throw new Error(tr("请先启用该摘要的数据源。"));
      message(tr("正在数据库中汇总…"));
      const result = await perform({action:"insights", workspace,table,dimension,period,metric,label}, {manifests:[v.manifest]});
      if (workspace !== app.settings.workspace) return;
      v.directory = result.directory;
      const registered = source(v);
      if (registered && !registered.enabled) throw new Error(tr("请先启用该摘要的数据源。"));
      if (!registered || v.digest !== result.snapshot_sha256 || result.changed) {
        await indexSource(v.directory, "md", null, registered);
      }
      if (workspace !== app.settings.workspace) return;
      Object.assign(v,{checked:Date.now(),digest:result.snapshot_sha256,docs:result.documents,flags:result.anomaly_candidates,error:""});
      if (create) all().push(v);
      save();
      message(result.changed ? tr("已更新摘要和索引。") : tr("数据无变化，已复用索引。"));
      notify("");
    } catch (error) {
      v.error=String(error);
      message(v.error);
      throw error;
    } finally { active=false;render(); }
  }
  function render() {
    if (loaded!==catalogKey()) {
      field("form").hidden=true;
      tables=[];
      message("");
    }
    if (!$("analytic-result").classList.contains("table-report") && !views().some(v=>enabled(v)&&source(v)?.enabled)) $("analytic-result").hidden=true;
    const list=field("list");
    list.replaceChildren();
    for (const v of views()) {
      const row=element("div","","source-row");
      const info=element("div","");
      info.append(element("strong",v.label+" · "+v.table),element("p",
        [v.dimension,v.period,v.metric,tr("@ 份摘要 · @ 个异常候选",v.docs,v.flags),new Date(v.checked).toLocaleString()].join(" · "),"subtle"));
      const ok=enabled(v)&&source(v)?.enabled;
      info.append(element("small",v.error || (!ok?tr("已暂停，请检查来源。"):tr("试问：第 2 期@最高的是哪个分组？",v.label))));
      const actions=element("div","","actions");
      const b=button(tr("立即刷新"),()=>scanTask(tr("正在数据库中汇总…"),()=>refresh(v)));
      b.disabled=!ok || active;
      actions.append(b,button(v.paused?tr("恢复自动维护"):tr("暂停自动维护"),()=>{v.paused=!v.paused;save();render();}));
      row.append(info,actions);
      list.append(row);
    }
  }
  const columns=["dimension","period","metric"];
  field("table").onchange=()=>{
    const t=tables[Number(field("table").value)];
    const names=t.columns.map(c=>c.name);
    columns.forEach((k,i)=>{
      field(k).disabled=!!t.insight_rollup;
      field(k).replaceChildren(...names.map(c=>new Option(c,c)));
      if(t.insight_rollup){field(k).value=names[i];return;}
      field(k).value=names.find(n=>[/region|category|channel|group/i,/month|period|time|year/i,/amount|revenue|value|cost/i][i].test(n))||names[i];
    });
  };
  field("load").onclick=()=>readTask(tr("正在读取可用表…"), async()=>{
    const key=catalogKey();
    const found=[];
    for(const e of databaseSources().filter(x=>x.enabled)){
      const catalog=await perform({action:"catalog",workspace:app.settings.workspace,fraud:null},{manifests:[e.path]});
      for(const t of catalog.tables) if(t.columns?.length>=3 && ["checked_integer_sum","integer_extrema","integer_group_by","integer_filter","count","projection"].every(c=>t.pushdown?.includes(c)))
        found.push({...t,manifest:e.path});
    }
    if(key!==catalogKey())return;
    tables=found;
    loaded=key;
    field("table").replaceChildren(...tables.map((t,i)=>new Option(t.name,String(i))));
    field("form").hidden=!found.length;
    if(found.length) field("table").onchange();
    message(found.length?"":tr("请先添加支持分组、求和和极值的数据库。"));
    notify("");
  });
  field("form").onsubmit=e=>{
    e.preventDefault();
    const t=tables[Number(field("table").value)];
    if(!t || loaded!==catalogKey())return;
    const spec={workspace:app.settings.workspace,manifest:t.manifest,table:t.name,label:field("label").value.trim()};
    for(const k of columns)spec[k]=field(k).value;
    if (!spec.label || new Set(columns.map(k=>spec[k])).size!==3) return message(tr("请填写名称，并选择三个不同的列。"));
    if(views().some(v=>v.table===spec.table && columns.every(k=>v[k]===spec[k])))return message(tr("已添加此汇总。"));
    scanTask(tr("正在数据库中汇总…"),()=>refresh(spec,true));
  };
  let retryAt=0;
  const tick=()=>{
    if (active || app.busy || !app.settings.agentMaintain || Date.now()<retryAt) return;
    const due=views().filter(v=>enabled(v)&&!v.paused&&source(v)?.enabled&&Date.now()-v.checked>86400000).sort((a,b)=>(a.lastAttempt||0)-(b.lastAttempt||0))[0];
    if(due){
      due.lastAttempt=Date.now();
      retryAt=Date.now()+300000;
      scanTask(tr("正在数据库中汇总…"),()=>refresh(due));
    }
  };
  setInterval(tick,60000);
  for (const id of ["search-source","retrieval-mode"]) {
    $(id)?.addEventListener("change",()=>{$("analytic-result").hidden=true;});
  }
  function tryRoute(query) {
    if (app.libraryRange && !$("search-source").value) return false;
    const route=routeMetric(query,views().filter(v=>enabled(v)&&source(v)?.enabled));
    if(!route || active)return false;
    app.synthesis?.reset();
    app.searchContext=null;
    app.evidence=[];
    app.checked?.clear();
    $("answer-go").disabled=true;
    $("search-repair").hidden=true;
    const {view:v,value,sql,params}=route;
    const workspace=v.workspace;
    const panel=$("analytic-result");
    panel.classList.remove("table-report");
    const scope=source(v).source_id;
    const valid=()=>workspace===app.settings.workspace && !panel.hidden && enabled(v) && source(v)?.enabled && source(v).source_id===scope;

    const execute=(sql,params)=>perform({action:"sql",workspace,sql,params,timeout:30000,fraud:null,plan:false},{manifests:[v.manifest]});
    readTask(tr("正在数据库中汇总…"),async()=>{
      panel.hidden=false;
      panel.replaceChildren(element("strong",tr("原表排名 · @",v.label)));
      const result=await execute(sql,params).catch(error=>{panel.hidden=true;throw error;});
      if(!valid())return;
      const top=result.rows[0];
      if(top){
        if (!Object.values(top).every(Number.isSafeInteger)) throw new Error(tr("数值超出安全显示范围，请用 SQL 查询并转为文本。"));
        panel.append(element("p",v.dimension+" = "+top.bucket+" · "+v.label+" = "+top.total));
        if(params.length===2)panel.append(element("p",tr("上期合计 @ · 增加 @",top.prior_total,top.gain)));
        const file=v.dimension+"-"+top.bucket+".md";
        const docs=await execute("SELECT object_id,file_version,path FROM knowledge.current_objects WHERE source_id=$1 AND filename=$2 ORDER BY start_line LIMIT 64",[scope,file]);
        if(!valid())return;
        const path=pathKey(v.directory+"/"+file);
        const required=new Map([[value,top.total]]);
        if(params.length===2)required.set(value-1,top.prior_total);
        const proofs=[];
        for (const d of docs.rows.filter(d=>pathKey(d.path)===path)){
          const proof=await perform({action:"evidence",workspace,object_id:d.object_id,file_version:d.file_version});
          if(!valid())return;
          if(proof.status!=="current")continue;
          const before=required.size;
          for(const line of proof.text.split("\n")){
            const cells=line.split("|").map(c=>c.trim());
            for (const [period,total] of required)
              if(cells[1]===String(period)&&cells[6]===String(total))required.delete(period);
          }
          if(required.size<before)proofs.push(d);
          if(!required.size)break;
        }
        if(!required.size && proofs.every(d=>d.file_version===proofs[0].file_version)){
          for(const d of proofs)panel.append(button(tr("核对摘要原文"),()=>previewEvidence(workspace,d.object_id,d.file_version)));
        }else panel.append(element("p",tr("摘要与原表未核对，请刷新数据洞察。"),"subtle"));
      }else panel.append(element("p",tr("该期间没有有效数据。")));
      const details=element("details","");
      details.append(element("summary",tr("查看计算依据")),element("pre",sql+"\n"+params.map((n,i)=>"$"+(i+1)+" = "+n).join(", ")));
      panel.append(details);
      notify("");
    });
    return true;
  }
  function showTable(report) {
    const panel=$("analytic-result");
    const workspace=app.settings.workspace;
    panel.classList.add("table-report");
    panel.replaceChildren();
    panel.hidden=false;
    const header=element("div","","section-head");
    header.append(element("h2",tr("原表统计")));
    header.append(button(tr("查看检索结果"),()=>{panel.hidden=true;}));
    panel.append(header);
    if (report.notice) {
      panel.append(element("p",report.notice,"subtle"));
      return;
    }
    const info=element("div","","actions");
    info.append(element("strong",report.file),element("span",tr("版本 @",report.version),"subtle"));
    panel.append(info,element("p",tr("基于已核验的原表计算。首行为列名，只应用各组标题中列出的条件。"),"subtle"));
    for(const view of report.views){
      const block=element("section","","table-analysis");
      const heading=element("div","","section-head");
      heading.append(element("h3",view.name));
      if(view.proof) heading.append(button(tr("核对索引内容"),()=>previewEvidence(workspace,view.proof,report.version)));
      block.append(heading);
      const groups=[];
      const overview=[];
      for(const line of view.lines){
        if(/^(.+) · ([0-9]+) 行$/.test(line)){
          groups.push({label:line,lines:[]});
        } else {
          (groups.at(-1)?.lines ?? overview).push(line);
        }
      }
      if(!groups.length) groups.push({label:"",lines:[]});
      groups[0].lines.push(...overview);
      // Show the requested subset before the unfiltered comparison.
      for(const group of groups.reverse()){
        const list=element("div","","table-metrics");
        if(group.label) list.append(element("strong",group.label));
        for(const line of group.lines){
          const [name,...parts]=line.split(" · ");
          const row=element("div","","table-stat");
          row.append(element("b",name));
          const values=element("div","","table-values");
          for(const part of parts.flatMap(v=>v.split(" / "))) values.append(element("span",part));
          row.append(values);
          list.append(row);
        }
        block.append(list);
      }
      const details=element("details","");
      details.append(element("summary",tr("查看计算依据")),
        element("pre",JSON.stringify({columns:view.columns,decimalPlaces:view.scales,filters:view.params},null,2)+"\n"+view.sql.join("\n")));
      block.append(details);
      panel.append(block);
    }
    panel.append(button(tr("复制统计结果"),async()=>{
      try {await navigator.clipboard.writeText([report.file,...report.views.flatMap(v=>[v.name,...v.lines])].join("\n"));notify(tr("已复制统计结果。"));}
      catch {notify(tr("复制失败，请手动选择统计结果。"),true);}
    }));
  }
  return {render,tryRoute,tick,showTable,
    forget(root){app.settings.insights=all().filter(v=>v.workspace!==app.settings.workspace||pathKey(v.directory)!==pathKey(root));},
    async disconnect(manifest){
      for(const v of views().filter(v=>v.manifest===manifest)){
        const s=source(v);
        if(s?.enabled)await perform({action:"source_set",workspace:v.workspace,source_id:s.source_id,enabled:false});
      }
      await refreshStatus();
    }
  };
}

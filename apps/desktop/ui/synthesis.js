import { tr } from "./language.js";
const previewKey = storage => storage+".auto-answer.preview";
// Repaint the previous checkbox before native initialization. It stays
// disabled until the configured model and the real scope agree.
export function previewAnswerSetting($, storage, settings) {
  const automatic = $("answer-auto");
  automatic.disabled = true;
  automatic.checked = settings.agentQuery!==false && localStorage.getItem(previewKey(storage))!=="false";
}
// Desktop text searches only. MCP, maintenance and plugins never call this controller.
export function bindSynthesis({ $, app, storage, pathKey, node, button, choosePage,
  notify, perform, readTask, searchEvidence, previewEvidence, verifyEvidence, citation, clipboard, api }) {
  const card = $("synthesis"), output = $("answer-output"), quotes = $("answer-quotes");
  const scope = $("search-source"), automatic = $("answer-auto"), method = $("answer-method");
  let revision = 0, lastSearch, lastScope, generating=false;
  const question = () => $("question").value.trim();
  const mode = () => $("retrieval-mode").value;
  const linked = () => !scope.value && app.libraryRange;
  const members = () => {
    return app.sources.filter(s => s.enabled && (!scope.value || s.source_id === scope.value));
  };
  function scopeKey() {
    return JSON.stringify([app.settings.workspace,scope.value,linked() || "",members().map(s=>[s.source_id,s.last_success_generation])]);
  }
  function showCitations(visible) {
    quotes.hidden = !visible;
    $("all-hits").hidden = visible;
    $("show-citations").setAttribute("aria-pressed",String(visible));
    $("show-hits").setAttribute("aria-pressed",String(!visible));
  }
  function reset() {
    if (generating) {
      generating=false;
      void api.invoke("cancel_query").catch(()=>{});
    }
    app.graphView?.clearAnswer();
    revision++;
    lastSearch = null;
    card.hidden = true;
    output.replaceChildren();
    quotes.replaceChildren();
    $("answer-learning").hidden = $("result-switch").hidden = $("answer-actions").hidden = true;
    showCitations(false);
    $("answer-count").textContent = "";
    $("answer-copy").onclick = null;
    quotes.classList.remove("expanded");
    $("answer-sources").setAttribute("aria-expanded","false");
    $("answer-sources").lastChild.textContent=tr("展开引文");
  }
  const baseKey = () => storage+".auto-answer."+pathKey(app.settings.workspace);
  const autoKey = () => baseKey()+(linked()?".libraries."+linked():"");
  function available() {
    return app.settings.agentQuery && (app.llm?.has_key || app.llm?.key_source==="enterprise");
  }
  function showPreference() {
    // Show the previous selection while restoring the model and catalog.
    // A preview can never initiate generation or override a scope preference.
    const pending = (!app.llm && !app.llmReadFailed) || app.llm?.key_source==="provider_pending";
    const preview = previewKey(storage);
    const restoring = app.restoringRange && app.libraryRange===undefined && !scope.value;
    const enabled = localStorage.getItem(autoKey())!=="false";
    const previous = localStorage.getItem(preview);
    const preferred = restoring && previous!==null ? previous==="true" : enabled;
    const ready = !!available();
    automatic.disabled = !ready || preferred!==enabled;
    automatic.checked = !!app.settings.agentQuery && (ready || pending) && preferred;
    if (!restoring && !pending && !scope.value && previous!==String(automatic.checked))
      localStorage.setItem(preview,String(automatic.checked));
    method.disabled = $("method-list").disabled = !!linked();
    $("answer-method-note").textContent=linked()
      ? tr("仅使用本次选中范围内的检索结果，按知识库核对引文。不会跨库读写已学方法。")
      : tr("仅学习有多份原件支持、通过复核的方法，保存在当前知识库，按来源组合隔离。原件失效时停用。模型判断仍可能出错。");
    $("auto-hint").hidden = pending || ready;
    const active = !automatic.disabled && automatic.checked;
    $("answer-go").classList.toggle("automatic",active);
    $("answer-go").title = active
      ? tr("已启用自动回答。点击可重新生成，或在回答设置中关闭。")
      : tr("发送问题和相关资料节选给配置的模型，逐条核对引文");
    $("auto-badge").hidden = !active;
  }
  function refresh() {
    const label = scope.selectedOptions[0]?.textContent || "";
    const caption = !scope.value ? tr("全部来源") : label.split(/[\\/]/).filter(Boolean).pop() || label;
    $("scope-caption").textContent = caption;
    $("scope-control").classList.toggle("scoped",!!scope.value);
    $("scope-control").title = scope.title = label;
    showPreference();
    const key = scopeKey();
    if (key !== lastScope) {
      reset();
      $("method-output").replaceChildren();
      lastScope = key;
    }
  }
  function message(text,configure=false) {
    card.hidden = false;
    output.replaceChildren(node("p", text));
    if (configure) output.append(button(tr("前往 LLM 配置"),()=>choosePage("llm")));
  }
  function referenceName(ref) {
    // Project-scoped proof packets may contain opaque filenames. Only use a filename
    // already visible in this search, for the exact same object version.
    const hit=app.evidence.find(item=>item.object_id===ref.object_id && item.source.version===ref.file_version);
    const name=hit?.source.path?.split(/[\\/]/).pop() || ref.file_name;
    if (!name || /^file-[a-f\d-]{32,}$/i.test(name)) return tr("引用原件");
    if (/^[a-f\d]{40,64}\.txt$/i.test(name) && hit?.excerpt?.startsWith("Git 提交 ")) return tr("Git 提交 ")+name.slice(0,12);
    return name;
  }
  function render(result,workspace,ticket) {
    output.replaceChildren();
    const refs = [], numbers = new Map(), lines = [];
    const quoteText = ref => ref.image_transcription
      ? ref.quote + "\n" + tr("图片识别（需核对） · ") + ref.image_transcription
      : ref.quote;
    const open = ref => previewEvidence(workspace,ref.object_id,ref.file_version,ref.quote);
    let unsupported = 0;
    const missing = new Set(), statements = new Set();
    for (const claim of result.claims || []) {
      if (claim.status !== "supported" || !claim.evidence?.length || !claim.statement) {
        if (claim.question_part) missing.add(claim.question_part);
        unsupported++;
        continue;
      }
      const statementKey=claim.statement.trim().replace(/\s+/gu," ");
      if(statements.has(statementKey))continue;
      statements.add(statementKey);
      const line = node("p",claim.statement);
      const used = new Set();
      for (const ref of claim.evidence) {
        const key = JSON.stringify([ref.object_id,ref.file_version,ref.quote,ref.image_transcription]);
        if (!numbers.has(key)) {
          refs.push(ref);
          numbers.set(key,refs.length);
        }
        const n = numbers.get(key);
        if (used.has(n)) continue;
        used.add(n);
        const tag = button(String(n),()=>open(ref),"cite-chip");
        tag.title = referenceName(ref)+" · "+quoteText(ref);
        tag.setAttribute("aria-label",tr("核对引文 ")+n+"，"+referenceName(ref));
        line.append(tag);
      }
      output.append(line);
      lines.push(claim.statement+" "+[...used].map(n=>"["+n+"]").join(""));
    }
    if (unsupported || !refs.length) {
      const warning = missing.size ? tr("以下问题的依据不足 · @", [...missing].join(" / ")) : refs.length ? tr("另有 ")+unsupported+tr(" 项缺少充分依据，暂不能确定。") : tr("当前资料不足以支持结论，请查看下方原文或调整搜索范围。");
      output.append(node("p",warning,"uncertain"));
      lines.push(warning);
    }
    const count = refs.length ? [tr("基于 ")+refs.length+tr(" 条引文")] : [];
    if (result.follow_up_searches) count.push(tr("补搜 ")+result.follow_up_searches+tr(" 次"));
    $("answer-count").textContent = count.join(" · ");
    const learning = {learned:tr("已学习新方法"),updated:tr("已更新方法"),current:tr("已有适用方法"),stopped:tr("已停用该方法")};
    const notes = [...(result.procedures_consulted || []).map(p=>tr("参考方法“")+p.title+"”"),learning[result.learning?.status]].filter(Boolean);
    $("answer-learning").textContent=notes.join(" · ");
    $("answer-learning").hidden=!notes.length;
    if (!refs.length) return;
    app.graphView?.addAnswer(question(),refs,()=>{
      if(ticket!==revision)return;
      showCitations(true);
      output.tabIndex=-1;
      output.focus({preventScroll:true});
      card.scrollIntoView({block:"center"});
    });
    $("answer-actions").hidden = $("result-switch").hidden = false;
    $("quote-count").textContent=refs.length;
    $("result-count").textContent=app.evidence.length;
    showCitations(true);
    refs.forEach((ref,i)=>{
      const row = button("",()=>open(ref),"quote-row");
      const file=referenceName(ref);
      const location=[ref.page && tr("第 ")+ref.page+tr(" 页"),ref.start_line && tr("第 ")+ref.start_line+tr(" 行"),tr("版本 ")+ref.file_version].filter(Boolean);
      row.append(node("span",String(i+1),"quote-number"),node("strong",file),
        node("span",quoteText(ref),"quote-text"),node("small",location.join(" · ")),node("span","›","quote-arrow"));
      row.title=tr("核对原文 · ")+file;
      quotes.append(row);
    });
    $("answer-copy").onclick = () => readTask(tr("正在核对引文…"),async()=>{
      const sources = [];
      for (const [i,ref] of refs.entries()) {
        if (revision !== ticket) return;
        const proof = await verifyEvidence(workspace,ref.object_id,ref.file_version);
        if (!(proof.text ?? proof.excerpt ?? "").includes(ref.quote)) throw new Error(tr("引文已变化，请重新检索。"));
        sources.push("["+(i+1)+"] "+citation(proof.source)+"\n"+quoteText(ref));
      }
      if (revision === ticket) await clipboard(lines.join("\n")+"\n\n"+sources.join("\n\n"),tr("已复制回答与核对过的引用。"));
    });
  }

  async function run({manual=false,repair=false}={}) {
    const q = question();
    if (!q) { $("question").focus(); return notify(tr("请先输入问题。"),true); }
    if (app.busy && !(app.maintaining && !app.reading)) return;
    const workspace = app.settings.workspace;
    const key = JSON.stringify([q,scopeKey(),mode(),$("search-range").value]);
    const reuse = manual && key===lastSearch && app.evidence?.length;
    reset();
    const ticket = revision;
    const current = () => ticket===revision && workspace===app.settings.workspace && q===question() && lastScope===scopeKey();
    if (!reuse) {
      const previous = app.evidence;
      await searchEvidence(repair);
      if (!current() || previous === app.evidence) return;
    }
    lastSearch = key;
    if (!$("analytic-result").hidden) return;
    if (!manual && (automatic.disabled || !automatic.checked || app.page!=="search" || app.pendingPreview || app.reading)) return;
    if (!app.evidence?.length) return message(tr("未检索到可引用的原文，请换个关键词或扩大搜索范围。"));
    if (["vision","multimodal"].includes(mode())) return message(tr("当前模式可在结果中选择图片提问。综合回答适用于文本检索。"));
    const active = members();
    if (!linked() && !active.length) return message(tr("当前范围没有可用来源。"));
    if (!available())
      return message(tr("请启用自然语言查询并配置模型。下方的本地检索结果仍可使用。"),true);
    const sources = scope.value ? active.map(s=>s.source_id) : [];
    const policy = linked() ? "off" : method.value;
    const mixed = linked() || active.some(s=>s.sharded);
    const hits = mixed ? app.evidence.filter(r=>r.excerpt?.trim()).slice(0,24).map(r=>[r.object_id,r.source.version]) : [];
    if (mixed && !hits.length) return message(tr("未检索到可引用的原文，请换个关键词或扩大搜索范围。"));
    const progress = mixed ? tr("正在根据本次检索结果回答并核对引文…") : tr("正在整理原文、核对引文，必要时会补搜。");
    await readTask(progress,async()=>{
      message(progress);
      const stop = button(tr("停止生成"),async()=>{
        stop.disabled=true;
        try { await api.invoke("cancel_query"); }
        catch (error) { notify(String(error),true);stop.disabled=false; }
      });
      output.append(stop);
      try {
        generating=true;
        const result = await perform({action:"grounded_answer",question:q,workspace,sources,hits,
          learn:policy==="learn",use_procedures:policy!=="off"});
        if (current()) render(result,workspace,ticket);
      } catch (error) {
        if (!current()) return;
        if (/取消|cancel/i.test(String(error))) message(tr("已停止生成，检索结果已保留。"));
        else {
          message(tr("综合回答暂不可用，仍可查看下方原文。"));
          const reason=node("details");
          reason.append(node("summary",tr("查看原因")),node("p",String(error),"subtle"));
          output.append(reason,button(tr("重试"),()=>run({manual:true})));
        }
      } finally { generating=false; }
    },true,true);
  }
  $("answer-go").onclick=()=>run({manual:true});
  $("show-citations").onclick=()=>showCitations(true);
  $("show-hits").onclick=()=>showCitations(false);
  $("answer-sources").onclick=()=>{
    showCitations(true);
    const expanded=quotes.classList.toggle("expanded");
    $("answer-sources").setAttribute("aria-expanded",String(expanded));
    $("answer-sources").lastChild.textContent=expanded?tr("收起引文"):tr("展开引文");
  };
  automatic.onchange=()=>{
    localStorage.setItem(autoKey(),String(automatic.checked));
    if (!scope.value) localStorage.setItem(previewKey(storage),String(automatic.checked));
    showPreference();
  };
  $("question").addEventListener("input",reset);
  for (const id of ["retrieval-mode","search-range","multimodal-llm"]) $(id).addEventListener("change",reset);
  $("search-form").addEventListener("submit",event=>{event.preventDefault();void run();});
  $("search-repair").onclick=()=>run({repair:true});
  refresh();
  return {reset,refresh,showPreference};
}

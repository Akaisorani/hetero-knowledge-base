// Static line art shared across the desktop workspace.
const $=s=>document.getElementById(s);
const icons={
search:"M19 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0M17 16l5 5",home:"M3 10l9-7 9 7v10H3zM9 20v-7h6v7",file:"M5 2h9l5 5v15H5zM14 2v6h5M8 12h8m-8 4h6",folder:"M2 6a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2zM2 10h20",code:"M7 7l-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",chat:"M5 18l-2 4v-6a9.5 8.5 0 1 1 4 3zM8 10h8m-8 4h5",git:"M6 7v10m0 5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 1 0 0 5M6 7a2.5 2.5 0 1 0 0-5 2.5 2.5 0 1 0 0 5M18 8a2.5 2.5 0 1 0 0-5 2.5 2.5 0 1 0 0 5M6 17c1-6 12 0 12-9",layers:"M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",graph:"M7 9l4-4m3 0 4 5M6 14l5 5m3 0 4-5M14.5 4a2.5 2.5 0 1 0-5 0 2.5 2.5 0 1 0 5 0M14.5 20a2.5 2.5 0 1 0-5 0 2.5 2.5 0 1 0 5 0M7 12a2.5 2.5 0 1 0-5 0 2.5 2.5 0 1 0 5 0M22 12a2.5 2.5 0 1 0-5 0 2.5 2.5 0 1 0 5 0",spark:"M10 4C9 11 8 12 2 13c6 1 7 2 8 9 1-7 2-8 8-9-6-1-7-2-8-9zM19 2v6m-3-3h6",chart:"M3 3v18h18M8 16v-5m5 5V5m5 11V8",time:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2",plug:"M9 3v5m6-5v5M6 8h12v4a6 6 0 0 1-12 0zM12 18v4",settings:"M2 6h4m5 0h11M2 12h11m5 0h4M2 18h5m5 0h10M11 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0m7 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0m-6 6a2.5 2.5 0 1 1-5 0 2.5 2.5 0 1 1 5 0",book:"M12 6Q8 3 2 4v15q6-1 10 2 4-3 10-2V4q-6-1-10 2v15",bookmark:"M5 3h14v18l-7-5-7 5z",copy:"M8 8h12v13H8zM16 5V3H4v13h1",plus:"M4 12h16M12 4v16",minus:"M4 12h16",expand:"M8 4H4v4m12-4h4v4M4 16v4h4m8 0h4v-4",right:"M9 5l7 7-7 7",down:"M6 9l6 6 6-6",arrow:"M4 12h15m-6-6 6 6-6 6",out:"M9 5H4v15h15v-5M12 12l8-8m-7 0h7v7",close:"M5 5l14 14M5 19L19 5",ok:"M4 12l5 5L20 6",thumb:"M8 10v11H3V10zm0 0 5-8c3 0 3 2 2 7h5q2 0 1 4l-2 8H8",star:"M12 2l3 7 7 1-5 5 1 7-6-4-6 4 1-7-5-5 7-1z",db:"M3 6a9 3.5 0 1 1 18 0 9 3.5 0 1 1-18 0v12a9 3.5 0 1 0 18 0V6M3 12a9 3.5 0 1 0 18 0",more:"M4 12h.1m7.8 0h.1m7.8 0h.1",panel:"M3 4h18v16H3zM9 4v16"}
const icon=(k,n=18,cl='')=>`<svg aria-hidden="true" class="${cl}" width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${k==='more'?3.4:1.75}" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[k]}"/></svg>`
const logo=`<svg aria-hidden="true" class="logo" width="31" height="31" viewBox="0 0 32 32"><path d="M16 4L28 16 16 28 4 16Z" stroke="currentColor" stroke-width="4" fill="none"/><g fill="currentColor">${[[16,5],[5,16],[16,27],[27,16]].map(([x,y])=>`<circle cx="${x}" cy="${y}" r="4.7"/>`).join('')}</g></svg>`

let actions;
const root = document.documentElement;
function prefix(element, name, size=17) {
  element.insertAdjacentHTML("afterbegin",icon(name,size));
}
function focusSearch() {
  actions.choosePage("search");
  $("question").focus();
  $("question").select();
}
function openProjects(reset) {
  if (actions.busy()) return;
  actions.choosePage("search");
  if (reset) actions.selectProject("");
  $("project-panel").open = true;
  $(reset ? "project-name" : "project-panel").scrollIntoView({block:"center"});
  if (reset) $("project-name").focus();
}
function enlarge(value) {
  const button = $("graph-full");
  button.setAttribute("aria-pressed", String(value));
  button.title = value ? "还原图谱 (Esc)" : "扩大图谱";
  button.setAttribute("aria-label",button.title);
  button.innerHTML = icon(value ? "close" : "expand",16);
  $("knowledge-graph").classList.toggle("wide",value);
  root.classList.toggle("reading-graph", value);
  for (const el of document.querySelectorAll(".sidebar,.appbar,#search-page > :not(#result-layout),.result-stream"))
    el.inert = value;
}
export function initAppearance(options) {
  actions = options;
  document.querySelector(".brand").insertAdjacentHTML("afterbegin",logo);
  const symbols = {search:"search",sources:"folder",plugins:"plug",market:"panel",llm:"settings",library:"layers",remote:"db",sql:"code"};
  for(const item of document.querySelectorAll(".nav-item")) {
    item.querySelector("span").innerHTML = icon(symbols[item.dataset.page]);
  }
  prefix($("scope-home"),"layers",18);
  $("scope-home").insertAdjacentHTML("beforeend",icon("down",15));
  $("scope-list").addEventListener("beforetoggle",event=>{
    if (event.newState!=="open") return;
    const list = $("scope-list");
    const button = $("scope-home").getBoundingClientRect();
    list.style.left=button.left+"px";
    list.style.top=button.bottom+6+"px";
    list.replaceChildren();
    function add(name, action, symbol, current=false){
      const option=document.createElement("button");
      option.textContent=name;
      option.title=name;
      option.classList.toggle("current",current);
      option.type="button";
      option.disabled=actions.busy();
      prefix(option,symbol);
      option.onclick=()=>{list.hidePopover(); action();};
      list.append(option);
    }
    const select=$("search-source");
    const switchTo=id=>{if (select.value!==id) actions.selectProject(id); focusSearch();};
    add("全部已启用来源",()=>switchTo(""),"layers",!select.value);
    for(const p of actions.projects()) add(p.name,()=>switchTo(p.id),"folder",p.id===select.value);
    add("管理项目与收藏",()=>openProjects(false),"bookmark");
    add("管理知识库",()=>actions.choosePage("library"),"settings");
  });
  $("scope-home").title = "选择搜索项目或管理收藏";
  prefix($("crumb-home"),"folder");
  $("crumb-home").insertAdjacentHTML("beforeend",icon("right",14));
  $("crumb-home").onclick = () => actions.choosePage("library");
  prefix($("quick-search"),"search",15);
  $("quick-search").onclick = focusSearch;
  prefix($("quick-add"),"plus");
  $("quick-add").onclick = () => { actions.choosePage("sources"); $("add-folder").focus(); };
  prefix($("rail-add"),"plus",16);
  $("rail-add").onclick = () => openProjects(true);
  prefix($("search-form"),"search",23);
  document.querySelector("#search-form .primary").insertAdjacentHTML("beforeend",icon("arrow",17));
  prefix($("scope-control"),"layers",17);
  $("scope-control").insertAdjacentHTML("beforeend",icon("down",14));
  for (const [id,key] of [["answer-go","spark"],["answer-title","spark"],["answer-copy","copy"],["answer-sources","book"]])
    prefix($(id),key,id==="answer-title" ? 20 : 16);
  for(const [id,key] of [["answer-panel","settings"],["project-panel","bookmark"],["search-options","panel"]])
    prefix(document.querySelector("#"+id+" > summary"),key,16);
  for (const [id,key] of [["add-folder","folder"],["add-chat","chat"],["add-db","db"],["add-git","git"]]) {
    prefix($(id),key,16);
  }
  $("graph-full").onclick = () => enlarge(!$("knowledge-graph").classList.contains("wide"));
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && root.classList.contains("reading-graph") && !document.querySelector("dialog[open]")) {
      enlarge(false);
      $("graph-full").focus();
    }
  });
  new MutationObserver(() => {
    if ($("knowledge-graph").hidden && root.classList.contains("reading-graph")) enlarge(false);
  }).observe($("knowledge-graph"),{attributes:true,attributeFilter:["hidden"]});
  enlarge(false);
}
export function showPageTitle(page) {
  if (root.classList.contains("reading-graph")) enlarge(false);
  if (root.dataset.page !== page) window.scrollTo(0,0);
  root.dataset.page = page;
  $("crumb-page").textContent = document.querySelector(".nav-item[data-page='"+page+"']").textContent.trim();
}
export function renderShortcuts(items, project) {
  $("rail-projects").replaceChildren(...items.slice(0,6).map(p => {
    const item=document.createElement("button");
    item.type="button";
    item.title=p.name;
    item.textContent=p.name;
    item.classList.toggle("current",p.id===project?.id);
    item.onclick=()=>{
      if (actions.busy()) return;
      if ($("search-source").value!==p.id) actions.selectProject(p.id);
      focusSearch();
    };
    return item;
  }));
  if(!items.length){
    const add=document.createElement("button");
    add.textContent="组织项目与收藏";
    add.onclick=()=>openProjects(false);
    $("rail-projects").append(add);
  }
}
export function resultKind(title,git) {
  const kind=git ? "git" : /\.(js|ts|rs|py|sql|java|cpp|go)$/i.test(title) ? "code" :
    /\.(jsonl?|chat)$/i.test(title) ? "chat" : /测试|报表|图表|\.csv$/i.test(title) ? "chart" : "file";
  return kind;
}
const symbols=new Map();
export function resultSymbol(kind) {
  if (!symbols.has(kind)) symbols.set(kind, new Path2D(icons[kind]));
  return symbols.get(kind);
}
export function decorateResult(row,title,git) {
  const kind=resultKind(title,git);
  row.dataset.kind=kind;
  row.insertAdjacentHTML("afterbegin",icon(kind,20,"result-icon"));
}

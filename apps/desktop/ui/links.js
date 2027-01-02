import { bindCenter } from "./center.js";
import { tr, bilingualError } from "./language.js";
export function bindLinks({ $, api, app, node, button, clipboard, choosePage }) {
  const request = (action, args = {}) => api.invoke("knowledge_links", {request:{action, ...args}});
  const status = $("link-status"), dialog = $("link-dialog");
  document.body.append(dialog);
  const value = name => $("link-"+name).value.trim();
  let sequence = 0, catalog, enabled = [];
  bindCenter({$, node, button, request, choosePage, ask, secret, refresh, libraries:()=>catalog?.libraries || []});
  const run = fn => async (...args) => {
    try { await fn(...args); }
    catch (e) { tell(bilingualError(e, "连接操作失败，请检查输入和网络。")); }
  };
  function bind(id, fn) {
    const btn = $("link-"+id);
    btn.onclick = run(async () => {
      btn.disabled = true;
      try { await fn(); } finally { btn.disabled = false; }
    });
  }
  function ask(title, text, label=tr("确认")) {
    $("link-title").textContent=title;
    $("link-info").textContent=text;
    $("link-ok").textContent=label;
    return new Promise(resolve=>{
      $("link-cancel").onclick=()=>dialog.close("cancel");
      $("link-ok").onclick=()=>dialog.close("ok");
      dialog.onclose=()=>{
        $("link-info").textContent="";
        resolve(dialog.returnValue==="ok");
      };
      dialog.returnValue="";
      dialog.showModal();
    });
  }
  async function secret(title,text) {
    if (await ask(title,text,tr("复制"))) await clipboard(text,tr("已复制，请通过安全渠道传递。"));
  }
  function updateRange() {
    enabled = catalog.libraries.filter(lib=>lib.enabled && !lib.paused);
    const ids = enabled.map(lib=>lib.id).sort();
    // With no link component or no published profile, ordinary desktop
    // search remains available. Explicitly clearing every checkbox is different.
    const range = !catalog.libraries.length || (ids.length===1 && ids[0]==="local") ? "" : JSON.stringify(ids);
    const previous = app.libraryRange || "";
    app.libraryRange = range;
    const source = $("search-source");
    const allowFilter = !range || ids.includes("local");
    if (!allowFilter) source.value = "";
    $("scope-control").hidden = !allowFilter;
    $("search-form").classList.toggle("without-filter",!allowFilter);
    if (range!==previous) {
      source.value = "";
      source.dispatchEvent(new Event("change"));
    }
    if (range!==previous || !$("link-summary").textContent) summary();
    app.synthesis?.showPreference();
  }
  function summary() {
    $("link-summary").textContent = !app.libraryRange || $("search-source").value ? "" :
      enabled.length ? enabled.map(lib=>lib.name).join(" · ") +
        (enabled.some(lib=>!lib.local) ? tr(" · 搜索词会发送到已选服务器") : "") :
        tr("请先选择一个知识库。");
  }
  $("search-source").addEventListener("change",summary);
  function tell(text) {
    const id={plugins:"link-plugin-status",library:"link-library-status",search:"link-summary"}[app.page];
    (id?$(id):status).textContent=text;
  }
  function row(title,description,...items) {
    const div=node("div",undefined,"link-row"), info=node("div");
    info.append(node("strong",title),node("div",description,"subtle"));
    div.append(info,...items);
    return div;
  }
  function option(lib,checked,description) {
    const label=node("label",undefined,"check link-choice"), box=node("input");
    box.type="checkbox";box.checked=checked;box.value=lib.id;
    const info=node("span");
    info.append(node("strong",lib.name),node("span",description,"subtle"));
    label.append(box,info);
    return label;
  }
  const display=path=>path?.replace(/^\\\\\?\\/,"");
  const selected=id=>Array.from($(id).querySelectorAll("input:checked"),i=>i.value);
  const currentPath=path=>display(path)?.toLowerCase()===display(app.settings.workspace)?.toLowerCase();
  const openLibrary=path=>{
    if(app.busy) throw Error(tr("请等当前任务完成后再切换。"));
    $("workspace-field").value=path;
    $("workspace-field").dispatchEvent(new Event("input"));
    $("save-settings").click();
  };
  async function rememberCurrent(){
    const current=catalog?.libraries.find(l=>l.id==="local");
    if(current)await request("register",{name:current.name,path:current.path});
  }
  const create=$("link-create");
  document.body.append(create);
  const preview=()=>{
    const parent=value("parent").replace(/[\\/]+$/,"");
    $("create-preview").textContent=parent&&value("label")?tr("将创建 ")+parent+"\\"+value("label"):tr("所选目录下会新建同名文件夹。");
    $("create-error").textContent="";
  };
  $("link-label").oninput=$("link-parent").oninput=preview;
  bind("new",()=>{
    $("link-label").value="";
    $("link-parent").value="";
    preview();create.showModal();
  });
  $("create-cancel").onclick=()=>create.close();
  bind("browse",async()=>{
    const path=await api.invoke("choose_folder");
    if(path){$("link-parent").value=display(path);preview();}
  });
  $("create-form").onsubmit=async e=>{
    e.preventDefault();
    const submit=$("link-confirm-new");
    if(submit.disabled)return;
    submit.disabled=true;
    try{
      if(app.busy)throw Error(tr("请等当前任务完成。"));
      if(!value("parent")||!value("label"))throw Error(tr("请填写名称并选择存储位置。"));
      await rememberCurrent();
      const r=await request("new",{name:value("label"),parent:value("parent")});
      await refresh();openLibrary(r.path);create.close();
    }catch(err){$("create-error").textContent=bilingualError(err, "无法创建知识库，请检查名称和目录权限。");}
    finally{submit.disabled=false;}
  };
  bind("register",async()=>{
    const path=await api.invoke("choose_folder");
    if(!path)return;
    await rememberCurrent();
    const r=await request("register",{path});
    $("link-label").value="";
    await refresh();openLibrary(r.path);
  });
  function renderLocal(locals){
    const box=$("link-libraries");
    app.localLibraries=locals.map(l=>({name:l.name,current:currentPath(l.path),switchTo:run(()=>openLibrary(l.path))}));
    const current=app.localLibraries.find(l=>l.current);
    $("library-current").textContent=current?.name||tr("我的知识库");
    $("library-current").title=display(app.settings.workspace);
    box.replaceChildren();
    if(!locals.some(l=>currentPath(l.path))) box.append(row(tr("当前知识库"),display(app.settings.workspace),
      button(tr("添加数据源"),()=>choosePage("sources"))));
    for(const l of locals) {
      const rename=button(tr("重命名"),run(async()=>{
        const input=node("input");
        input.value=l.name;input.maxLength=40;input.setAttribute("aria-label",tr("新名称"));
        const pending=ask(tr("修改知识库名称"),"",tr("保存"));
        $("link-info").append(input);input.select();
        if(await pending && input.value.trim()){
          await request("register",{path:l.path,name:input.value.trim()});
          await request("devices");await refresh();tell(tr("已更新知识库名称及本机共享名称。"));
        }
      }));
      box.append(row(l.name,display(l.path), currentPath(l.path)?node("span",tr("当前"),"subtle"):
        button(tr("切换"),run(()=>openLibrary(l.path))),rename));
    }
  }
  let probe, lastProbe = 0;
  const peerState = new Map();
  function versionLabel(peer) {
    if (!peer) return tr("正在核对远端版本…");
    if (peer.state === "unreachable") return tr("远端不可达，无法核对版本");
    if (peer.state === "identity") return tr("服务器身份已变化，请核对连接");
    const name = peer.version ? "HKB " + peer.version : tr("远端未报告软件版本");
    if (peer.state === "incompatible") return name + " · " + tr("无法连接，远端协议 @ 与本机协议 1 不兼容，请更新较旧的一端",peer.api);
    return name + " · " + (peer.api ? tr("协议 @ 兼容",peer.api) : tr("协议未知"));
  }
  function peerLabel(lib) {
    const peer=node("small");
    peer.dataset.peer=lib.parent_id||lib.id;
    if(lib.federated)peer.dataset.replica="true";
    return peer;
  }
  function showPeers() {
    for (const el of document.querySelectorAll("[data-peer]")) {
      const peer = peerState.get(el.dataset.peer);
      el.textContent = el.dataset.replica ? tr("中心版本 · @",versionLabel(peer)) : versionLabel(peer);
      el.classList.toggle("peer-error",peer?.state==="incompatible");
    }
  }
  function probePeers(remote,force=false) {
    remote=remote.filter(l=>!l.federated);
    if (!remote.length || probe) return;
    if (!force && Date.now()-lastProbe < 60000 && remote.every(l=>peerState.has(l.id))) return;
    probe = request("versions").then(({versions})=>{
      for (const l of remote) peerState.set(l.id,versions[l.id] || {state:"unknown"});
    }).catch(()=>{
      for (const l of remote) peerState.set(l.id,{state:"unreachable"});
    }).finally(()=>{lastProbe=Date.now();probe=null;showPeers();});
  }
  function renderConnections(remote) {
    const out=$("link-connections");out.replaceChildren();
    $("link-search").hidden=!remote.length;
    if(!remote.length)out.append(node("p",tr("尚未加入其他服务器。"),"subtle"));
    for(const id of new Set(remote.map(l=>l.server_id))){
      const libs=remote.filter(l=>l.server_id===id);
      for (const lib of libs) {
        const status={offline:"来源离线",live:"仅在线",paused:"暂停同步",syncing:"同步中",synced:"已同步",partial:"同步未完成，仅检索已校验的文件"};
        const r=row(lib.name,lib.username+" · "+id+(lib.federated?" · "+tr(lib.same_workspace_as?"本机库的联邦副本":"联邦")+" · "+tr(status[lib.status])+
          (lib.updated?" · "+new Date(lib.updated*1000).toLocaleString():""):""));
        r.firstChild.append(peerLabel(lib));
        out.append(r);
      }
      const anchor=libs.find(l=>l.providing)||libs.find(l=>l.center&&!l.personal&&!l.federated);
      if(anchor)out.append(row(tr("双向连接"),tr("仅提供本机已共享的库，默认同步原件和索引。"),
        button(tr(anchor.providing?"撤回本机共享":"提供本机共享"),run(async()=>{
          if(!await ask(tr("双向连接"),tr(anchor.providing?"移除中心的副本，保留本机资料。":"向此中心所有成员开放本机当前及以后共享的库。"),tr("确认")))return;
          await request("provide",{library:anchor.id,enabled:!anchor.providing});await refresh();
        }))));
      out.append(row(tr("服务器")+" · "+id,"",
        button(tr("核对版本"),()=>probePeers(remote,true)),
        button(tr("检索范围"),()=>{choosePage("search");$("link-range").hidden=false;}),button(tr("断开"),run(async()=>{
          if(!await ask(tr("断开此服务器？"),tr("将移除此服务器在本机的所有连接。请先确认已保存身份密钥。"),tr("断开"))) return;
          await request("forget",{library:libs[0].id});await refresh();
        }))));
    }
  }
  async function refresh(initial=false) {
    const ticket=++sequence;
    const next=await request("libraries");
    if(ticket!==sequence) return;
    catalog=next;
    const locals=catalog.libraries.filter(l=>l.local);
    updateRange();
    const list=$("link-list");
    list.replaceChildren();
    if(!catalog.libraries.length) list.append(node("p",tr("尚无可检索的知识库。请先添加数据源，或加入一台服务器。"),"subtle"));
    for(const lib of catalog.libraries){
      const label=option(lib,lib.enabled&&!lib.paused,lib.local?(lib.paused?tr("已暂停 · "):tr("本机 · "))+display(lib.path):lib.username+" · "+lib.server_id+" · "+(lib.personal?tr("仅自己可见"):lib.write?tr("共享读写"):tr("共享只读")));
      if (!lib.local) {
        if(lib.federated && lib.same_workspace_as)label.lastChild.append(node("small",tr("本机库的联邦副本")));
        label.lastChild.append(peerLabel(lib));
      }
      const box=label.querySelector("input");
      box.disabled=!!lib.paused;
      box.onchange=run(async()=>{
        box.disabled=true;
        try { await request("toggle",{library:lib.id,enabled:box.checked});tell(tr("范围已保存。")); }
        finally { await refresh(); }
      });
      list.append(label);
    }
    renderLocal(locals);renderConnections(catalog.libraries.filter(l=>!l.local));
    showPeers();
    if (app.page==="remote" || !$("link-range").hidden) probePeers(catalog.libraries.filter(l=>!l.local));
    if(initial || (app.page==="remote" && !$("link-share").hidden)) await admin(locals);
  }
  function tab(share) {
    $("link-form").hidden=share;$("link-share").hidden=!share;
    for(const id of ["offer","receive"]){
      const active=(id==="offer")===share;
      $("link-"+id).className=active?"primary":"secondary";
      $("link-"+id).setAttribute("aria-pressed",String(active));
    }
    status.textContent="";
  }
  bind("receive",()=>tab(false));
  bind("offer",async()=>{tab(true);await refresh();});
  bind("connect",()=>{tab(false);choosePage("remote");$("link-host").focus();});
  bind("local",()=>choosePage("library"));
  bind("manage",async()=>{$("link-range").hidden=!$("link-range").hidden;if(!$("link-range").hidden)await refresh();});
  function validateUser(required=false) {
    const user=value("user").toLowerCase(), existing=$("link-existing").open;
    const valid=(!required&&!user) || (user && [...user].length<=48 &&
      (existing ? !/[\p{C}\p{Zl}\p{Zp}]/u.test(user) : /^[\p{L}\p{N}_. -]+$/u.test(user)));
    const hint=$("link-user-error");
    hint.hidden=!!valid;
    hint.textContent=valid?"":"用户名需为 1–48 个字符，可用字母、数字、空格和 - _ . / Use 1–48 letters, numbers, spaces, hyphens, underscores or periods.";
    $("link-user").setAttribute("aria-invalid",String(!valid));
    return valid;
  }
  $("link-user").oninput=()=>validateUser();
  $("link-existing").ontoggle=()=>{
    validateUser();
    $("link-user-label").textContent=$("link-existing").open?tr("用户名"):tr("创建用户名");
    $("link-proof").value="";
  };
  bind("search",async()=>{
    await refresh();
    choosePage("search");
    if(!enabled.length) $("link-range").hidden=false;
    $("question").focus();
  });
  const connection=()=>({gateway:value("gateway"),server_id:value("host"),code:value("code")});
  $("link-host").onpaste=e=>{
    const parts=/^(?:服务器 ID|Server ID) ([A-Z2-7]{26}|[\d -]{12,15})\r?\n(?:加入码|Join code) ([A-Z2-9 -]{16,19}|[a-f0-9]{64})(?:\r?\n(?:网关地址|Gateway) ([\w.:-]+))?$/i.exec(e.clipboardData.getData("text").trim());
    if(!parts)return;
    e.preventDefault();$("link-host").value=parts[1];$("link-code").value=parts[2];
    $("link-gateway").value=parts[3]||"hkb.akaisora.tech:38763";
    $("link-host").dispatchEvent(new Event("input"));
    tell(tr("已填入邀请信息。"));
  };
  for(const id of ["gateway","host","code"])$("link-"+id).oninput=()=>{
    $("link-account").hidden=true;$("link-discover").hidden=false;
  };
  $("link-form").onsubmit=e=>{
    e.preventDefault();
    if(!$("link-account").hidden){$("link-join").click();return;}
    void run(async()=>{
      $("link-discover").disabled=true;
      try{
        tell(tr("正在验证服务器身份并获取知识库…"));
        const r=await request("discover",connection());
        $("link-provide").parentElement.hidden=r.federation!==1;
        $("link-provide").checked=r.federation===1;
        $("link-space").replaceChildren(...r.workspaces.map(w=>option({...w,id:w.workspace_id},true,w.write?tr("共享读写"):tr("共享只读"))));
        $("link-account").hidden=!r.workspaces.length;
        $("link-discover").hidden=!!r.workspaces.length;
        tell(r.workspaces.length?"":tr("这台服务器尚未共享知识库。"));
        $("link-user").focus();
      }finally{$("link-discover").disabled=false;}
    })();
  };
  bind("join",async()=>{
    const ids=selected("link-space");
    if(!validateUser(true)) { $("link-user").focus(); return; }
    if(!ids.length) throw Error(tr("请至少选择一个知识库并填写用户名。"));
    if($("link-existing").open&&!value("proof"))throw Error(tr("请输入已有身份的密钥。"));
    tell(tr("正在加入…"));
    const r=await request("enroll",{...connection(),ids,provide:$("link-provide").checked,username:value("user"),proof:$("link-existing").open?value("proof"):""});
    $("link-code").value=$("link-proof").value="";
    $("link-account").hidden=true;$("link-discover").hidden=false;
    if(r.recovery_key)await secret(tr("请保存身份密钥，仅显示一次"),r.recovery_key);
    $("link-user").value="";$("link-existing").open=false;
    $("link-host").value="";
    $("link-gateway").value="hkb.akaisora.tech:38763";
    tell(tr("已加入 ")+ids.length+tr(" 个共享知识库和你的个人知识库。"));await refresh();
  });
  bind("codex",async()=>{
    const {path}=await request("configuration");
    await clipboard('[mcp_servers.heterokb]\ncommand = '+JSON.stringify(display(path))+'\nargs = ["mcp", "--agent", "codex"]\nstartup_timeout_sec = 45',tr("已复制，粘贴到 Codex 个人配置中。"));
  });
  bind("claude",async()=>{
    const {path}=await request("configuration");
    await clipboard(JSON.stringify({mcpServers:{heterokb:{command:display(path),args:["mcp","--agent","claude"]}}},null,2),tr("已复制 Claude Code 项目配置。"));
  });
  const netKey="kb.network.v2";
  const settings=()=>({port:Number(value("port")),gateway:value("origin"),lan:$("link-lan").checked});
  const prefs=()=>{const p=JSON.parse(localStorage.getItem(netKey)||"null")||{port:38763,gateway:"hkb.akaisora.tech:38763",lan:true};if(p.gateway==="akaisora.tech:38763")p.gateway="hkb.akaisora.tech:38763";return p;};
  $("link-port").value=prefs().port;$("link-origin").value=prefs().gateway;$("link-lan").checked=prefs().lan;
  const grouped=s=>s?.replace(/(.{4})(?=.)/g,"$1 ");
  function showNetwork(state) {
    $("link-network").textContent=state.stopped?"":state.starting?tr("正在启动共享…"):
      (state.online?tr("服务器在线"):state.lan?tr("仅本地网络可用"):tr("正在连接网关"))+" · "+(grouped(state.alias)||state.server_id)+(state.lan?tr(" · 本机 ")+state.lan:"");
  }
  let sharing=false;
  async function admin(locals) {
    const info=await request("devices"),target=$("link-devices");
    sharing=info.workspaces.some(w=>w.available!==false);
    const choices=$("link-choices");
    const available=locals.filter(l=>!info.workspaces.some(w=>w.library===l.id||w.workspace_id===l.share_id));
    choices.replaceChildren(...available.map(l=>option(l,false,display(l.path))));
    if(!available.length)choices.append(sharing?node("span",tr("所有可用的本机知识库均已共享。"),"subtle"):
      button(tr("先创建或打开本机知识库 →"),()=>choosePage("library")));
    $("link-write").parentElement.hidden=$("link-publish").hidden=!available.length;
    $("link-rotate").hidden=!sharing;
    target.replaceChildren();
    if(sharing){
      showNetwork(await request("ensure",prefs()));
      target.append(node("h2",tr("正在共享")));
    }
    for(const s of info.workspaces){
      const policy=s.publication||{}, mode=policy.sync||"on";
      const sync=node("select");
      sync.setAttribute("aria-label",tr("中心同步"));
      for(const [key,label] of [["on","增量同步"],["paused","暂停同步"],["off","仅在线查询"]]){
        const o=node("option",tr(label));o.value=key;o.selected=mode===key;sync.append(o);
      }
      const change=async (next,write)=>{
        await request("publication",{library:s.workspace_id,sync:next,write});await refresh();
      };
      sync.onchange=run(async()=>{
        if(sync.value==="off"&&!await ask(tr("关闭同步"),tr("已连接的中心会清理此库副本。"),tr("确认"))){sync.value=mode;return;}
        await change(sync.value,!!policy.write);
      });
      target.append(row(s.name,(s.available===false?tr("目录不可用 · 已阻止访问"):s.write?tr("共享读写"):tr("共享只读"))+" · "+display(s.path),
        sync,button(tr(policy.write?"禁止中心写入":"允许中心写入"),run(async()=>{
          if(!policy.write&&!await ask(tr("允许中心写入"),tr("允许中心成员向本库添加关联记忆，不会修改源文件。"),tr("确认")))return;
          await change(mode,!policy.write);
        })),
        button(tr("停止共享"),run(async()=>{
          if(!await ask(tr("停止共享 ")+s.name,tr("此知识库的设备授权会失效，原始资料保留。"),tr("停止共享"))) return;
          const result=await request("unshare",{workspace_id:s.workspace_id});
          await refresh();
          if(result.pending)tell(tr("中心暂不可达，保持应用运行以重试撤回。"));
          else if(!sharing)showNetwork(await request("stop"));
        }))));
    }
    if(info.devices.length)target.append(node("h2",tr("访问授权")));
    const groups=new Map();
    for(const d of info.devices){
      if(!groups.has(d.username))groups.set(d.username,[]);
      groups.get(d.username).push(d);
    }
    for(const [user,devices] of groups){
      const details=node("details");
      details.append(node("summary",user+" · "+devices.length+tr(" 项授权")));
      target.append(details);
      for(const d of devices){
      const name=info.workspaces.find(w=>w.workspace_id===d.workspace_id)?.name||tr("个人知识库");
      details.append(row(name,tr("授权 ")+d.device_id.slice(0,8),
        button(tr("撤销"),run(async()=>{
          if(!await ask(tr("撤销对 ")+name+tr(" 的访问？"),tr("仅撤销该设备对此知识库的授权。"),tr("撤销")))return;
          await request("revoke",{device_id:d.device_id});await refresh();
        }))));
      }
    }
  }
  setInterval(run(async()=>{
    if(sharing && app.page==="remote" && !$("link-share").hidden)showNetwork(await request("ensure",prefs()));
  }),5000);
  async function invite(){
    tell(tr("正在检查网关连接…"));
    let state=await request("ensure",prefs());
    for(let n=0;n<24&&!state.online;n++){
      await new Promise(resolve=>setTimeout(resolve,450));
      state=await request("status");
      if(state.stopped)break;
    }
    showNetwork(state);
    if(!state.online&&!state.lan)throw Error(tr("暂时无法连接网关，请检查网络或在网络设置中更改端口。"));
    const r=await request("join-code");
    const gateway=state.online?state.gateway:state.lan;
    const extra=gateway==="hkb.akaisora.tech:38763"?"":tr("\n网关地址 ")+gateway;
    tell(state.online?tr("已生成新加入码。旧码已失效，已加入的设备不受影响。"):tr("默认网关不可达。请将本机网关地址一起发给对方，仅在对方能访问此地址时可用。"));
    await secret(state.online?tr("加入码长期有效 · 仅发送给受信任的人"):tr("请同时复制本机网关地址"),tr("服务器 ID ")+(grouped(r.alias)||state.server_id)+tr("\n加入码 ")+grouped(r.join_code)+extra);
  }
  bind("apply",async()=>{
    const options=settings();
    if(!Number.isInteger(options.port)||options.port<1024||options.port>65535|| !/^[\w.-]+(?::\d{1,5})?$/.test(options.gateway)||Number(options.gateway.split(":")[1]||38763)>65535) throw Error(tr("请检查网关和端口。"));
    localStorage.setItem(netKey,JSON.stringify(options));
    if(sharing) showNetwork(await request("restart",options));
    tell(tr("网络设置已保存。"));
  });
  bind("publish",async()=>{
    const ids=selected("link-choices");
    if(!ids.length)throw Error(tr("请先勾选要共享的本机知识库。"));
    const names=catalog.libraries.filter(l=>ids.includes(l.id)).map(l=>l.name);
    const write=$("link-write").checked;
    if(!await ask(tr("确认共享 ")+names.join("、")+"？",tr("持新加入码的人可以访问全部已共享知识库。新选中的知识库允许")+(write?tr("读写"):tr("只读"))+tr("。原加入码将失效。"),tr("共享")))return;
    try{for(const library of ids)await request("share",{library,write});}
    finally{await refresh();}
    await invite();
  });
  bind("rotate",async()=>{
    if(await ask(tr("重新生成加入码？"),tr("新码长期有效，旧加入码将立即失效。已加入的设备不受影响。"),tr("生成")))await invite();
  });
  function reference(id,file_version) {
    const [library,object_id]=JSON.parse(id.slice("linked:".length));
    if(!enabled.some(lib=>lib.id===library)) throw Error(tr("范围已变更。"));
    return {library,object_id,file_version};
  }
  function location(lib,hit,version) {
    const v=hit.visual;
    const time=v?.timestamp_ms!=null ? v.timestamp_ms+" ms" :
      v?.start_ms!=null ? v.start_ms+"–"+v.end_ms+" ms" : "";
    const path = [lib.name,hit.file_name || hit.object_id,time].filter(Boolean).join(" · ");
    return {path,version,page:hit.page,start_line:hit.start_line,end_line:hit.end_line};
  }
  const relations={cite:"引用",supplement:"补充",correct:"纠正",verify:"验证",conflict:"冲突",supersede:"替代"};
  async function contribute(lib,hit) {
    const targets=enabled.filter(l=>l.center&&l.server_id===lib.server_id&&l.write&&(!l.federated||l.id===lib.id))
      .sort((a,b)=>Number(!!b.personal)-Number(!!a.personal));
    const dest=node("select"),relation=node("select"),title=node("input"),body=node("textarea");
    for(const l of targets){
      const o=node("option",l.name+" · "+tr(l.personal?"仅自己可见":l.federated?"写入来源端":"成员可见"));
      o.value=l.id;dest.append(o);
    }
    for(const [key,label] of Object.entries(relations)){
      const o=node("option",tr(label));o.value=key;relation.append(o);
    }
    relation.value="supplement";
    title.maxLength=200;body.maxLength=12000;body.rows=5;
    const pending=ask(tr("添加关联记忆"),lib.name+" · "+(hit.file_name||hit.object_id)+" · v"+hit.file_version,tr("保存"));
    for(const [name,control] of [["保存到",dest],["与原文的关系",relation],["标题",title],["内容",body]]){
      const label=node("label",tr(name));label.append(control);$("link-info").append(label);
    }
    title.focus();
    if(!await pending)return;
    if(!title.value.trim()||!body.value.trim())throw Error(tr("请填写标题和内容。"));
    const target=targets.find(l=>l.id===dest.value);
    if(!target.personal&&!await ask(tr("确认共享"),target.name+" · "+body.value,tr("确认发布")))return;
    await request("contribute",{library:target.id,shared:!target.personal,target:lib.id,
      object_id:hit.object_id,file_version:hit.file_version,request_id:crypto.randomUUID(),
      title:title.value,text:body.value,relation:relation.value});
    tell(tr("已保存，重新检索可查看关联记忆。"));
  }
  function record(hit) {
    const lib=enabled.find(lib=>lib.id===hit.library);
    if(!lib) throw Error(tr("范围已变更。"));
    const key=(id,library=lib.id)=>{
      if (!enabled.some(l=>l.id===library && (l.id===lib.id || l.federated && l.server_id===lib.server_id))) throw Error(tr("范围已变更。"));
      return id && "linked:"+JSON.stringify([library,id]);
    };
    const r=hit.retrieval || {};
    const path=(Array.isArray(r.path)?r.path:[]).map(step=>({
      from_id:key(step.from_id || step.from,step.from_library),from_version:step.from_version,
      to_id:key(step.to_id || step.to,step.to_library),to_version:step.to_version,
      evidence_id:key(step.evidence_id,step.evidence_library),evidence_version:step.evidence_version,
      relation:step.relation,confidence:step.confidence,
    }));
    const item={
      object_id:key(hit.object_id),source:location(lib,hit,hit.file_version),
      excerpt:hit.excerpt,kind:hit.kind,depth:r.depth || 0,relation:r.relation || "MATCH",
      root_id:key(r.root_object_id,r.root_library),root_version:r.root_file_version,path,
      relation_evidence_id:key(r.relation_evidence_id),relation_evidence_version:r.relation_evidence_version,
      detail:hit.excerpt,linked:true,
    };
    if(hit.visibility==="private") item.source.path+=tr(" · 仅自己可见");
    if(hit.object_id.startsWith("memory:")) {item.role="memory";item.virtual=true;}
    if(hit.reference && relations[hit.relation]){
      item.source.path+=" · "+tr(relations[hit.relation])+" · "+hit.author+" · "+new Date(hit.created*1000).toLocaleString();
      const ref=hit.reference;
      if(enabled.some(l=>l.id===ref.workspace_id))item.path.push({relation:tr(relations[hit.relation]),
        evidence_id:"linked:"+JSON.stringify([ref.workspace_id,ref.object_id]),evidence_version:ref.file_version});
    }
    if(lib.federated && !hit.object_id.includes(":") && enabled.some(l=>l.server_id===lib.server_id&&l.write&&(!l.federated||l.id===lib.id))) {
      item.contribute=run(()=>contribute(lib,hit));
    } else if(lib.write && !lib.personal && !lib.federated && !hit.object_id.includes(":")) {
      item.share=run(async()=>{
        const ref=reference(item.object_id,hit.file_version);
        const p=await request("proposal",ref);
        if(await ask(tr("向 ")+lib.name+tr(" 的成员共享以下摘录？"),p.quote,tr("确认发布"))) {
          await request("publish",{...ref,confirmed:p.digest});
          tell(tr("已保存共享记忆及原始引用。"));
        }
      });
    }
    return item;
  }
  let activeSearch;
  const timings=node("details",undefined,"subtle");
  timings.id="search-timings";
  timings.hidden=true;
  $("search-progress").after(timings);
  $("search-source").addEventListener("change",()=>{timings.hidden=true;});
  const listening=window.__TAURI__.event.listen("library-search-progress",({payload})=>{
    if(activeSearch && payload.id===activeSearch.id) activeSearch.update(payload);
  }).catch(()=>{ /* Elapsed time remains available without the event bridge. */ });
  app.links={
    async withProgress(linked, runSearch) {
      const panel=$("search-progress"), phase=$("search-phase"), list=$("search-libraries");
      const rows=new Map(), completed=new Set(), id=crypto.randomUUID(), start=performance.now();
      const range=app.libraryRange, measurements=[];
      const duration=ms=>tr("@ 秒",(ms/1000).toFixed(2));
      timings.hidden=true;
      timings.open=false;
      timings.replaceChildren();
      let since=start, step=tr("确认检索范围");
      const transition=(label,now)=>{
        if(step) measurements.push([step,now-since]);
        step=label;
        since=now;
      };
      list.replaceChildren();
      phase.textContent=linked?tr("正在确认检索范围…"):tr("本机检索中…");
      for(const lib of linked?enabled:[]) {
        const state=node("span",tr("等待检索"));
        const row=node("div");
        row.append(node("span",lib.local?tr("本机 · @",lib.name):tr("远端 · @",lib.name)),state);
        rows.set(lib.id,{state,name:lib.name});
        list.append(row);
      }
      const stages={directory:tr("正在获取远端知识库列表…"),graph:tr("正在核对远端关联…"),
        supplement:tr("正在补查本机知识库…"),notes:tr("正在读取远端关联记忆…"),merge:tr("正在合并检索结果…")};
      const labels={searching:tr("检索中"),done:tr("检索完成"),failed:tr("未能访问")};
      activeSearch={id,update({stage,library}){
        const row=rows.get(library), now=performance.now();
        if(Object.hasOwn(stages,stage)) {
          phase.textContent=stages[stage]+(row?" · "+row.name:"");
          // Directory and graph requests can overlap across centers.
          // Count their shared wall time once, not as per-center durations.
          if(step!==stages[stage]) transition(stages[stage],now);
        } else if(row && Object.hasOwn(labels,stage)) {
          if(stage==="searching") {
            transition(null,now);
            row.start=now;
          } else if(row.start!==undefined) {
            measurements.push([row.name+" · "+labels[stage],now-row.start]);
          }
          row.state.dataset.stage=stage;
          row.state.textContent=labels[stage];
          if(stage!=="searching") completed.add(library);
          phase.textContent=tr("正在检索 · 已处理 @ / @ 个库",completed.size,rows.size);
        }
      }};
      const tick=()=>$("search-elapsed").textContent=tr("已用 @ 秒",Math.floor((performance.now()-start)/1000));
      tick();
      const timer=setInterval(tick,1000);
      panel.hidden=false;
      try {
        if(linked) await listening;
        return await runSearch(id);
      } finally {
        clearInterval(timer);
        activeSearch=null;
        panel.hidden=true;
        list.replaceChildren();
        if(linked && app.libraryRange===range && !$("search-source").value) {
          const end=performance.now();
          transition(null,end);
          timings.append(node("summary",tr("本次检索用时 @ · 查看明细",duration(end-start))),
            node("div",tr("各库可能同时检索，耗时不相加。总时间不含综合回答。")));
          for(const [label,ms] of measurements) timings.append(node("div",label+" · "+duration(ms)));
          timings.hidden=false;
        }
      }
    },
    async search(query,mode,limit,focus,progressId) {
      if(!enabled.length) throw Error(tr("请先选择一个知识库。"));
      const range=app.libraryRange;
      const args={query,mode:mode==="hybrid"?"guided":mode,limit,libraries:enabled.map(lib=>lib.id)};
      if(progressId) args.progress_id=progressId;
      if(focus) {
        const ref=reference(focus.id,focus.version);
        await this.verify(focus.id,focus.version);
        Object.assign(args,{library:ref.library,focus_object:ref.object_id,scope:"documents"});
      }
      const result=await request("search",args);
      if(range!==app.libraryRange) throw Error(tr("范围已变更。"));
      const names=result.unavailable.map(id=>enabled.find(l=>l.id===id)?.name||tr("本机知识库"));
      summary();
      if(names.length) $("link-summary").textContent+=tr(" · 未能访问 ")+names.join("、");
      for(const [key,warnings] of Object.entries(result.warnings))
        $("link-summary").textContent+=" · "+(enabled.find(l=>l.id===key)?.name||"")+" "+warnings.map(w=>tr(w)).join(" · ");
      return {evidence:result.citations.map(record)};
    },
    async verify(id,version) {
      const ref=reference(id,version);
      const proof=await request("evidence",ref);
      const lib=enabled.find(lib=>lib.id===ref.library);
      if(!lib || proof.object_id!==ref.object_id || proof.file_version!==version)
        throw Error(tr("引用版本已变更，请重新检索。"));
      return {text:proof.excerpt || proof.text,source:location(lib,proof,version)};
    },
  };
  return run(refresh);
}

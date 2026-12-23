import { tr } from "./language.js";
export function bindLinks({ $, api, app, node, button, clipboard, choosePage }) {
  const request = (action, args = {}) => api.invoke("knowledge_links", {request:{action, ...args}});
  const scope = $("link-scope"), status = $("link-status"), dialog = $("link-dialog");
  document.body.append(dialog);
  const value = name => $("link-"+name).value.trim();
  let sequence = 0, catalog;
  const run = fn => async (...args) => {
    try { await fn(...args); }
    catch (e) { tell(String(e)); }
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
  function view() {
    sequence++;
    $("search-page").classList.toggle("linked-search",!!scope.value);
    $("link-results").hidden=!scope.value;
    $("link-hits").replaceChildren();
    $("link-summary").textContent=scope.value==="local"?tr("只在本机知识库检索。"):tr("将向所选知识库发送搜索词。结果仅在本机合并，不自动发送给模型。");
  }
  scope.onchange=view;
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
    }catch(err){$("create-error").textContent=String(err).replace(/^Error: /,"");}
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
  function showPeers() {
    for (const el of document.querySelectorAll("[data-peer]")) {
      const peer = peerState.get(el.dataset.peer);
      el.textContent = versionLabel(peer);
      el.classList.toggle("peer-error",peer?.state==="incompatible");
    }
  }
  function probePeers(remote,force=false) {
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
        const peer = node("small");
        peer.dataset.peer=lib.id;
        const r=row(lib.name,lib.username+" · "+id);
        r.firstChild.append(peer);
        out.append(r);
      }
      out.append(row(tr("服务器")+" · "+id,"",
        button(tr("核对版本"),()=>probePeers(remote,true)),
        button(tr("检索范围"),()=>{choosePage("search");$("link-range").hidden=false;}),button(tr("断开"),run(async()=>{
          if(!await ask(tr("断开此服务器？"),tr("将移除此服务器在本机的所有连接。请先确认已保存身份密钥。"),tr("断开"))) return;
          await request("forget",{library:libs[0].id});await refresh();
        }))));
    }
  }
  async function refresh(initial=false) {
    if(initial)await request("devices");
    catalog=await request("libraries");
    const current=scope.value;
    const locals=catalog.libraries.filter(l=>l.local);
    const enabled=catalog.libraries.filter(x=>x.enabled&&!x.paused);
    scope.replaceChildren(new Option(tr("当前知识库"),""));
    if(enabled.length)scope.add(new Option(tr("全部已选知识库（")+enabled.length+"）","all"));
    for (const s of enabled) if(s.id!=="local") scope.add(new Option(s.name+" · "+(s.local?tr("本机"):s.username),s.id));
    scope.value=current;
    if (scope.selectedIndex<0) scope.selectedIndex=0;
    if (scope.value!==current) view();
    const list=$("link-list");
    list.replaceChildren();
    if(!catalog.libraries.length) list.append(node("p",tr("尚无可检索的知识库。请先添加数据源，或加入一台服务器。"),"subtle"));
    for(const lib of catalog.libraries){
      const label=option(lib,lib.enabled&&!lib.paused,lib.local?(lib.paused?tr("已暂停 · "):tr("本机 · "))+display(lib.path):lib.username+" · "+lib.server_id+" · "+(lib.personal?tr("仅自己可见"):lib.write?tr("共享读写"):tr("共享只读")));
      if (!lib.local) {
        const peer=node("small");
        peer.dataset.peer=lib.id;
        label.lastChild.append(peer);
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
  $("link-existing").ontoggle=()=>{
    $("link-user-label").textContent=$("link-existing").open?tr("用户名"):tr("创建用户名");
    $("link-proof").value="";
  };
  bind("search",async()=>{
    await refresh();
    if(![...scope.options].some(o=>o.value==="all")) throw Error(tr("请先选择一个知识库。"));
    scope.value="all";view();choosePage("search");$("question").focus();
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
    if(!ids.length || !value("user")) throw Error(tr("请至少选择一个知识库并填写用户名。"));
    if($("link-existing").open&&!value("proof"))throw Error(tr("请输入已有身份的密钥。"));
    tell(tr("正在加入…"));
    const r=await request("enroll",{...connection(),ids,username:value("user"),proof:$("link-existing").open?value("proof"):""});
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
      target.append(row(s.name,(s.available===false?tr("目录不可用 · 已阻止访问"):s.write?tr("共享读写"):tr("共享只读"))+" · "+display(s.path),
        button(tr("停止共享"),run(async()=>{
          if(!await ask(tr("停止共享 ")+s.name,tr("此知识库的设备授权会失效，原始资料保留。"),tr("停止共享"))) return;
          await request("unshare",{workspace_id:s.workspace_id});
          await refresh();
          if(!sharing)showNetwork(await request("stop"));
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
  $("search-form").addEventListener("submit",event=>{
    if(!scope.value) return;
    event.preventDefault();event.stopImmediatePropagation();
    const num=++sequence;
    $("link-hits").replaceChildren();
    $("link-summary").textContent=tr("正在分别检索并合并引用…");
    void run(async()=>{
      const result=await request("search",{library:scope.value==="all"?null:scope.value,query:$("question").value});
      if (num!==sequence) return;
      const names=result.unavailable.map(id=>catalog.libraries.find(l=>l.id===id)?.name||tr("本机知识库"));
      $("link-summary").textContent=result.citations.length+tr(" 条结果")+(names.length?tr(" · 未能访问 ")+names.join("、"):"")+
        (Object.keys(result.warnings).length?tr(" · 部分知识库仅返回可用的检索结果"):"");
      for (const hit of result.citations) {
        const ref={library:hit.library,object_id:hit.object_id,file_version:hit.file_version};
        const row=node("article",undefined,"link-result");
        row.append(node("strong",hit.name+" · v"+hit.file_version+(hit.visibility==="private"?tr(" · 仅自己可见"):"")),
          node("p",hit.excerpt||hit.object_id),button(tr("核对原文"),run(async()=>{
            const r=await request("evidence",ref);
            if (await ask(hit.name+tr(" · 原文"),r.excerpt||r.text||tr("未提供摘录"),tr("复制引用"))) await clipboard(JSON.stringify(ref),tr("已复制带来源的引用。"));
          })));
        if(!hit.object_id.includes(":") && catalog.libraries.some(l=>l.id===hit.library&&l.write&&!l.personal)) {
          row.append(button(tr("提取共享记忆"),run(async()=>{
            const p=await request("proposal",ref);
            if(await ask(tr("向 ")+hit.name+tr(" 的成员共享以下摘录？"),p.quote,tr("确认发布"))) {
              await request("publish",{...ref,confirmed:p.digest});
              $("link-summary").textContent=tr("已保存共享记忆及原始引用。");
            }
          })));
        }
        $("link-hits").append(row);
      }
    })();
  },true);
  return run(refresh);
}

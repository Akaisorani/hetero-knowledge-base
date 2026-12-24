import { tr } from "./language.js";

export function bindCloudServer({ $, api, app, node, button, clipboard, confirmProject }) {
  const el = name => $("server-" + name);
  const panel = el("panel"), form = el("dialog");
  document.body.append(form);
  let server = "", current, editing, busy = false, enabled = false, timer, refreshPending = false;
  const call = (op, args = {}) => api.invoke("object_storage", {
    request: { action: "cloud_admin", op, server, ...args }
  });
  const show = (message, error = false) => {
    el("message").textContent = message;
    el("message").classList.toggle("error",error);
  };
  const localName = () => app.localLibraries?.find(item=>item.current)?.name ||
    app.settings.workspace?.split(/[\\/]/).pop() || "";
  const gib = bytes => (bytes/1073741824).toLocaleString(undefined,{maximumFractionDigits:2}) + " GiB";
  const size = bytes => bytes < 1048576 ? Math.ceil(bytes/1024)+" KiB" : bytes < 1073741824 ?
    (bytes/1048576).toFixed(1)+" MiB" : gib(bytes);
  function edit(space) {
    editing = space;
    el("heading").textContent = space ? tr("配置云端库") : tr("新建云端库");
    el("name").value = space?.name ?? localName();
    el("shared").checked = !!space?.shared;
    el("write").checked = !!space?.writable;
    form.showModal();
    el("name").select();
  }

  async function connect(s) {
    const workspace = app.settings.workspace;
    if (!current.credential) return show(tr("请先设置与服务器同桶、同地域的 OSS 连接。"),true);
    if (!workspace || app.busy || app.activeScan) return show(tr("请先选择本机库并等待索引完成。"),true);
    const note = tr("将本机库「@」的全部已索引原件、路径和索引历史发布到 @，并在桌面运行时自动同步后续更新。",localName(),current.bucket) +
      "\n"+ workspace + "\n\n" + tr("目标云端库「@」。现有授权成员会看到更新。请确认整库内容允许共享。",s.name);
    if (await confirmProject(tr("开启自动同步"),note) && app.settings.workspace===workspace) {
      enabled = true;
      await run("bind",{id:s.id,workspace,credential:current.credential,confirmed:true});
    }
  }
  function spaceRow(s) {
    const row=node("section",undefined,"server-row");
    const title=node("div",undefined,"server-line");
    title.append(node("strong",s.name),node("span",!s.shared?tr("未共享"):s.writable?tr("共享读写"):tr("共享只读"),s.shared?"server-state active":"server-state"));
    title.append(button(tr("配置"),()=>edit(s)),button(tr("删除"),async()=>{
      if (await confirmProject(tr("删除云端库"),tr("移除「@」并撤销该库授权。保留 OSS 对象、本机资料和历史归档。",s.name))) {
        await run("delete",{id:s.id,confirm:s.name});
      }
    },"text-button server-delete"));
    row.append(title);
    const b=s.sync;
    if (b) {
      const line = node("div",undefined,"server-line");
      const status = !b.auto ? tr("同步已暂停") : b.error ? tr("等待重试") :
        b.updated ? tr("自动同步已开启") : tr("等待首次同步");
      line.append(node("span",status,b.error?"error":"server-sync"),
        button(tr("立即同步"),()=>run("sync",{id:s.id})),
        button(b.auto?tr("暂停同步"):tr("恢复同步"),async()=>{
          if (!b.auto && !await confirmProject(tr("恢复同步"),b.path)) return;
          enabled=true;
          await run("toggle",{id:s.id,auto:!b.auto});
        }));
      row.append(line,node("div",b.path,"subtle"));
      if(b.error) row.append(node("div",b.error,"error"));
      if(b.updated) row.append(node("div",tr("上次同步 @ · 更新 @ 片 · 复用 @ 片 · 上传 @ 个对象",new Date(b.updated*1000).toLocaleString(),b.changed,b.reused,b.uploaded),"subtle"));
    } else if(!s.published) {
      const line=node("div",undefined,"server-line");
      line.append(node("span",tr("当前本机库 · @",localName()),"subtle"),
        button(tr("关联并自动同步"),()=>connect(s),"secondary"));
      row.append(line);
    } else row.append(node("span",tr("已发布 · 此设备未关联发布来源"),"subtle"));
    if(s.prefix) {
      const location = node("details");
      location.append(node("summary",tr("查看 OSS 目录")),node("code",s.prefix+"/"),
        button(tr("复制目录"),()=>clipboard(s.prefix+"/",tr("目录已复制。"))));
      row.append(location);
    }
    return row;
  }

  function render(info) {
    current=info;
    if(!info.servers?.length) {
      el("fields").hidden=true;
      show(tr("本机尚无云端管理员凭据。请先在受信任的管理电脑上运行部署脚本。"));
      el("retry").hidden=false;
      return;
    }
    server=info.server_id;
    const storage=info.storage;
    if (!storage) throw Error(tr("请先更新云端服务。"));
    el("picker").hidden=info.servers.length<2;
    el("picker").replaceChildren(...info.servers.map(id=>new Option(id,id,false,id===server)));
    el("fields").hidden=false;
    el("retry").hidden=true;
    el("title").textContent=tr("服务器 @",server);
    el("badge").textContent=tr("@ 个云端库",info.spaces.length);
    el("connection").textContent=info.bucket+" · "+info.region+" · "+
      (info.credential==="desktop"?tr("使用对象存储连接"):info.credential?tr("使用已保存的阿里云 OSS 凭据"):tr("尚未设置本机上传凭据"));
    el("spaces").replaceChildren(...info.spaces.map(spaceRow));
    if(!info.spaces.length) el("spaces").append(node("p",tr("新建云端库后，可关联当前本机知识库。"),"subtle"));
    el("count").textContent=String(info.devices.length);
    el("devices").replaceChildren(...info.devices.map(d=>{
      const name=info.spaces.find(s=>s.id===d.space)?.name || tr("个人库");
      const row=node("div",undefined,"link-row");
      row.append(node("span",d.username+" · "+name),node("code",d.id,"subtle"),
        button(tr("撤销"),async()=>{
          if(await confirmProject(tr("撤销授权"),d.username+" · "+name+"\n"+d.id)) await run("revoke",{id:d.id});
        }));
      return row;
    }));
    if(!info.devices.length) el("devices").append(node("p",tr("暂无设备授权。"),"subtle"));
    el("memory").value=storage.memory_mib/1024;
    el("cache").value=storage.cache_mib/1024;
    el("usage").textContent=tr("剩余 @",gib(storage.free_bytes));
    el("capacity").textContent=tr("待归档记忆 @ · 磁盘预留 @ · 上限为 0 时不保留对应的本地副本。",size(storage.local_bytes),gib(storage.reserve_bytes));
    const failed=info.spaces.some(s=>s.sync?.error);
    show(storage.archive_failed?tr("归档暂时失败。记忆已保留在服务器，将自动重试。"):failed?tr("部分知识库尚未同步，请查看库内提示。"):"",storage.archive_failed||failed);
  }
  async function run(op="list",args={}) {
    if(busy) {
      if(op==="list") refreshPending=true;
      return;
    }
    busy=true;
    el("fields").disabled=true;
    show(op==="bind"||op==="sync"?tr("正在核验原件并增量同步…"):tr("正在处理…"));
    try {
      const result=await call(op,args);
      if(op==="invite") {
        const invite=tr("服务器 ID ")+result.server_id+tr("\n加入码 ")+result.join_code+tr("\n网关地址 ")+result.gateway;
        try {
          if(await confirmProject(tr("复制邀请"),invite)) await clipboard(invite,tr("已复制，请通过安全渠道传递。"));
        } finally { $("project-confirm-note").textContent=""; }
        show("");
      } else render(op==="list"?result:await call("list"));
    } catch (err) {
      if(op==="bind"||op==="sync"||op==="toggle") {
        try { render(await call("list")); } catch { /* Keep the original failure visible. */ }
      }
      show(String(err),true);
      el("retry").hidden=false;
    } finally {
      finish();
    }
  }
  function finish() {
    busy=false;
    el("fields").disabled=false;
    if(refreshPending) {
      refreshPending=false;
      if(panel.open) void run();
    }
  }

  panel.ontoggle=()=>{ if(panel.open) { enabled=true; void run(); } };
  app.refreshServer=()=>{ if(panel.open) void run(); };
  el("refresh").onclick=el("retry").onclick=()=>run();
  el("picker").onchange=()=>{ server=el("picker").value;void run(); };
  el("new").onclick=()=>edit(null);
  el("cancel").onclick=()=>form.close();
  el("form").onsubmit=e=>{
    e.preventDefault();
    const args={name:el("name").value.trim(),shared:el("shared").checked,writable:el("write").checked};
    if(editing) args.id=editing.id;
    form.close();
    void run(editing?"configure":"create",args);
  };
  el("invite").onclick=()=>run("invite");
  el("rotate").onclick=async()=>{
    if (await confirmProject(tr("轮换加入码"),tr("旧码将失效，已有设备授权保留。"))) await run("invite",{rotate:true});
  };
  el("trim").onclick=()=>run("trim");
  el("save-limits").onclick=()=>{
    if(!["memory","cache"].every(k=>el(k).value && el(k).reportValidity())) return;
    void run("limits",{memory_mib:Number(el("memory").value)*1024,cache_mib:Number(el("cache").value)*1024});
  };
  el("oss").onclick=()=>{
    $("storage-panel").open=true;
    $("storage-panel").scrollIntoView({block:"start"});
  };
  async function tick(){
    if(!enabled||busy||app.busy||app.activeScan||app.largeWorker||app.enrichRunning||
        document.querySelector("dialog[open]")||panel.querySelector("input:focus")) return;
    busy=true;
    el("fields").disabled=true;
    try {
      const result=await call("tick");
      enabled=result.enabled;
      if(result.changed?.length) {
        if(panel.open && !refreshPending) render(await call("list"));
        else el("badge").textContent=tr("同步状态已更新");
      }
    } catch {
      if(panel.open) show(tr("后台同步暂不可用，将自动重试。"),true);
    } finally {
      finish();
    }
  }
  app.syncSoon=()=>{ clearTimeout(timer);timer=setTimeout(tick,5000); };
  app.syncSoon();
  setInterval(tick,45000);
}

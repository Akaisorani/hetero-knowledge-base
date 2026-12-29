import { tr } from "./language.js";

export function bindCenter({ $, node, button, request, choosePage, ask, secret, refresh, libraries }) {
  const el = key => $("center-"+key);
  const picker = el("picker"), fields = el("fields"), status = el("status");
  const gib = bytes => (bytes/1073741824).toLocaleString(undefined,{maximumFractionDigits:2})+" GiB";
  const states = {offline:"来源离线",live:"仅在线",paused:"暂停同步",syncing:"同步中",synced:"已同步",partial:"同步未完成，仅检索已校验的文件"};
  const call = (action, args) => request("center-management",{library:picker.value, request:{action,...args}});
  let busy = false, polling = false, epoch = 0, monitor = false;
  const size = bytes => {
    const unit = Math.min(3, Math.floor(Math.log(Math.max(bytes, 1))/Math.log(1024)));
    return (bytes/1024**unit).toLocaleString(undefined,{maximumFractionDigits:2})+" "+["B","KiB","MiB","GiB"][unit];
  };

  function renderProgress(out, library) {
    const p = library.progress;
    if (!p?.stage || library.sync==="off") return;
    const line=node("div",undefined,"replica-progress");
    const fields=[tr(p.stage)];
    if(Number.isInteger(p.total) && Number.isInteger(p.done)) {
      if(p.total>0) {
        const bar=node("progress");
        bar.max=p.total;
        bar.value=p.done;
        bar.setAttribute("aria-label",tr("@ 同步进度",library.name));
        line.append(bar);
      }
      fields.push(tr("已校验 @ / @ 个文件",p.done,p.total));
    }
    if(Number.isFinite(p.received)) fields.push(tr("本轮已接收 @",size(p.received)));
    if(p.blocked) fields.push(tr("@ 个文件待重试",p.blocked));
    line.append(node("span",fields.join(" · "),"subtle"));
    if(p.error) {
      const [reason,...file]=p.error.split(" · ");
      const error=[tr(reason),...file].join(" · ");
      const retry=p.retry_at && library.sync==="on" && !library.center_paused
        ? tr("计划重试 @",new Date(p.retry_at*1000).toLocaleTimeString()) : "";
      line.append(node("div",[tr("上次失败 @",error),retry].filter(Boolean).join(" · "),"replica-failure"));
    }
    out.append(line);
  }

  function renderSources(replicas) {
    const out=el("sources"), anchor=libraries().find(l=>l.id===picker.value);
    if (!anchor) return;
    const shared=libraries().filter(l=>l.center&&!l.federated&&!l.personal &&
      l.server_id===anchor.server_id && l.username===anchor.username);
    // Older centers and non-admin members still get a readable catalog.
    const managed=Array.isArray(replicas);
    const rows=managed ? replicas : libraries().filter(l=>l.federated && shared.some(a=>a.id===l.parent_id));
    out.replaceChildren();
    for(const l of shared) out.append(node("p",tr("中心共享库 · @",l.name)+" · "+tr(l.write?"读写":"只读")));
    out.append(node("strong",tr("成员共享的知识库（@）",rows.length)));
    if (!rows.length) out.append(node("p",tr("尚未发现成员共享库。"),"subtle"));
    for(const l of rows) {
      const row=node("div",undefined,"server-line");
      const details=[l.name,tr(states[l.status]),tr(l.write?"读写":"只读")];
      if(l.center_paused) details.push(tr("中心已暂停接收"));
      if(l.sync==="paused") details.push(tr("来源端已暂停同步"));
      if(l.updated) details.push(tr("上次同步 @",new Date(l.updated*1000).toLocaleString()));
      row.append(node("span",details.join(" · ")));
      if(managed && (l.sync==="on" || l.center_paused)) {
        const label=tr(l.center_paused?"恢复接收":"暂停接收");
        row.append(button(label,async()=>{
          if(busy) return;
          const hint=tr(l.center_paused?"仅恢复中心接收，是否同步和允许写入由来源端决定。":"暂停后保留已同步数据，来源在线时仍可联邦查询。");
          if(await ask(label,l.name+"\n"+hint) && picker.value===anchor.id) {
            await run("pause-replica",{workspace_id:l.workspace_id,paused:!l.center_paused});
          }
        }));
      }
      out.append(row);
      if(managed) renderProgress(out,l);
    }
  }

  function archiveFailure(data) {
    const error = data.archive_error;
    if (!error) return tr("归档失败，已保留本地原件，将自动重试。");
    const parts = [tr("本轮已归档 @ 个文件，失败 @ 个",data.archived,data.archive_failed)];
    if (error.file) parts.push(tr("首个失败文件摘要 @",error.file));
    if (error.stage) parts.push(tr(error.stage));
    if (error.method) parts.push(error.method+" HTTP "+error.status);
    parts.push(tr(error.reason));
    if (error.sqlite) parts.push(error.sqlite);
    if (error.errno) parts.push("errno "+error.errno);
    if (Number.isFinite(error.offset)) parts.push(tr("偏移 @ 字节",error.offset));
    if (error.bytes) parts.push(tr("加密块 @ 字节",error.bytes));
    if (data.draining) parts.push(tr("已保留本地原件，将自动重试。"));
    return parts.join(" · ");
  }

  function render(data) {
    monitor = Boolean(data.replica_dir);
    renderSources(data.replicas);
    fields.hidden = false;
    el("mode").textContent = data.connected ? tr("本地 + OSS") : tr("仅本地");
    el("directory").textContent = data.replica_dir ? tr("联邦副本目录 @",data.replica_dir) : "";
    el("directory").hidden = !data.replica_dir;
    el("usage").textContent = tr("本地 @ · 其中缓存 @ · 磁盘剩余 @ · 已归档 @ 个原件 · @ 个历史版本",
      gib(data.used), gib(data.cached), gib(data.free), data.cold, data.history);
    el("enabled").checked = data.connected && data.policy.enabled;
    el("enabled").disabled = !data.connected;
    el("capacity").value = data.policy.capacity_mib / 1024;
    el("cache").value = data.policy.cache_mib / 1024;
    for(const key of ["high","low"]) el(key).value = data.policy[key];
    status.textContent = !data.connected ? tr("可在中心服务器运行 kb-link storage --oss-config <文件> 接入 OSS。") :
      !data.policy.enabled ? tr("已暂停自动归档") :
      data.failed ? archiveFailure(data) :
      data.pinned ? tr("索引占用已达高水位，请增加预算或扩容。") :
      data.draining ? tr("正在归档") : data.checked ? tr("上次检查 @",new Date(data.checked*1000).toLocaleString()) : "";
    el("devices").replaceChildren();
    if (data.admin_user) el("devices").append(node("strong",tr("中心管理员 · @",data.admin_user)));
    for (const d of data.devices) {
      const row = node("div",undefined,"server-line");
      row.append(node("span",d.username+" · "+(d.workspace_id.startsWith("private:") ? tr("个人库") : d.workspace_id)+
        " · "+d.device_id.slice(0,8)+" · "+tr(d.admin?"管理员":d.write?"读写":"只读")));
      if (!(d.current ?? d.admin)) row.append(button(tr("撤销授权"), async()=>{
        if(await ask(tr("撤销授权"),d.username+" · "+d.workspace_id+" · "+d.device_id)) {
          await run("revoke",{device_id:d.device_id});
        }
      }));
      el("devices").append(row);
    }
  }

  async function run(action="status", args={}) {
    if (busy) return;
    epoch++;
    busy = fields.disabled = picker.disabled = true;
    status.textContent = tr("正在处理…");
    try {
      if (action==="status") {
        monitor=false;
        fields.hidden = true;
        el("sources").replaceChildren();
        await refresh();
        const previous = picker.value;
        picker.replaceChildren();
        const seen=new Set();
        for (const l of libraries().filter(l=>l.center&&!l.personal&&!l.federated)) {
          const label=l.username+" · "+l.server_id;
          if(seen.has(label)) continue;
          seen.add(label);
          picker.add(new Option(label,l.id,false,l.id===previous));
        }
        picker.hidden = !picker.length;
        if (!picker.value) {
          status.textContent = tr("请先通过「连接与共享」加入知识库中心。");
          return;
        }
        renderSources();
      }
      const data = await call(action,args);
      if(action==="join-code") {
        const server = libraries().find(l=>l.id===picker.value);
        await secret(tr("复制邀请"), tr("服务器 ID ")+(data.alias||server.server_id)+tr("\n加入码 ")+data.join_code);
        status.textContent="";
      } else render(data);
    } catch (e) {
      status.textContent = String(e)+(action==="status" ? tr(" · 管理操作需由服务器通过 kb-link storage --admin-user 指定管理员账号。") : "");
    } finally { busy = fields.disabled = picker.disabled = false; }
  }
  // Refresh the member list only. Never replace an administrator's in-progress
  // storage policy edits, or apply replies for a previously selected center.
  setInterval(async()=>{
    if(!monitor || busy || polling || document.hidden || !el("panel").open ||
       !el("panel").getClientRects().length || el("sources").contains(document.activeElement)) return;
    const current=epoch;
    polling=true;
    try {
      const data=await call("progress");
      if(current===epoch && !busy && el("panel").open) renderSources(data.replicas);
    } catch {
      if(current===epoch) {
        monitor=false;
        status.textContent=tr("同步进度刷新失败，请刷新状态。");
        renderSources();
      }
    } finally { polling=false; }
  },5000);
  el("links").onclick=()=>choosePage("remote");
  el("panel").ontoggle=()=>{ if(el("panel").open) void run(); };
  picker.onchange=el("refresh").onclick=()=>run();
  el("trim").onclick=()=>run("trim");
  el("invite").onclick=()=>run("join-code");
  el("save").onclick=()=>{
    if(!["capacity","cache","high","low"].every(k=>el(k).reportValidity())) return;
    const policy={capacity_mib:Number(el("capacity").value)*1024,cache_mib:Number(el("cache").value)*1024,
      high:Number(el("high").value),low:Number(el("low").value),enabled:el("enabled").disabled||el("enabled").checked};
    if(policy.high<=policy.low || policy.cache_mib>policy.capacity_mib) {
      status.textContent=tr("低水位必须小于高水位，缓存上限不能超过预算。");
      return;
    }
    void run("limits",{policy});
  };
}

import { tr } from "./language.js";
export function bindStorage({ $, api, app, node, button, clipboard, confirmProject }) {
  const field = name => $("cloud-" + name);
  let connection = "", active = "", loaded = "", busy = false, configured = false, dirty = false;
  function message(text, error = false) {
    field("message").textContent = text;
    field("message").classList.toggle("error", error);
  }
  function bytes(number) {
    const unit = Math.min(4, Math.floor(Math.log(Math.max(1, number)) / Math.log(1024)));
    return (number / (1024 ** unit)).toLocaleString("zh-CN",{maximumFractionDigits:1}) + " " + ["B","KiB","MiB","GiB","TiB"][unit];
  }
  function endpoint() {
    const oss = field("provider").value === "oss";
    field("endpoint").readOnly = oss;
    field("internal-label").hidden = !oss;
    if (oss) field("endpoint").value = "https://oss-" + field("region").value.trim() + (field("internal").checked ? "-internal" : "") + ".aliyuncs.com";
  }
  function controls() {
    field("fields").disabled = busy;
    field("operations").hidden = dirty || !configured;
    field("test").disabled = dirty || !configured;
    field("forget").hidden = !configured;
    field("search-form").hidden = !active;
    field("copy").hidden = !active;
  }
  const configKeys = ["provider","account","bucket","region","prefix","endpoint","cache"];
  function render(data, action) {
    configured = data.configured;
    connection = data.connection || "";
    if (["status","save","forget"].includes(action)) {
      dirty = false;
      field("form").reset();
      if (configured) {
        for (const key of configKeys) field(key).value = data.config[key];
        if (data.config.automatic) field("prefix").value="hkb-libraries";
        field("manual").open = data.config.provider==="s3";
        field("internal").checked = data.config.internal;
      }
      field("access").placeholder = data.access_hint || tr("请输入 AccessKey ID");
      field("secret").placeholder = configured ? tr("已保存，留空沿用") : tr("仅在本机保存");
      endpoint();
    }
    if (active !== data.state?.active || ["save","status","forget"].includes(action)) field("results").replaceChildren();
    active = data.state?.active || "";
    if (!configured) return;
    const u = data.usage, r = u.remote;
    field("stats").replaceChildren(...[
      r ? tr("云端 ") + (r.partial ? tr("至少 ") : "") + bytes(r.size) + " · " + r.count + tr(" 项（") + new Date(r.time).toLocaleString() + "）" : tr("云端 · 点击刷新统计当前前缀"),
      tr("本地缓存 ") + bytes(data.cache_bytes) + " / " + data.config.cache + " MiB",
      tr("累计上传 ") + bytes(u.upload) + tr(" · 下载 ") + bytes(u.download),
      tr("累计请求 ") + u.requests.toLocaleString() + tr(" 次")
    ].map(text => node("div", text)));
    field("history").replaceChildren(...data.state.history.map(id => new Option(id,id)));
    field("pin").value = active;
    field("current").textContent = active ? tr("当前版本 ") + active.slice(0,16) + tr("… · 切换只影响此知识库的云端读取和下次发布基线。") : tr("当前知识库尚未选择快照。可发布本地资料，或粘贴其他设备提供的快照摘要。");
    if (data.hits) {
      field("results").replaceChildren();
      const snapshot = active;
      for (const hit of data.hits) {
        const article = node("article");
        const proof = node("p","");
        article.append(node("strong",hit.name + " · v" + hit.version),node("p",hit.excerpt),
          button(tr("回读原文"),async () => {
            const result = await run("read",{snapshot,object_id:hit.id,version:hit.version});
            if (result) proof.textContent = result.evidence;
          }),proof);
        field("results").append(article);
      }
    }
  }
  async function run(action, params = {}) {
    if (busy) return;
    const workspace = app.settings.workspace;
    if (action !== "status" && workspace !== loaded) {
      await run("status");
      message(tr("知识库已经切换，请检查当前版本后重试。"), true);
      return;
    }
    busy = true;
    controls();
    message(action === "publish" ? tr("正在核验原件并发布，请保持应用打开…") : tr("正在处理…"));
    try {
      const invoke=()=>api.invoke("object_storage", {request:{action,workspace,connection,model_dir:app.settings.model || null,snapshot:active,...params}});
      const data = await (action==="publish" ? app.withBatchYield(invoke, null, false, tr("正在发布快照…")) : invoke());
      if (workspace !== app.settings.workspace) {
        loaded = "";
        message(tr("知识库已变化，请重新展开对象存储。"),true);
        return;
      }
      loaded = workspace;
      render(data, action);
      if (action==="save" || action==="forget") app.refreshServer?.();
      const p = data.published;
      message(({status:configured ? tr("已载入保存的连接，尚未访问云端。") : tr("尚未配置。"), save:tr("连接已保存到本机，可测试连接。"),forget:tr("已移除凭据。云端对象和本地缓存均保留。"),test:tr("连接成功，可列举指定前缀。"),usage:tr("云端用量已更新。"),clear_cache:tr("本地缓存已清理。"),select:tr("快照已切换。"),publish:p && (tr("发布完成，更新 ") + p.changed_shards + tr(" 片，复用 ") + p.unchanged_shards + tr(" 片，新上传 ") + p.uploaded + tr(" 个对象。")),search:tr("找到 ") + (data.hits?.length || 0) + tr(" 条证据。") + (data.approximate ? tr("本次仅查部分分片，取消智能选片可全搜。") : ""),read:tr("已核对原件摘要和引用版本。")})[action]);
      return data;
    } catch (err) {
      message(String(err), true);
    } finally {
      busy = false;
      controls();
    }
  }
  $("storage-panel").addEventListener("toggle", () => {
    if ($("storage-panel").open) void run("status");
    else field("access").value = field("secret").value = "";
  });
  field("form").addEventListener("input", e => {
    if (e.target === field("provider") && e.target.value === "s3") {
      field("region").value = "us-east-1";
      field("endpoint").value = "";
      field("endpoint").placeholder = "https://s3.example.com";
    }
    dirty = true;
    controls();
    endpoint();
    message(tr("配置已修改，保存后生效。更换目标需要重新填写密钥。"));
  });
  field("form").addEventListener("submit", async event => {
    event.preventDefault();
    const config = Object.fromEntries(configKeys.map(k => [k,field(k).value]));
    config.internal = field("internal").checked;
    const access = field("access").value, secret = field("secret").value;
    field("access").value = field("secret").value = "";
    await run("save",{config,access,secret});
  });
  field("hybrid").onchange = () => field("adaptive-label").hidden = !field("hybrid").checked;
  field("search-form").addEventListener("submit", event => {
    event.preventDefault();
    field("results").replaceChildren();
    void run("search",{query:field("query").value,hybrid:field("hybrid").checked,adaptive:field("hybrid").checked && field("adaptive").checked});
  });
  for (const id of ["test","usage"]) field(id).onclick = () => run(id);
  field("select").onclick = () => run("select",{snapshot:field("pin").value.trim()});
  field("copy").onclick = () => clipboard(active,tr("当前快照摘要已复制。"));
  field("clear").onclick = () => run("clear_cache");
  field("forget").onclick = async () => {
    if (await confirmProject(tr("移除连接"),tr("从本机删除保存的密钥。云端数据和本地缓存会保留。"))) await run("forget");
  };
  field("publish").onclick = async () => {
    const workspace = app.settings.workspace;
    if (await confirmProject(tr("确认发布"),tr("即将把整个知识库 ") + workspace + tr(" 的已索引原件、原始路径和索引历史发布到 ") + field("endpoint").value + " / " + field("bucket").value + " / " + field("prefix").value + tr("。范围包含全部来源，不受项目筛选限制。会产生存储与请求费用。请确认目标桶私有，内容允许共享。")) && workspace === app.settings.workspace)
      await run("publish",{confirmed:true});
  };
  app.resetCloud = () => {
    if (loaded !== app.settings.workspace) {
      field("results").replaceChildren();
      $("storage-panel").open = false;
    }
  };
}

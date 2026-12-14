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
        field("internal").checked = data.config.internal;
      }
      field("access").placeholder = data.access_hint || "请输入 AccessKey ID";
      field("secret").placeholder = configured ? "已保存，留空沿用" : "仅在本机保存";
      endpoint();
    }
    if (active !== data.state?.active || ["save","status","forget"].includes(action)) field("results").replaceChildren();
    active = data.state?.active || "";
    if (!configured) return;
    const u = data.usage, r = u.remote;
    field("stats").replaceChildren(...[
      r ? "云端 " + (r.partial ? "至少 " : "") + bytes(r.size) + " · " + r.count + " 项（" + new Date(r.time).toLocaleString() + "）" : "云端 · 点击刷新统计当前前缀",
      "本地缓存 " + bytes(data.cache_bytes) + " / " + data.config.cache + " MiB",
      "累计上传 " + bytes(u.upload) + " · 下载 " + bytes(u.download),
      "累计请求 " + u.requests.toLocaleString() + " 次"
    ].map(text => node("div", text)));
    field("history").replaceChildren(...data.state.history.map(id => new Option(id,id)));
    field("pin").value = active;
    field("current").textContent = active ? "当前版本 " + active.slice(0,16) + "… · 切换只影响此工作区的云端读取和下次发布基线。" : "当前工作区尚未选择快照。可发布本地资料，或粘贴其他设备提供的快照摘要。";
    if (data.hits) {
      field("results").replaceChildren();
      const snapshot = active;
      for (const hit of data.hits) {
        const article = node("article");
        const proof = node("p","");
        article.append(node("strong",hit.name + " · v" + hit.version),node("p",hit.excerpt),
          button("回读原文",async () => {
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
      message("工作区已经切换，请检查当前版本后重试。", true);
      return;
    }
    busy = true;
    controls();
    message(action === "publish" ? "正在核验原件并发布，请保持应用打开…" : "正在处理…");
    try {
      const data = await api.invoke("object_storage", {request:{action,workspace,connection,model_dir:app.settings.model || null,snapshot:active,...params}});
      if (workspace !== app.settings.workspace) {
        loaded = "";
        message("工作区已变化，请重新展开对象存储。",true);
        return;
      }
      loaded = workspace;
      render(data, action);
      const p = data.published;
      message(({status:configured ? "已载入保存的连接，尚未访问云端。" : "尚未配置。", save:"连接已保存到本机，可测试连接。",forget:"已移除凭据。云端对象和本地缓存均保留。",test:"连接成功，可列举指定前缀。",usage:"云端用量已更新。",clear_cache:"本地缓存已清理。",select:"快照已切换。",publish:p && ("发布完成，更新 " + p.changed_shards + " 片，复用 " + p.unchanged_shards + " 片，新上传 " + p.uploaded + " 个对象。"),search:"找到 " + (data.hits?.length || 0) + " 条证据。" + (data.approximate ? "本次仅查部分分片，取消智能选片可全搜。" : ""),read:"已核对原件摘要和引用版本。"})[action]);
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
    message("配置已修改，保存后生效。更换目标需要重新填写密钥。");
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
  field("copy").onclick = () => clipboard(active,"当前快照摘要已复制。");
  field("clear").onclick = () => run("clear_cache");
  field("forget").onclick = async () => {
    if (await confirmProject("移除连接","从本机删除保存的密钥。云端数据和本地缓存会保留。")) await run("forget");
  };
  field("publish").onclick = async () => {
    const workspace = app.settings.workspace;
    if (await confirmProject("确认发布","即将把整个工作区 " + workspace + " 的已索引原件、原始路径和索引历史发布到 " + field("endpoint").value + " / " + field("bucket").value + " / " + field("prefix").value + "。范围包含全部来源，不受项目筛选限制。会产生存储与请求费用。请确认目标桶私有，内容允许共享。") && workspace === app.settings.workspace)
      await run("publish",{confirmed:true});
  };
  app.resetCloud = () => {
    if (loaded !== app.settings.workspace) {
      field("results").replaceChildren();
      $("storage-panel").open = false;
    }
  };
}

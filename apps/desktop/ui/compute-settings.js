import { tr } from "./language.js";
// Device choice is saved by the desktop backend. The background resource mode
// belongs to local app preferences and has its own lifetime.
export async function bindComputeSettings({ $, app, api, storage, notify }) {
  let requestId = 0, deviceChoice;
  async function computeDevice(choice = null) {
    const select = $("compute-device"), hint = $("compute-hint");
    const request = ++requestId;
    select.disabled = true;
    try {
      const apply = () => api.invoke("compute_device", { choice });
      const state = await (choice === null ? apply() : app.withBatchYield(apply, null, false, tr("正在切换计算设备…")));
      if (request !== requestId) return;
      const gpu = state.selected;
      const opts = [new Option(tr("自动选择（索引用显卡，检索用 CPU）"), "auto"), new Option(tr("仅使用 CPU"), "cpu")];
      for (const card of state.cards) {
        const suffix = card.memory >= 1024 ? " · " + Math.round(card.memory/1024) + " GB" : "";
        opts.push(new Option("GPU " + card.index + " · " + card.name + suffix, card.key));
      }
      if (!opts.some(o=>o.value===state.choice)) opts.push(new Option(tr("上次选择的显卡不可用"),state.choice));
      select.replaceChildren(...opts);
      select.value = state.choice;
      deviceChoice = state.choice;
      if (choice !== null) app.prepared = null;
      const current = gpu ? (state.choice==="auto"
        ? tr("索引优先使用 GPU ") + gpu.index + " · " + gpu.name + tr("。检索使用 CPU，减少启动等待。")
        : tr("优先使用 GPU ") + gpu.index + " · " + gpu.name + tr("，不支持的运算由 CPU 处理。"))
        : state.choice==="cpu" ? tr("使用 CPU 运行本地模型。")
        : !state.installed ? tr("当前安装缺少显卡运行库，使用 CPU。")
        : tr("未找到可用的显卡，使用 CPU。");
      const fallback = state.fallback.length ? tr("最近一次运行时，") + state.fallback.join("、") + tr(" 已回退到 CPU。") : "";
      hint.textContent = current + fallback + tr(" 适用于本机 E5 和 SigLIP，下一次加载模型时生效，无需重建索引。");
    } catch(error) {
      select.value = deviceChoice || "auto";
      hint.textContent = String(error);
    } finally {
      if (request === requestId) select.disabled = false;
    }
  }

  async function resourceMode(mode) {
    const state = await api.invoke("resource_policy", {mode});
    const field = $("resource-mode");
    field.value = state.mode;
    app.settings.resourceMode=state.mode;
    $("resource-hint").textContent = ({
      eco:tr("降低后台占用，适合用电池或同时运行大型应用。"),
      balanced:tr("根据电脑负载自动调整，适合日常使用。"),
      performance:tr("加快批量索引，适合电脑空闲时使用。")
    })[state.mode] + tr(" 检索和回读原文始终优先。");
  }
  async function updateResourceStatus() {
    if (document.hidden || app.page!=="library") return;
    const info=await api.invoke("resource_policy",{mode:null});
    const jobs=!info.workers ? "" : info.foreground
      ? tr("正在为前台操作让出资源") : tr("正在后台处理，可继续检索已建立的索引");
    const delay={eco:tr("10 秒"),balanced:tr("1 分钟"),performance:tr("3 分钟")}[info.mode];
    const ready=[info.model_worker && tr("检索"),info.index_worker && tr("索引")].filter(Boolean).join("、");
    $("resource-status").textContent=[jobs,ready ? ready+tr("进程已就绪，空闲 ")+delay+tr(" 后自动释放") : ""].filter(Boolean).join(" · ");
    $("release-reader").hidden=!info.model_worker && !info.index_worker;
    $("release-reader").disabled=!!(info.foreground || info.workers);
  }
  await resourceMode(["eco","balanced","performance"].includes(app.settings.resourceMode) ? app.settings.resourceMode : "balanced");
  $("compute-device").onchange = event => void computeDevice(event.target.value);
  $("resource-mode").onchange=async event=>{
    event.target.disabled=true;
    try {
      await resourceMode(event.target.value);
      localStorage.setItem(storage, JSON.stringify(app.settings));
    } catch(error) {
      event.target.value=app.settings.resourceMode;
      notify(String(error),true);
    } finally {event.target.disabled=false;}
  };
  $("release-reader").onclick=async ()=>{
    try {
      await api.invoke("release_reader");
      app.prepared=null;
      await updateResourceStatus();
      $("resource-status").textContent=tr("模型缓存已释放，下次使用时会重新加载。");
    } catch(error) {notify(String(error),true);}
  };
  setInterval(()=>void updateResourceStatus().catch(()=>{}),1500);
  return computeDevice;
}

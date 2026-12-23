import { tr } from "./language.js";

const names = {
  e5: "E5 · 语义检索（必选）",
  vision: "SigLIP 2 · 视觉检索",
  speech: "Whisper · 语音转写",
};
const sizes = { e5: 487, vision: 412, speech: 64 };
const models = Object.keys(names);

export function progressText({stage, bytes, total}) {
  if (stage === "verify") return tr("正在校验模型文件…");
  if (stage !== "download" || !(total > 0)) return tr("正在检查本地缓存并连接下载源…");
  const mb = size => (size / 1e6).toFixed(1);
  return tr("已下载 @ / @ MB（@%）", mb(bytes), mb(total), Math.floor(bytes * 100 / total));
}

export async function bindLocalModels({app, api, $, node}) {
  const enabled = { e5: true, speech: true, vision: true, ...app.defaults.local_models };
  const rows = {}, active = new Map(), pending = new Map(), ready = {}, errors = {};
  const panels = document.querySelectorAll(".model-transfers");
  for (const model of models) {
    const row = node("div"), label = node("label", undefined, "check");
    const check = node("input"), install = node("button", undefined, "secondary");
    const status = node("small"), bar = node("progress");
    check.type = "checkbox";
    check.id = "enable-" + model;
    install.type = "button";
    install.id = "install-" + model;
    label.append(check, tr(names[model]));
    bar.setAttribute("aria-label", tr(names[model]));
    row.append(label, install, status, bar);
    $("local-model-list").append(row);
    rows[model] = {check, install, status, bar};
    install.onclick = () => configure(model, true);
    check.onchange = () => configure(model, check.checked);
  }
  function meter(bar, update) {
    bar.hidden = !update;
    if (update?.stage === "download" && update.total > 0) {
      bar.max = update.total;
      bar.value = update.bytes;
    } else bar.removeAttribute("value");
  }
  function render() {
    for (const model of models) {
      const {check, install, status, bar} = rows[model];
      const update = active.get(model);
      check.checked = enabled[model];
      check.disabled = model === "e5" || !!update || pending.has(model);
      install.disabled = !!update || pending.has(model);
      install.textContent = !enabled[model] ? tr("下载并启用") :
        ready[model] ? tr("重新校验") : tr("检查并下载");
      status.textContent = update ? progressText(update) : errors[model] ||
        (ready[model] ? tr("模型已就绪") : ready[model] === false ? tr("需要下载或修复，约 @ MB", sizes[model]) :
          tr("模型大小约 @ MB", sizes[model]));
      meter(bar, update);
    }
    for (const panel of panels) {
      panel.hidden = !active.size;
      panel.replaceChildren();
      for (const [model, update] of active) {
        const bar = node("progress");
        bar.setAttribute("aria-label", tr(names[model]));
        meter(bar, update);
        panel.append(node("div", tr(names[model]) + " · " + progressText(update)), bar);
      }
    }
  }
  function finish(model, error) {
    active.delete(model);
    ready[model] = !error;
    errors[model] = error ? String(error) : "";
    render();
  }
  await window.__TAURI__.event.listen("model-progress", ({payload}) => {
    const model = payload?.model;
    if (!models.includes(model)) return;
    if (payload.stage === "ready") return finish(model);
    if (payload.stage === "failed") return finish(model, tr("下载失败，请检查网络后重试。"));
    active.set(model, payload);
    render();
  });
  function prepare(model, force = false) {
    if (pending.has(model)) return pending.get(model);
    if (!force && ready[model]) return Promise.resolve();
    const directory = model === "e5" ? app.settings.model || null : null;
    active.set(model, {stage: "prepare"});
    const work = api.invoke("prepare_local_model", {model, directory})
      .then(result => { finish(model); return result; })
      .catch(error => { finish(model, error); throw error; })
      .finally(() => { pending.delete(model); render(); });
    pending.set(model, work);
    render();
    return work;
  }
  async function configure(model, value) {
    const speech = model === "speech" ? $("speech-status") : null;
    if (speech) speech.textContent = value ? tr("正在校验本地模型文件，首次需要下载。") : "";
    try {
      if (value) await prepare(model, true);
      if (enabled[model] !== value) {
        await api.invoke("set_local_model_enabled", {model, enabled: value});
        enabled[model] = value;
      }
      if (value && speech) speech.textContent = tr("本地转写可用。扫描录音或无字幕视频即可建立文字索引。");
      if (value && model === "vision") app.scheduleVision?.(app.settings.workspace);
    } catch (error) {
      errors[model] = String(error);
      if (speech) speech.textContent = String(error);
    }
    render();
  }
  async function refresh() {
    try {
      const result = await api.invoke("prepare_local_model", {model: "status", directory: null});
      for (const model of models) {
        if (!active.has(model) && !(model === "e5" && app.settings.model)) ready[model] = result[model];
      }
      render();
    } catch (error) {
      for (const model of models) errors[model] ||= String(error);
      render();
    }
  }
  $("speech-prepare").onclick = () => configure("speech", true);
  render();
  function interrupted(model, error) {
    if (active.has(model) && !pending.has(model)) finish(model, error);
  }
  return { enabled: model => enabled[model], prepare, refresh, interrupted };
}

import { english } from "./english.js";

const key = "hetero-kb.ui.language";
const language = globalThis.localStorage?.getItem(key) === "en" ? "en" : "zh-CN";

// Only UI strings pass through this function. Never translate search hits,
// filenames, library names, SQL, model responses or interpolated values.
export function tr(source, ...params) {
  const pattern = language === "en" && Object.hasOwn(english, source) ? english[source] : source;
  if (!params.length) return pattern;
  let next = 0;
  return pattern.replace(/@(\d+)?/g, (_, index) => String(params[index ? Number(index)-1 : next++]));
}

export function initLanguage(app) {
  document.documentElement.lang = language;
  // Run exactly once on the static document, before attaching user data.
  if (language === "en") {
    const nodes = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (nodes.nextNode()) {
      const node = nodes.currentNode;
      const key = node.data.trim();
      if (key && Object.hasOwn(english,key)) node.data = node.data.replace(key, () => tr(key));
    }
    for (const attr of ["title","placeholder","aria-label"]) {
      for (const el of document.querySelectorAll("["+attr+"]")) {
        el.setAttribute(attr, tr(el.getAttribute(attr)));
      }
    }
  }
  const picker = document.getElementById("language");
  const status = document.getElementById("language-status");
  picker.value = language;
  picker.onchange = async () => {
    if (app.busy || app.activeScan || app.batchHolds || app.reading || app.enrichRunning) {
      picker.value = language;
      status.textContent = language === "en" ? "Wait for the running task or pause the scan first." : "请等当前任务完成或先暂停扫描。";
      return;
    }
    try {
      await app.withBatchYield(()=>{
        localStorage.setItem(key, picker.value);
        location.reload();
      },null,true,tr("正在切换语言…"));
    } catch(error) { picker.value=language; status.textContent=String(error); }
  };
}

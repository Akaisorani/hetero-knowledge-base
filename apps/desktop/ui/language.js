import { english } from "./english.js";

const key = "hetero-kb.ui.language";
const language = globalThis.localStorage?.getItem(key) === "en" ? "en" : "zh-CN";

const errorHints = [
  [/nonempty directory without a knowledge workspace marker/i, "这个目录已有文件，但不是 HKB 知识库。请选择空目录或已有知识库。要导入原件，请在「数据源」添加目录。"],
  [/workspace and source directory must not overlap/i, "知识库与原件目录不能相同，也不能互相包含。请把知识库存放在原件目录之外。"],
  [/cannot create a workspace inside another workspace/i, "不能在已有知识库内新建知识库。请选择独立的空目录。"],
  [/workspace path must be absolute|invalid workspace path|no existing workspace ancestor/i, "请填写完整的知识库路径，并确认磁盘可用。"],
  [/workspace path is not a directory|not a directory|os error 267\b/i, "请选择文件夹，不要选择文件。"],
  [/unrecognized workspace format|workspace marker must not be a link|catalog must be an ordinary workspace file|workspace catalog is missing/i, "知识库标记或目录数据库异常。请核对知识库根目录，必要时从备份恢复。"],
  [/access is denied|permission denied|os error 5\b/i, "访问被拒绝，请检查目录权限。"],
  [/no space left|disk full|os error 112\b/i, "磁盘空间不足，请释放空间后重试。"],
  [/another indexing\/repair process is using this workspace/i, "其他进程正在索引或修复此知识库，请稍后重试。"],
  [/connection refused|timed out|timeout/i, "连接失败或超时，请检查网络和服务器状态。"],
];

export function bilingualError(error, fallback = "") {
  const text = String(error).replace(/^Error:\s*/i, "");
  if (text.includes(" / ") && /[\u4e00-\u9fff]/.test(text)) return text;
  const hint = errorHints.find(([pattern]) => pattern.test(text))?.[1];
  if (hint) return hint + " / " + text;
  if (Object.hasOwn(english, text)) return text + " / " + english[text];
  const zh = Object.keys(english).find(k => english[k] === text);
  if (zh) return zh + " / " + text;
  return fallback && !/[\u4e00-\u9fff]/.test(text) ? fallback + " / " + text : text;
}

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

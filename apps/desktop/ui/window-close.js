import { tr } from "./language.js";

const key = "hetero-kb.ui.close-action";

export function bindWindowClose($, notify) {
  const main = window.__TAURI__.window.getCurrentWindow();
  const picker = $("close-action");
  const dialog = $("close-dialog");
  const remember = $("close-remember");
  const saved = localStorage.getItem(key);
  picker.value = saved === "exit" || saved === "tray" ? saved : "ask";
  function save(action) {
    localStorage.setItem(key, action);
    picker.value = action;
  }
  picker.onchange = () => save(picker.value);

  let pending = false;
  async function apply(action, persist) {
    if (pending || (action !== "tray" && action !== "exit")) return;
    pending = true;
    try {
      if (action === "tray") {
        await window.__TAURI__.core.invoke("minimize_to_tray", { english: document.documentElement.lang === "en" });
        if (persist) save(action);
      } else {
        if (persist) save(action);
        await main.destroy();
      }
    } catch (error) {
      // An unavailable tray must not prevent the user from exiting.
      if (picker.value === action) save("ask");
      notify(action === "tray" ? tr("无法最小化到系统托盘。") : String(error), true);
    } finally {
      pending = false;
    }
  }
  dialog.onclose = () => apply(dialog.returnValue, remember.checked);
  return main.onCloseRequested(event => {
    event.preventDefault();
    if (pending || dialog.open) return;
    if (picker.value !== "ask") return apply(picker.value, false);
    remember.checked = false;
    dialog.returnValue = "cancel";
    dialog.showModal();
  });
}

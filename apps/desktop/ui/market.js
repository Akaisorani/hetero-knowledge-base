import { tr } from "./language.js";
// Releases come from the host as validated SemVer. Build metadata has no precedence.
function compareRelease(left, right) {
  const parts = (v) => v.split("+")[0].replace("-", ".").split(".");
  const a = parts(left), b = parts(right);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i], y = b[i];
    if (x === y) continue;
    if (!x || !y) return (x ? 1 : -1) * (i === 3 ? -1 : 1);
    const nx = /^\d+$/.test(x), ny = /^\d+$/.test(y);
    if (nx !== ny) return nx ? -1 : 1;
    if (nx && x.length !== y.length) return x.length - y.length;
    return x < y ? -1 : 1;
  }
  return 0;
}

export function bindMarket({ perform, task, afterPreviousTask, locateCatalog, notify, resetProvider }) {
  const get = (id) => document.getElementById(id);
  const call = async (operation) => {
    try {
      return await perform({ action: "market", operation });
    } catch (error) {
      if (/plugin market (HTTP|returned HTML|redirects)|expected catalog JSON/.test(String(error)))
        status.textContent = tr("请使用原始文件链接，并检查插件目录和附件的读取权限。");
      throw error;
    }
  };
  const status = get("market-status");
  const catalog = get("market-catalog");
  const query = get("market-query");
  const storeKey = "hetero-kb.plugin-catalog";
  catalog.value = localStorage.getItem(storeKey) || "";

  function control(text, handler) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "secondary";
    button.textContent = text;
    button.addEventListener("click", handler);
    return button;
  }

  function row(title, detail, buttons) {
    const article = document.createElement("article");
    article.className = "market-row";
    const heading = document.createElement("strong");
    heading.textContent = title;
    const explanation = document.createElement("p");
    explanation.className = "subtle";
    explanation.textContent = detail;
    const actions = document.createElement("div");
    actions.className = "actions";
    actions.append(...buttons);
    article.append(heading, explanation, actions);
    return article;
  }

  function empty(text) {
    const message = document.createElement("p");
    message.className = "empty";
    message.textContent = text;
    return message;
  }

  let current = {};
  let search;
  function showResults() {
    if (!search) return;
    const { selected, results } = search;
    const rows = results.map((result) => {
      const { id, release, sha256 } = result;
      const state = current[id];
      const active = state?.active;
      const conflict = state?.versions[release]?.source.sha256 !== undefined &&
        state.versions[release].source.sha256 !== sha256;
      const newer = active && compareRelease(release, active) > 0;
      const detail = [result.repository, result.platform];
      if (conflict) detail.push(tr("同版本摘要冲突，请联系发布者。"));
      else if (newer) detail.push(tr("已安装 @，可更新至 @", active, release));
      else if (active === release) detail.push(tr("已安装 @", active));
      const buttons = [];
      if (!conflict && active !== release) {
        const label = !active ? tr("安装 ") + release : newer ? tr("更新至 @", release) : tr("切换至 @", release);
        buttons.push(control(label, () => change(tr("正在下载并校验插件…"),
          { kind: "install", catalog: selected, id, version: release, digest: sha256 },
          tr("安装完成。"))));
      }
      return row(result.name + " · " + release, detail.join(" · "), buttons);
    });
    get("market-results").replaceChildren(...(rows.length ? rows : [empty(tr("没有找到兼容插件。"))]));
  }

  function installed(registry) {
    current = registry;
    showResults();
    const rows = Object.entries(registry).map(([id, state]) => {
      const active = state.versions[state.active]?.source;
      const enabled = state.enabled;
      const toggle = control(enabled ? tr("已启用") : tr("已停用"), () =>
        change(tr("正在更新插件状态…"), { kind: "set_enabled", id, enabled: !enabled },
          enabled ? tr("插件已停用。") : tr("插件已启用。")));
      toggle.className = "plugin-switch";
      toggle.setAttribute("role", "switch");
      toggle.setAttribute("aria-label", tr("启用插件 @", active?.name || id));
      toggle.setAttribute("aria-checked", String(enabled));
      const buttons = [toggle];
      if (state.previous) buttons.push(control(tr("回滚至 ") + state.previous,
        () => change(tr("正在回滚…"), { kind: "rollback", id }, tr("已切回上一版本。"))));
      buttons.push(control(tr("卸载插件"), () => {
        const dialog = get("market-remove");
        get("market-remove-text").textContent = tr("卸载 @ 的所有版本？插件保存的账号请先在 LLM 配置中退出。",id);
        dialog.returnValue = "";
        dialog.onclose = () => {
          if (dialog.returnValue === "remove")
            change(tr("正在卸载…"), {kind:"uninstall",id},tr("插件已卸载。"));
        };
        dialog.showModal();
      }));
      const model = state.versions[state.active]?.model_auth_protocol === 1;
      return row((model ? tr("模型认证") + " · " + active.name + " · " : "") + id + " · " + state.active,
        (active?.repository || "") +
        (active ? " · SHA-256 " + active.sha256 : ""), buttons);
    });
    get("market-installed").replaceChildren(...(rows.length ? rows : [empty(tr("尚未安装插件。"))]));
  }

  function change(label, operation, confirmation) {
    task(label, async () => {
      await resetProvider?.(operation);
      // Retry only when the desktop rejected the request before starting a worker.
      const result = await afterPreviousTask(() => call(operation));
      installed(await afterPreviousTask(() => call({ kind: "list" })));
      status.textContent = result.enabled === false && operation.kind.startsWith("install")
        ? tr("安装完成，插件仍为停用状态。") : confirmation;
      notify("");
    });
  }

  get("market-local").addEventListener("click", async () => {
    try {
      const path = await locateCatalog();
      if (path) change(tr("正在校验本机插件…"), {kind:"install_local",path},
        tr("安装完成。"));
    } catch (error) { notify(String(error), true); }
  });

  function clearSearch() {
    search = undefined;
    get("market-results").replaceChildren();
    status.textContent = "";
  }
  catalog.addEventListener("input", clearSearch);
  get("market-choose").addEventListener("click", async () => {
    try {
      const selected = await locateCatalog();
      if (selected) { clearSearch(); catalog.value = selected; }
    } catch (error) {
      notify(String(error), true);
    }
  });

  get("market-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const selected = catalog.value.trim();
    if (!selected) return;
    task(tr("正在搜索插件目录…"), async () => {
      clearSearch();
      const results = await call({ kind: "search", catalog: selected, query: query.value.trim() });
      localStorage.setItem(storeKey, selected);
      results.sort((a, b) => a.id.localeCompare(b.id) || compareRelease(b.release, a.release));
      search = { selected, results };
      showResults();
      status.textContent = tr("找到 ") + results.length + tr(" 个可安装版本。");
      notify("");
    });
  });

  return async () => {
    try {
      installed(await afterPreviousTask(() => call({ kind: "list" })));
    } catch (error) {
      status.textContent = String(error);
    }
  };
}

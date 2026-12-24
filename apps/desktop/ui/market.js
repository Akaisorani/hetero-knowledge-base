import { tr } from "./language.js";
export function bindMarket({ perform, task, afterPreviousTask, workspace, locateCatalog, notify, pathKey, resetProvider }) {
  const get = (id) => document.getElementById(id);
  const call = (operation) => perform({ action: "market", operation });
  const status = get("market-status");
  const catalog = get("market-catalog");
  const trust = get("market-trust");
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

  function installed(registry) {
    const rows = Object.entries(registry).map(([id, state]) => {
      const active = state.versions[state.active]?.source;
      const grant = Object.entries(state.grants).find(([directory]) => pathKey(directory) === pathKey(workspace()))?.[1];
      const granted = grant?.includes(active?.sha256);
      const buttons = [
        control(granted ? tr("撤销当前知识库授权") : tr("授权当前知识库"), () => {
          if (!granted && !trust.checked) {
            status.textContent = tr("请先确认信任该发布者，再授权插件运行。");
            return;
          }
          change(granted ? tr("正在撤销授权…") : tr("正在授权…"),
            { kind: granted ? "revoke" : "authorize", id, workspace: workspace(), ...(granted ? {} : { trusted: true }) },
            granted ? tr("已撤销知识库授权。") : tr("当前版本已获得知识库授权。"));
        }),
      ];
      if (state.previous) buttons.push(control(tr("回滚至 ") + state.previous,
        () => change(tr("正在回滚…"), { kind: "rollback", id }, tr("已切回上一版本。"))));
      buttons.push(control(tr("卸载插件"), () => {
        const dialog = get("market-remove");
        get("market-remove-text").textContent = tr("卸载 @ 的所有版本和授权？插件保存的账号请先在 LLM 配置中退出。",id);
        dialog.returnValue = "";
        dialog.onclose = () => {
          if (dialog.returnValue === "remove")
            change(tr("正在卸载…"), {kind:"uninstall",id},tr("插件已卸载。"));
        };
        dialog.showModal();
      }));
      const model = state.versions[state.active]?.model_auth_protocol === 1;
      return row((model ? tr("模型认证") + " · " + active.name + " · " : "") + id + " · " + state.active,
        (active?.repository || "") + " · " + (granted ? tr("当前知识库已授权") : tr("等待知识库授权")) +
        (active ? " · SHA-256 " + active.sha256 : ""), buttons);
    });
    get("market-workspace").textContent = workspace();
    get("market-installed").replaceChildren(...(rows.length ? rows : [empty(tr("尚未安装插件。"))]));
  }

  function change(label, operation, confirmation) {
    task(label, async () => {
      await resetProvider?.(operation);
      // Retry only when the desktop rejected the request before starting a worker.
      await afterPreviousTask(() => call(operation));
      trust.checked = false;
      installed(await afterPreviousTask(() => call({ kind: "list" })));
      status.textContent = confirmation;
      notify("");
    });
  }

  get("market-local").addEventListener("click", async () => {
    try {
      const path = await locateCatalog();
      if (path) change(tr("正在校验本机插件…"), {kind:"install_local",path},
        tr("安装完成。请检查发布者并为当前知识库授权。"));
    } catch (error) { notify(String(error), true); }
  });

  get("market-choose").addEventListener("click", async () => {
    try {
      const selected = await locateCatalog();
      if (selected) catalog.value = selected;
    } catch (error) {
      notify(String(error), true);
    }
  });

  get("market-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const selected = catalog.value.trim();
    if (!selected) return;
    task(tr("正在搜索插件目录…"), async () => {
      const results = await call({ kind: "search", catalog: selected, query: query.value.trim() });
      localStorage.setItem(storeKey, selected);
      const rows = results.map((result) => row(result.name + " · " + result.release,
        result.repository + " · " + result.platform,
        [control(tr("安装 ") + result.release, () => change(tr("正在下载并校验插件…"),
          { kind: "install", catalog: selected, id: result.id, version: result.release, digest: result.sha256 },
          tr("安装完成。请检查发布者并为当前知识库授权。")))]));
      get("market-results").replaceChildren(...(rows.length ? rows : [empty(tr("没有找到兼容插件。"))]));
      status.textContent = tr("找到 ") + results.length + tr(" 个可安装版本。");
      notify("");
    });
  });

  return async () => {
    try {
      trust.checked = false;
      installed(await afterPreviousTask(() => call({ kind: "list" })));
    } catch (error) {
      status.textContent = String(error);
    }
  };
}

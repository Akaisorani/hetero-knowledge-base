export function bindMarket({ perform, task, afterPreviousTask, workspace, locateCatalog, notify, pathKey }) {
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
        control(granted ? "撤销当前工作区授权" : "授权当前工作区", () => {
          if (!granted && !trust.checked) {
            status.textContent = "请先确认信任该发布者，再授权插件运行。";
            return;
          }
          change(granted ? "正在撤销授权…" : "正在授权…",
            { kind: granted ? "revoke" : "authorize", id, workspace: workspace(), ...(granted ? {} : { trusted: true }) },
            granted ? "已撤销工作区授权。" : "当前版本已获得工作区授权。");
        }),
      ];
      if (state.previous) buttons.push(control("回滚至 " + state.previous,
        () => change("正在回滚…", { kind: "rollback", id }, "已切回上一版本。")));
      return row(id + " · " + state.active,
        (active?.repository || "") + " · " + (granted ? "当前工作区已授权" : "等待工作区授权"), buttons);
    });
    get("market-workspace").textContent = workspace();
    get("market-installed").replaceChildren(...(rows.length ? rows : [empty("尚未安装插件。")]));
  }

  function change(label, operation, confirmation) {
    task(label, async () => {
      await call(operation);
      trust.checked = false;
      installed(await call({ kind: "list" }));
      status.textContent = confirmation;
      notify("");
    });
  }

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
    task("正在搜索插件目录…", async () => {
      const results = await call({ kind: "search", catalog: selected, query: query.value.trim() });
      localStorage.setItem(storeKey, selected);
      const rows = results.map((result) => row(result.name + " · " + result.release,
        result.repository + " · " + result.platform,
        [control("安装 " + result.release, () => change("正在下载并校验插件…",
          { kind: "install", catalog: selected, id: result.id, version: result.release, digest: result.sha256 },
          "安装完成。请检查发布者并为当前工作区授权。"))]));
      get("market-results").replaceChildren(...(rows.length ? rows : [empty("没有找到兼容插件。")]));
      status.textContent = "找到 " + results.length + " 个可安装版本。";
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

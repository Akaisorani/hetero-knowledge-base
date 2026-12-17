import { tr } from "./language.js";
// Keep plan navigation local to the view. Only operator statistics depend on the current result.
export function bindQueryPlan({ $, node, button, hideEmpty, clipboard, metricsFor }) {
  const planRoot = $("tree");
  const state = {plan: null, folded: new Set(), selected: null};

  function engineTag(name, action) {
    const tag = action ? button(name, action, "engine") : node("span", name, "engine");
    tag.dataset.engine = name;
    return tag;
  }
  function traverse(root, visit, ancestors = []) {
    visit(root, ancestors);
    for (const child of root.children) traverse(child, visit, [...ancestors, root.id]);
  }
  function findNode(id) {
    let found;
    if (state.plan) traverse(state.plan.root, (item) => { if (item.id === id) found = item; });
    return found;
  }
  function focusEngine(engine) {
    let target;
    traverse(state.plan.root, (item, ancestors) => {
      if (!target && item.engines.includes(engine)) target = { item, ancestors };
    });
    if (!target) return;
    target.ancestors.forEach((id) => state.folded.delete(id));
    state.selected = target.item.id;
    renderTree();
    const selected = planRoot.querySelector(".node-row.selected .node-select");
    if (selected) {
      selected.focus({ preventScroll: true });
      const viewport = planRoot.getBoundingClientRect();
      const targetBox = selected.getBoundingClientRect();
      planRoot.scrollBy({
        top: targetBox.bottom > viewport.bottom - 10 ? targetBox.bottom - viewport.bottom + 12 :
          Math.min(0, targetBox.top - viewport.top - 10),
        left: targetBox.right > viewport.right - 10 ? targetBox.right - viewport.right + 12 :
          Math.min(0, targetBox.left - viewport.left - 10),
      });
    }
  }
  function renderInspector(item) {
    const inspector = $("inspector");
    if (!item) {
      inspector.replaceChildren(node("div", tr("算子详情"), "caption"), node("p", tr("选择计划节点"), "empty"));
      return;
    }
    const engines = node("div", undefined, "engines");
    item.engines.forEach((engine) => engines.append(engineTag(engine)));
    const schema = node("ul", undefined, "columns");
    for (const column of item.columns) {
      const row = node("li");
      row.append(node("strong", column.name), node("span", column.data_type + (column.nullable ? " · NULL" : "")));
      schema.append(row);
    }
    const stats = metricsFor(item.id);
    const metrics = node("dl", undefined, "operator-metrics");
    if (stats && stats.operator === item.operator && stats.detail === item.detail) {
      metrics.dataset.nodeId = item.id;
      for (const [key, label] of [["batches", tr("输出批次数")], ["input_rows", tr("输入行数")], ["parameter_sets", tr("参数组数")], ["output_rows", tr("输出行数")]]) {
        if (stats[key] == null) continue;
        metrics.append(node("dt", label));
        const value = node("dd", String(stats[key]));
        value.dataset.counter = key;
        metrics.append(value);
      }
    }
    inspector.replaceChildren(
      node("div", tr("算子详情"), "caption"),
      node("h3", item.operator),
      engines,
      node("div", tr("节点 @ · @ 个分区 · @ 个输入", item.id, item.partitions, item.children.length), "subtle"),
      node("div", tr("执行参数与输入来源"), "detail-label"),
      node("pre", item.detail, "detail-box"),
      ...(metrics.childElementCount ? [node("div", tr("本次执行统计"), "detail-label"), metrics] : []),
      node("div", tr("输出字段（@）", item.columns.length), "detail-label"),
      schema,
    );
  }
  function renderTree() {
    $("expand").disabled = !state.plan;
    $("collapse").disabled = !state.plan;
    $("copy-explain").disabled = !state.plan;
    const summary = $("plan-summary");
    if (!state.plan) {
      summary.textContent = tr("尚未生成");
      hideEmpty(planRoot, tr("点击「生成计划」查看执行路径。"));
      $("engines").replaceChildren();
      $("explain-text").textContent = "";
      renderInspector();
      return;
    }
    const engineNames = new Set();
    traverse(state.plan.root, (item) => item.engines.forEach((engine) => engineNames.add(engine)));
    summary.textContent = tr("@ 个算子 · @ 个引擎", state.plan.node_count, engineNames.size);
    $("engines").replaceChildren(...Array.from(engineNames).map((engine) => engineTag(engine, () => focusEngine(engine))));
    $("explain-text").textContent = state.plan[$("raw-kind").value];
    const tree = node("ul", undefined, "tree");
    const selected = findNode(state.selected);
    const branch = (item) => {
      const li = node("li", undefined, "branch");
      const row = node("div", undefined, "node-row" + (item.id === state.selected ? " selected" : ""));
      const isOpen = !state.folded.has(item.id);
      const childrenId = `children-${item.id.replaceAll(".", "-")}`;
      if (item.children.length) {
        const toggle = button(isOpen ? "▾" : "▸", () => {
          if (isOpen) state.folded.add(item.id);
          else state.folded.delete(item.id);
          renderTree();
          document.getElementById(`toggle-${childrenId}`)?.focus();
        }, "node-toggle");
        toggle.id = `toggle-${childrenId}`;
        toggle.setAttribute("aria-expanded", String(isOpen));
        toggle.setAttribute("aria-label", `${isOpen ? tr("折叠") : tr("展开")} ${item.operator}`);
        toggle.setAttribute("aria-controls", childrenId);
        row.append(toggle);
      } else {
        row.append(node("span", "", "node-spacer"));
      }
      const select = button("", () => {
        // Selection only changes the inspector and two rows. Keep focus and scroll
        // position, even in a large expanded plan.
        const previous = planRoot.querySelector(".node-row.selected");
        previous?.classList.remove("selected");
        previous?.querySelector(".node-select")?.setAttribute("aria-pressed","false");
        state.selected = item.id;
        row.classList.add("selected");
        select.setAttribute("aria-pressed","true");
        renderInspector(item);
      }, "node-select");
      select.id = `select-${childrenId}`;
      select.setAttribute("aria-pressed", String(item.id === state.selected));
      select.append(node("strong", item.operator));
      item.engines.forEach((engine) => select.append(engineTag(engine)));
      row.append(select);
      li.append(row);
      if (item.children.length) {
        const children = node("ul");
        children.id = childrenId;
        children.hidden = !isOpen;
        if (isOpen) children.append(...item.children.map(branch));
        li.append(children);
      }
      return li;
    };
    tree.append(branch(state.plan.root));
    planRoot.replaceChildren(tree);
    renderInspector(selected);
  }
  function installPlan(plan) {
    state.plan = plan;
    state.folded.clear();
    state.selected = plan?.root.id ?? null;
    renderTree();
  }

  $("expand").addEventListener("click", () => { state.folded.clear(); renderTree(); });
  $("collapse").addEventListener("click", () => {
    if (!state.plan) return;
    traverse(state.plan.root, (item) => { if (item.children.length) state.folded.add(item.id); });
    state.selected = state.plan.root.id;
    renderTree();
  });
  $("raw-kind").addEventListener("change", () => { if (state.plan) $("explain-text").textContent = state.plan[$("raw-kind").value]; });
  $("copy-explain").addEventListener("click", () => clipboard($("explain-text").textContent, tr("已复制计划文本。")));
  return installPlan;
}

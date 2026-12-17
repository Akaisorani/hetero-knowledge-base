import { tr } from "./language.js";
export function bindTeam({ $, api, app, node, button, task, notify, currentProject, descriptor, choosePage, confirmProject }) {
  const output = $("team-output");
  const text = $("team-text");
  const status = $("team-status");
  const actors = new Map();
  let context, edit, pending, before = 0;

  function resetDraft() {
    edit = pending = null;
    text.value = "";
    $("team-refs").checked = false;
    $("team-label").textContent = tr("新建交接记录");
    $("team-save").textContent = tr("发布到项目");
    $("team-cancel").hidden = true;
  }

  function render(project) {
    const info = project && descriptor(project);
    const key = info && JSON.stringify([app.settings.workspace, info.id, info.sources, info.ready]);
    if (context === key) return;
    context = key;
    resetDraft();
    output.replaceChildren();
    before = 0;
    status.textContent = "";
    $("team-more").hidden = true;
    $("team-actions").hidden = !info?.ready;
    $("team-intro").textContent = info?.ready
      ? tr("项目用于本机整理。跨设备共享以整个知识库为单位，不会按当前项目限制资料范围。")
      : tr("请先启用项目中的所有来源。分批目录暂不支持团队协作。");
  }

  function run(operation) {
    return task(tr("正在同步项目动态…"), async () => {
      const project = currentProject();
      const info = project && descriptor(project);
      if (!info?.ready) throw new Error(tr("请检查项目来源。"));
      const key = context;
      const call = async (tool, args) => {
        const response = await api.invoke("mcp_server", { request: {
          action:"team_call", workspace:app.settings.workspace,
          project:{id:info.id, name:info.name, sources:info.sources}, tool, arguments:args
        }});
        if (context !== key) throw new Error(tr("项目已切换，请刷新。"));
        return response;
      };
      try {
        await operation(call, project);
        notify("");
      } catch (error) {
        if (key !== context) throw error;
        status.textContent = /conflict|stale_evidence/.test(String(error))
          ? tr("记录或引用已变化。草稿已保留，请刷新并核对最新版本后再编辑。") : String(error);
        notify(status.textContent, true);
      }
    });
  }

  function show(item) {
    const row = node("article");
    const device = item.actor.replace(/^device-/, "");
    const actor = item.actor === "desktop-owner" ? tr("本机") : (actors.get(device) || tr("设备")) + " · " + device.slice(0, 8);
    const verb = {created:tr("发布"), edited:tr("更新"), retracted:tr("撤回"), shared:tr("共享"), unshared:tr("取消共享"), superseded:tr("替代")};
    const record = item.object_id.startsWith("record:");
    const ref = {object_id:item.object_id, file_version:item.file_version};
    const title = actor + " " + (verb[item.action] || item.action) + (record ? tr("交接记录") : tr("记忆"));
    row.append(node("strong", title + " · v" + item.file_version),
      node("small", new Date(item.time * 1000).toLocaleString() + " · " + item.object_id, "subtle"));
    const body = node("p", item.excerpt || "");
    const actions = node("div", undefined, "actions");
    const proof = node("p");
    if (item.excerpt || item.action === "shared") {
      actions.append(button(tr("查看全文"), () => run(async call => {
        const result = await call("get_evidence", ref);
        body.textContent = result.text;
        links(result.evidence);
      })));
    }
    if (record && item.excerpt) {
      actions.append(button(tr("编辑"), () => run(async call => {
        if (text.value && !await confirmProject(tr("放弃草稿"), tr("载入此版本将替换当前草稿。"))) return;
        const full = await call("get_evidence", ref);
        resetDraft();
        edit = full;
        text.value = full.text;
        $("team-label").textContent = tr("编辑第 ") + full.file_version + tr(" 版 · 默认保留原有引用");
        $("team-save").textContent = tr("发布修订");
        $("team-cancel").hidden = false;
        text.focus();
      })));
      actions.append(button(tr("撤回"), () => run(async call => {
        if (!await confirmProject(tr("撤回交接记录"), tr("成员将无法再读取其正文。"))) return;
        await call("apply_knowledge_change", {kind:"record.retract", record_id:ref.object_id.slice(7),
          expected_revision:ref.file_version, idempotency_key:crypto.randomUUID()});
        if (edit?.object_id === ref.object_id) resetDraft();
        await load(call);
      })));
    }
    const refs = node("div", undefined, "actions");
    function links(evidence) {
      refs.replaceChildren();
      for (const [index, source] of (evidence || []).entries()) {
        refs.append(button(tr("核对引用 ") + (index + 1), () => run(async call => {
          proof.textContent = "";
          const result = await call("get_evidence", {object_id:source.object_id, file_version:source.file_version});
          const position = [result.file_name || source.object_id, result.page && tr("第 ") + result.page + tr(" 页"),
            result.start_line && tr("第 ") + result.start_line + tr(" 行"), result.message_id, "v" + source.file_version];
          proof.textContent = position.filter(Boolean).join(" · ") + "\n" + (result.text ?? result.excerpt ?? tr("无可显示的摘录"));
        })));
      }
    }
    links(item.evidence);
    row.append(body, actions, refs, proof);
    return row;
  }
  async function load(call, more = false) {
    if (!more) {
      const {devices} = await api.invoke("mcp_server", {request:{action:"devices"}});
      actors.clear();
      for (const device of devices) actors.set(device.id, device.name);
    }
    const page = await call("project_changes", {before:more ? before : 0, limit:20});
    if (!more) output.replaceChildren();
    output.append(...page.changes.map(show));
    before = page.next_before;
    $("team-more").hidden = !page.has_more;
    status.textContent = !before ? tr("还没有团队动态。") : tr("已显示 ") + output.childElementCount + tr(" 条动态。") + (page.has_more ? tr("可继续加载较早的动态。") : "");
  }
  $("team-load").onclick = () => run(call => load(call));
  $("team-more").onclick = () => run(call => load(call, true));
  $("team-cancel").onclick = resetDraft;
  $("team-invite").onclick = () => {
    choosePage("remote");
    $("link-offer").click();
  };
  $("team-compose").onsubmit = event => {
    event.preventDefault();
    run(async (call, p) => {
      if (!text.value.trim()) throw new Error(tr("请填写交接内容。"));
      let evidence = edit?.evidence || [];
      if ($("team-refs").checked) {
        if (!p.refs.length || p.refs.length > 8 || p.refs.some(r => !p.members.includes(r.source))) {
          throw new Error(tr("请保留 1 至 8 条属于当前项目的收藏，再附上引用。"));
        }
        evidence = p.refs.map(r => ({object_id:r.id, file_version:r.version}));
      }
      const data = {kind:"record.put", text:text.value.trim(), evidence, expected_revision:edit?.file_version || 0};
      const key = JSON.stringify([edit?.object_id, data]);
      if (pending?.key !== key) pending = {key, args:{...data, record_id:edit?.object_id.slice(7) || crypto.randomUUID(), idempotency_key:crypto.randomUUID()}};
      await call("apply_knowledge_change", pending.args);
      resetDraft();
      await load(call);
      status.textContent = tr("已发布。") + status.textContent;
    });
  };
  return render;
}

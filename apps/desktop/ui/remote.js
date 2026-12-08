export function bindRemote({ $, api, node, button, task, perform, notify, storage, clipboard }) {
  const profileKey = storage + ".remoteCredential";
  const pendingKey = storage + ".remoteSubmission";
  const state = $("remote-state");
  const credential = $("remote-credential");
  const body = $("remote-results");
  const receipt = $("remote-receipt");
  let connection = null;
  credential.value = localStorage.getItem(profileKey) || "";
  $("remote-first-pair").open = !credential.value;
  $("remote-reconnect").disabled = !credential.value;

  function disconnect() {
    connection = null;
    $("remote-session").hidden = true;
    body.replaceChildren();
    $("remote-memory-results").replaceChildren();
    $("remote-memory-receipt").replaceChildren();
    receipt.replaceChildren();
    $("push-receipt").textContent = "";
    $("remote-reconnect").disabled = !credential.value.trim();
    state.textContent = credential.value.trim() ? "可连接已配对主机。" : "请使用主机提供的一次性邀请配对。";
  }
  function readReceipt(data) {
    receipt.replaceChildren(node("p", `${data.object_id || "已受理"} · 版本 ${data.revision ?? "待发布"} · ${data.status}`));
    if (data.job_id) receipt.append(button("刷新任务状态", () => task("正在读取远端任务…", async () => {
      readReceipt(await call("get_job", { job_id: data.job_id }));
      notify("");
    })));
  }
  async function call(tool, args) {
    if (!connection) throw new Error("请先连接到远程工作区。");
    const data = await perform({ action: "remote", credential: connection.credential, tool, arguments: args });
    if (data.error || data.status === "error") throw new Error(data.error?.code || data.error || "远端请求失败。");
    return data;
  }
  function location(item) {
    return [item.relative_path || item.file_name || item.object_id, item.page && "第 " + item.page + (item.offset_basis === "office-pptx-slide-utf8-v1" ? " 张幻灯片" : " 页"), item.start_line && "第 " + item.start_line + " 行",
      item.message_id && "消息 " + item.message_id, "版本 " + item.file_version].filter(Boolean).join(" · ");
  }
  function origin(item) {
    if (item.verification === "received_snapshot") {
      const received = new Date(Number(item.received_at) * 1000);
      return `设备 ${item.source_device} 推送的快照 · 主机接收于 ${received.toLocaleString()} · 原件当前状态未知`;
    }
    return "";
  }
  function searchRow(item) {
    const row = node("article", undefined, "source-row");
    const content = node("div");
    content.append(node("strong", item.title ? `${item.title} · ${location(item)}` : location(item)));
    if (origin(item)) content.append(node("p", origin(item), "subtle"));
    if (item.excerpt) content.append(node("p", item.excerpt));
    row.append(content, button("读取证据", () => task("正在向主机核对证据…", async () => {
      content.replaceChildren(node("strong", location(item)));
      const result = await call("get_evidence", { object_id: item.object_id, file_version: item.file_version });
      if (origin(result)) content.append(node("p", origin(result), "subtle"));
      content.append(node("p", result.text || result.excerpt || "当前连接可读取定位信息，正文未获授权。"));
      for (const ref of result.evidence || []) {
        const label = `${ref.object_id} · 版本 ${ref.file_version}`;
        content.append(button(label, () => task("正在核对原引文…", async () => {
          const original = await call("get_evidence", { object_id: ref.object_id, file_version: ref.file_version });
          content.append(node("p", location(original)), node("p", original.text || original.excerpt || "正文未获授权。"));
          notify("");
        })));
      }
      notify("");
    })));
    return row;
  }
  credential.addEventListener("input", disconnect);
  $("remote-choose").addEventListener("click", async () => {
    try {
      const file = await api.invoke("choose_file");
      if (!file) return;
      credential.value = file;
      disconnect();
    } catch (error) { notify(String(error), true); }
  });
  async function connect() {
    disconnect();
    const path = credential.value.trim();
    if (!path) throw new Error("请先配对主机或导入已有设备凭据。");
    const info = await perform({ action: "remote", credential: path, tool: null, arguments: null });
    if (!info.workspace_id || !info.host_id) throw new Error("主机未返回有效的已配对工作区。");
    connection = { credential: path, info };
    localStorage.setItem(profileKey, path);
    state.textContent = `工作区 ${info.workspace_id} · 主机 ${info.host_id}`;
    $("remote-session").hidden = false;
    $("remote-first-pair").open = false;
    $("remote-import").open = false;
    const tools = new Set((info.tools || []).map(tool => tool.name || tool));
    $("remote-derived").hidden = !tools.has("search_derived_knowledge");
    $("remote-memory-panel").hidden = !tools.has("recall_memories");
    $("remote-memory-write").hidden = !tools.has("apply_knowledge_change");
    $("remote-write-panel").hidden = !tools.has("apply_knowledge_change");
    $("remote-push-panel").hidden = !tools.has("push_source_delta");
    if (!$("push-key").value) $("push-key").value = crypto.randomUUID();
    notify("");
  }
  $("remote-connect-form").addEventListener("submit", event => {
    event.preventDefault();
    task("正在核对远端设备身份和授权…", connect);
  });
  $("remote-pair-form").addEventListener("submit", event => {
    event.preventDefault();
    task("正在配对设备…", async () => {
      credential.value = await api.invoke("pair_workspace", {
        url: $("remote-url").value.trim(), hostId: $("remote-host-id").value.trim(),
        code: $("remote-pair-code").value.trim(),
      });
      $("remote-pair-code").value = "";
      await connect();
    });
  });
  $("remote-help").addEventListener("click", () => {
    void clipboard("在保存知识库的主机上启动 Hetero KB 远程服务，创建一次性设备配对邀请。通过已验证的 SSH 隧道连接后，把本机转发地址、主机 ID 和一次性配对码填入跨设备连接页。主机可单独管理这台设备的授权。", "已复制配对说明。");
  });
  $("remote-memory-search").addEventListener("submit", event => {
    event.preventDefault();
    task("正在查找当前项目记忆…", async () => {
      const output = $("remote-memory-results");
      output.replaceChildren();
      const data = await call("recall_memories", { query: $("remote-memory-query").value.trim(), limit: 10 });
      const rows = data.citations || [];
      output.append(node("p", rows.length ? `${rows.length} 条当前记忆` : "未找到可见的当前记忆。"), ...rows.map(searchRow));
      notify("");
    });
  });
  $("remote-memory-write").addEventListener("submit", event => {
    event.preventDefault();
    task("正在提交记忆变更…", async () => {
      const out = $("remote-memory-receipt");
      out.replaceChildren();
      const action = $("remote-memory-action").value;
      const args = {
        kind: "memory." + action,
        record_id: $("remote-memory-id").value.trim(),
        expected_revision: Number($("remote-memory-version").value),
      };
      if (action === "put") {
        args.title = $("remote-memory-title").value.trim();
        args.text = $("remote-memory-body").value.trim();
        args.visibility = $("remote-memory-visibility").value;
        args.evidence = $("remote-memory-evidence").value.split("\n").map(line => line.trim()).filter(Boolean).map(line => {
          const match = /^([^@]+)@(\d+)$/.exec(line);
          if (!match || !Number.isSafeInteger(Number(match[2]))) throw new Error("每条引用需要对象 ID 和有效版本。");
          return { object_id: match[1], file_version: Number(match[2]) };
        });
      }
      const keyInput = new TextEncoder().encode(JSON.stringify([connection.info.host_id, connection.info.device_id, args]));
      const digest = await crypto.subtle.digest("SHA-256", keyInput);
      args.idempotency_key = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
      const receipt = await call("apply_knowledge_change", args);
      $("remote-memory-version").value = receipt.revision;
      $("remote-memory-results").replaceChildren();
      out.append(node("p", `${receipt.object_id} · 版本 ${receipt.revision} · 已提交`));
      notify("");
    });
  });
  $("remote-search-form").addEventListener("submit", event => {
    event.preventDefault();
    const derived = event.submitter === $("remote-derived");
    task("正在检索远端数据…", async () => {
      body.replaceChildren();
      const query = $("remote-question").value.trim();
      if (derived) {
        const data = await call("search_derived_knowledge", { query, graph: true, limit: 5 });
        if (data.scope_limited) body.append(node("p", "以下结论来自此设备获准读取的资料。", "subtle"));
        if (!data.memories.length) body.append(node("p", "当前范围没有可核对的派生记忆。", "subtle"));
        for (const item of data.memories) {
          const details = node("details");
          details.append(node("summary", `${item.summary} · ${item.as_of}`));
          for (const claim of item.supports) details.append(searchRow(claim.citation));
          if (item.candidates.length) details.append(node("p", "候选补证，待核对", "subtle"), ...item.candidates.map(searchRow));
          body.append(details);
        }
        notify("");
        return;
      }
      const data = await call("search_knowledge", { query, limit: 10 });
      const rows = data.citations || [];
      body.append(node("p", rows.length ? `返回 ${rows.length} 条证据${data.truncated ? " · 结果已截断" : ""}` : "当前范围没有命中。", "subtle"),
        ...rows.map(searchRow));
      notify("");
    });
  });
  $("remote-write-form").addEventListener("submit", event => {
    event.preventDefault();
    task("正在提交远端记录…", async () => {
      const record = { kind: "record.put", record_id: $("remote-record").value.trim(), expected_revision: Number($("remote-revision").value),
        text: $("remote-note").value, evidence: [] };
      const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify([connection.info.host_id, connection.info.device_id, connection.info.workspace_id, record])));
      const fingerprint = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
      const previous = JSON.parse(localStorage.getItem(pendingKey) || "null");
      const key = previous?.fingerprint === fingerprint ? previous.key : crypto.randomUUID();
      localStorage.setItem(pendingKey, JSON.stringify({ fingerprint, key }));
      receipt.replaceChildren();
      const result = await call("apply_knowledge_change", { ...record, idempotency_key: key });
      readReceipt(result);
      if (result.revision != null) $("remote-revision").value = result.revision;
      localStorage.removeItem(pendingKey);
      notify("主机已接收记录。");
    });
  });
  $("choose-push-manifest").addEventListener("click", async () => {
    try {
      const file = await api.invoke("choose_file");
      if (file) $("push-manifest").value = file;
    } catch (error) { notify(String(error), true); }
  });
  $("remote-push-form").addEventListener("submit", event => {
    event.preventDefault();
    task("正在核验本机清单并推送来源…", async () => {
      const result = await perform({ action: "remote_push", credential: connection.credential, source_id: $("push-source").value.trim(),
        root: $("push-root").value.trim(), manifest_file: $("push-manifest").value.trim(),
        expected_revision: Number($("push-revision").value), key: $("push-key").value.trim() });
      $("push-receipt").textContent = `来源 ${$("push-source").value} · 版本 ${result.revision} · ${result.status}`;
      if (result.revision != null) $("push-revision").value = result.revision;
      $("push-key").value = crypto.randomUUID();
      notify("远端已接收来源变更。");
    });
  });
}

/* 工作台前端：只用 textContent 呈现服务端数据，不拼 HTML，不持有任何凭证。 */
(() => {
  const $ = (id) => document.getElementById(id);
  const logEl = $("log");
  const shot = $("shot");
  const empty = $("frame-empty");
  const approval = $("approval");
  let lastSeq = 0;
  let pendingApprovalId = null;
  let shotOk = false;

  async function api(path, options) {
    const res = await fetch(path, Object.assign({ cache: "no-store" }, options || {}));
    if (!res.ok) throw new Error("HTTP " + res.status);
    return res.json();
  }

  function act(op, extra) {
    return api("/api/action", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-L02-Panel": "1" },
      body: JSON.stringify(Object.assign({ op }, extra || {})),
    });
  }

  function setChips(data) {
    const task = data.task_id || "-";
    $("task").textContent = "task: " + task;
    $("task").title = task;
    const agent = data.agent || {};
    $("agent").textContent = "agent: " + (agent.alive ? "pid " + agent.pid : (data.connected ? "unreachable" : "offline"));
    const chip = $("state");
    let text = "未连接";
    let cls = "chip bad";
    if (data.hard_stopped) { text = "紧急停止"; cls = "chip stop"; }
    else if (data.paused) { text = "已暂停"; cls = "chip bad"; }
    else if (data.connected) { text = "已连接"; cls = "chip ok"; }
    chip.textContent = text;
    chip.className = cls;
    const meta = data.cap ? "scopes " + (data.cap.scopes || []).length + " · cap " + data.cap.fp : "no capability";
    $("frame-meta").textContent = meta;
    const kv = [
      ["workspace", data.workspace || "-"],
      ["endpoint", data.agent_url || "-"],
      ["task", task],
      ["capability", data.cap ? data.cap.fp : "-"],
      ["scopes", data.cap ? (data.cap.scopes || []).join(", ") : "-"],
      ["expires_in", data.cap ? data.cap.expires_in_s + "s" : "-"],
      ["session", data.session ? data.session.session_id : "-"],
      ["lock", data.lock ? (data.lock.session_id + " / pid " + data.lock.pid) : "-"],
      ["panel", data.panel ? (data.panel.url + " · pair " + (data.panel.paired ? "done" : data.panel.pair_remaining_s + "s")) : "-"],
    ];
    const conn = $("conn");
    conn.textContent = "";
    kv.forEach(([k, v]) => {
      const b = document.createElement("b"); b.textContent = k;
      const s = document.createElement("span"); s.textContent = String(v); s.title = String(v);
      conn.appendChild(b); conn.appendChild(s);
    });
    const view = {
      stopped: data.hard_stopped,
      paused: data.paused,
      connected: data.connected,
      guest: data.guest ? {
        paused: data.guest.paused, hard_stopped: data.guest.hard_stopped,
        counters: data.guest.counters, windows: data.guest.windows,
        stop_reason: data.guest.stop_reason,
      } : null,
      link: data.session ? data.session.link : null,
      ops: data.session ? data.session.ops : null,
    };
    $("status").textContent = JSON.stringify(view, null, 2);
    if (data.connected) { empty.style.display = "none"; } else { empty.style.display = "block"; shotOk = false; }
  }

  function renderLog(items) {
    for (const item of items) {
      if (item.seq <= lastSeq) continue;
      lastSeq = item.seq;
      const line = document.createElement("div");
      line.className = "line" + (String(item.event).includes("stop") ? " stop" :
                                 (String(item.event).includes("connect") ? " ok" : ""));
      const t = document.createElement("span"); t.className = "t"; t.textContent = (item.at || "").slice(11, 19);
      const body = document.createElement("span");
      body.textContent = item.event + " " + JSON.stringify(item.payload || {});
      line.appendChild(t); line.appendChild(body);
      logEl.appendChild(line);
      while (logEl.childElementCount > 240) logEl.removeChild(logEl.firstChild);
    }
    logEl.scrollTop = logEl.scrollHeight;
  }

  async function refresh() {
    try {
      const data = await api("/api/state");
      setChips(data);
      renderLog((data.log || []));
    } catch (err) {
      $("state").textContent = "面板失联";
      $("state").className = "chip stop";
    }
  }

  function refreshShot() {
    if (!shotOk) {
      shot.src = "/api/shot?t=" + Date.now();
      shotOk = true;
    } else {
      shot.src = "/api/shot?t=" + Date.now();
    }
  }

  shot.addEventListener("error", () => { shotOk = false; empty.style.display = "block"; });

  document.querySelectorAll("button[data-op]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const op = btn.dataset.op;
      btn.disabled = true;
      try {
        const res = await act(op === "approve-connect" ? "approve-connect" : op, {});
        if (res.needs_human_grant || res.needs_approval) {
          pendingApprovalId = (res.approval || {}).approval_id || null;
          $("approval-text").textContent =
            "授权动作：workspace.session.start" +
            (pendingApprovalId ? " · id " + pendingApprovalId : "") +
            "。确认码只在操作者终端出现。";
          approval.classList.remove("hidden");
          $("approval-code").focus();
        } else if (!res.ok) {
          appendLocal("action failed " + JSON.stringify(res.error || {}), true);
        }
        await refresh();
      } catch (err) {
        appendLocal("action error " + err, true);
      } finally {
        btn.disabled = false;
      }
    });
  });

  $("approval-grant").addEventListener("click", async () => {
    const code = ($("approval-code").value || "").trim();
    if (!pendingApprovalId || code.length !== 6) return;
    $("approval-grant").disabled = true;
    try {
      const grant = await act("grant", { approval_id: pendingApprovalId, confirm_code: code });
      if (!grant.ok) { appendLocal("grant failed " + JSON.stringify(grant.error || {}), true); return; }
      const connect = await act("connect", {});
      if (!connect.ok) { appendLocal("connect failed " + JSON.stringify(connect.error || {}), true); return; }
      approval.classList.add("hidden");
      $("approval-code").value = "";
      pendingApprovalId = null;
      await refresh();
      refreshShot();
    } finally {
      $("approval-grant").disabled = false;
    }
  });

  $("approval-cancel").addEventListener("click", () => {
    approval.classList.add("hidden");
    pendingApprovalId = null;
    $("approval-code").value = "";
  });

  function appendLocal(text, bad) {
    const line = document.createElement("div");
    line.className = "line" + (bad ? " stop" : "");
    line.textContent = "local " + text;
    logEl.appendChild(line);
  }

  try {
    const stream = new EventSource("/api/events");
    stream.addEventListener("log", (event) => {
      $("live").classList.remove("off");
      try { renderLog([JSON.parse(event.data)]); } catch (e) { /* ignore */ }
    });
    stream.onerror = () => $("live").classList.add("off");
  } catch (e) {
    $("live").classList.add("off");
  }

  refresh();
  refreshShot();
  setInterval(refresh, 1500);
  setInterval(refreshShot, 1800);
})();

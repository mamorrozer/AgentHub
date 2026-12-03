/* S08 工作台前端：只渲染服务端数据；不持有任何凭证。 */
(() => {
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = String(text);
    return node;
  };
  const fmtPct = (v) => Math.round(Math.max(0, Math.min(1, v || 0)) * 100) + "%";
  const humanBytes = (n) => {
    n = Number(n || 0);
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
    return n + " B";
  };

  let current = null;
  let lastSeq = 0;
  let shotAt = 0;
  let shotInflight = false;
  let pending = null;
  let layoutTargetsReady = false;

  async function api(path, options) {
    const res = await fetch(path, Object.assign({ cache: "no-store" }, options || {}));
    if (!res.ok) {
      let body = null;
      try { body = await res.json(); } catch (e) { /* not json */ }
      throw new Error((body && body.error && body.error.code) || ("HTTP " + res.status));
    }
    return res.json();
  }

  function act(op, extra) {
    return api("/api/action", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-S08-Workspace": "1" },
      body: JSON.stringify(Object.assign({ op }, extra || {})),
    });
  }

  function localLog(text, bad) {
    const line = el("div", "line" + (bad ? " stop" : ""));
    line.textContent = "local " + text;
    $("log").appendChild(line);
    $("log").scrollTop = $("log").scrollHeight;
  }

  // ---- state -------------------------------------------------------------
  function renderChips(state) {
    const badge = state.badge || { text: state.label, tone: "sim" };
    const b = $("badge");
    b.textContent = badge.text || state.label || "-";
    b.className = "chip " + (badge.tone === "ok" ? "ok" : badge.tone === "sim" ? "sim" : "warn");
    b.title = badge.note || "";
    $("mode").textContent = "mode: " + (state.mode || "-") + " · " + (state.link.transport || "-");
    $("task").textContent = "task: " + ((state.identity && state.identity.task_id) || "-");
    $("task").title = (state.identity && state.identity.task_id) || "";
    const chip = $("state");
    let text = "未连接", cls = "chip bad";
    if (state.hard_stopped) { text = "紧急停止"; cls = "chip stop"; }
    else if (state.paused) { text = "已暂停"; cls = "chip bad"; }
    else if (state.connected) { text = "已连接"; cls = "chip ok"; }
    chip.textContent = text;
    chip.className = cls;
    $("frame-title").textContent = "GUEST FRAME · " + (state.label || "-");
    $("frame-dot").className = "dot " + (state.connected ? "ok" : "");
    const ribbon = $("ribbon");
    ribbon.className = "ribbon " + (state.mode === "real_guest" ? "real" :
                                    state.mode === "browser_only" ? "browser" : "");
    ribbon.textContent = state.mode === "real_guest"
      ? "REAL_GUEST · 客体桌面截图"
      : state.mode === "browser_only"
        ? "BROWSER_ONLY · 没有 Guest Agent"
        : "SIMULATED_GUEST · 不是真实桌面";
  }

  function renderCapability(state) {
    const cap = state.capability || {};
    const checks = cap.checks || {};
    const target = $("checks");
    target.textContent = "";
    const rows = [
      ["VM 存在", checks.vm && checks.vm.vmx_exists, checks.vm && checks.vm.vmx_exists ? "vmx" : "无 vmx"],
      ["VM 运行", checks.vm && checks.vm.running, checks.vm && checks.vm.running ? "running" : "未运行"],
      ["host-only", checks.network && checks.network.host_only_assigned, "192.168.36.1"],
      ["TCP 8770", checks.network && checks.network.tcp_reachable, "Guest Agent"],
      ["TLS / pin", checks.tls && checks.tls.pin_match, checks.tls && checks.tls.pin_file ? "pin file ok" : "无 pin"],
      ["证书一致", checks.cert && checks.cert.local_pin_match, "cert ↔ pin"],
      ["合成客体", checks.synthetic && checks.synthetic.available, "L02 canvas"],
      ["浏览器可用", true, "独立入口"],
    ];
    for (const [name, ok, note] of rows) {
      const box = el("div", "check");
      const t = el("div", "t");
      const dot = el("span", "dot " + (ok === true ? "ok" : ok === null ? "warn" : "bad"));
      t.append(dot, el("span", "", name));
      box.append(t, el("div", "note", note));
      target.appendChild(box);
    }
    const verdict = $("verdict");
    verdict.textContent = cap.label || "-";
    verdict.className = "pill " + (cap.mode === "real_guest" ? "ok" :
                                  cap.mode === "simulated_guest" ? "sim" : "warn");
    $("cap-at").textContent = (cap.at || "").slice(11, 19);
    const be = cap.browser_entry || {};
    $("cap-note").textContent = be.enabled
      ? "VM 未就绪：独立浏览器入口 " + (be.url || "-") + "（没有 Guest Agent，不承载桌面）"
      : "真实客体链路已就绪；浏览器入口仅作为人工旁路。";
  }

  function renderIdentity(state) {
    const id = state.identity || {};
    const kv = $("identity");
    kv.textContent = "";
    const rows = [
      ["workspace", id.workspace || "-"],
      ["agent", id.agent_url || "-"],
      ["task", id.task_id || "-"],
      ["session", id.session_id || "-"],
      ["capability", id.capability_fp ? "sha256:" + id.capability_fp : "-"],
      ["scopes", (id.scopes || []).length + " · " + (id.scopes || []).join(", ")],
      ["lock", id.lock ? (id.lock.session_id + " / pid " + id.lock.pid) : "-"],
    ];
    for (const [k, v] of rows) {
      kv.append(el("b", "", k), el("span", "", v || "-"));
    }
  }

  function renderOperation(state) {
    const op = state.current_operation || {};
    $("op-target").textContent = op.target ? String(op.target) : "-";
    const last = op.last_action || {};
    $("op-last").textContent = last.tool ? (last.tool + " · " + (last.phase || "")) : "-";
    $("op-at").textContent = last.at ? String(last.at).slice(11, 19) : "-";
    $("op-source").textContent = op.source || "-";
    const sr = state.session || {};
    $("op-note").textContent = "backend=" + (sr.backend || "-") +
      " · ops=" + JSON.stringify(sr.ops || {}) + " · 输入由客体执行";
  }

  function renderAuthorization(state) {
    const auth = state.authorization || {};
    const input = auth.input || {};
    const pill = $("input-state");
    pill.textContent = input.state || "-";
    pill.className = "pill " + (input.state === "full" ? "ok" :
                                input.state === "read_only" ? "warn" : "bad");
    $("input-reason").textContent = input.reason || "-";
    const box = $("input-controls");
    box.textContent = "";
    for (const [name, ok] of Object.entries(input.controls || {})) {
      const c = el("div", "check");
      const t = el("div", "t");
      t.append(el("span", "dot " + (ok ? "ok" : "bad")), el("span", "", name));
      c.append(t, el("div", "note", ok ? "scope 已授予" : "scope 缺失"));
      box.appendChild(c);
    }
    const cap = auth.capability || {};
    const exp = Number(cap.expires_in_s);
    const wrap = $("exp-bar-wrap");
    const bar = $("exp-bar");
    if (!cap.present || !Number.isFinite(exp)) {
      bar.style.width = "0%";
      wrap.className = "bar low";
      $("exp-text").textContent = "no capability";
    } else if (exp <= 0) {
      bar.style.width = "0%";
      wrap.className = "bar low";
      $("exp-text").textContent = "已过期";
    } else {
      const pct = Math.max(2, Math.min(100, exp / 3600 * 100));
      bar.style.width = pct + "%";
      wrap.className = "bar" + (exp < 300 ? " low" : "");
      $("exp-text").textContent = Math.round(exp) + " s";
    }
    $("cap-fp").textContent = cap.fp ? "cap sha256:" + cap.fp : "cap -";
    const pendingList = auth.pending || [];
    $("pending").textContent = pendingList.length
      ? "pending approval: " + pendingList.map((x) => x.action + " / " + x.approval_id).join(", ")
      : "pending approval: none · 确认码只在终端";
  }

  function renderLink(state) {
    const link = state.link || {};
    const q = $("link-quality");
    q.textContent = link.quality || "unknown";
    q.className = "pill " + (link.quality === "good" ? "ok" :
                             link.quality === "poor" || link.quality === "offline" ? "bad" : "warn");
    $("link-note").textContent = link.last_ok_at ? "last ok " + String(link.last_ok_at).slice(11, 19) : (link.last_error || "-");
    $("link-transport").textContent = (link.transport || "-") + (link.tls ? " · TLS" : "");
    const kv = $("link-kv");
    kv.textContent = "";
    const rows = [
      ["p50", link.p50_ms === null ? "-" : link.p50_ms + " ms"],
      ["p95", link.p95_ms === null ? "-" : link.p95_ms + " ms"],
      ["jitter", link.jitter_ms === null ? "-" : link.jitter_ms + " ms"],
      ["loss", fmtPct(link.loss)],
      ["samples", (link.samples || 0) + " / " + (link.total_ops || 0)],
      ["agent", link.agent_url || "-"],
    ];
    for (const [k, v] of rows) kv.append(el("b", "", k), el("span", "", v));
  }

  function renderApps(state) {
    const wl = state.whitelist || {};
    const apps = wl.apps || [];
    $("wl-count").textContent = apps.length + " · " + String(wl.digest || "").slice(0, 12);
    const box = $("apps");
    box.textContent = "";
    if (!apps.length) { box.appendChild(el("div", "note", "白名单为空或尚未连接")); return; }
    for (const app of apps) {
      const item = el("div", "item");
      const row = el("div", "top-row");
      row.append(el("span", "name", app.app_id), el("span", "spacer"));
      const run = el("span", "pill " + (app.running ? "ok" : ""), app.running ? "running" : "not running");
      row.append(run);
      const btn = el("button", "ghost", "启动");
      btn.dataset.app = app.app_id;
      btn.dataset.action = "launch";
      btn.disabled = !state.connected;
      row.append(btn);
      item.append(row);
      const meta = el("div", "meta");
      meta.append(el("span", "", app.title || "-"),
                  el("span", "", app.kind),
                  el("span", "", app.launch_requires_approval ? "需要授权" : "免授权"),
                  el("span", "", app.window_count + " window"));
      item.append(meta);
      box.appendChild(item);
    }
    box.querySelectorAll('button[data-action="launch"]').forEach((btn) => {
      btn.addEventListener("click", () => launchApp(btn.dataset.app));
    });
  }

  function renderTransfers(state) {
    const items = state.transfers || [];
    $("tr-count").textContent = items.length + " 条";
    const box = $("transfers");
    box.textContent = "";
    if (!items.length) { box.appendChild(el("div", "note", "还没有文件交换记录")); return; }
    for (const tr of items) {
      const item = el("div", "item");
      const row = el("div", "top-row");
      row.append(el("span", "pill " + (tr.phase === "done" ? "ok" : tr.phase === "failed" ? "bad" : "warn"),
                    (tr.direction === "put" ? "↑ " : "↓ ") + tr.phase));
      row.append(el("span", "name", tr.name));
      row.append(el("span", "mono", fmtPct(tr.ratio)));
      item.append(row);
      const meta = el("div", "meta");
      meta.append(el("span", "", tr.size_label || humanBytes(tr.bytes_total)),
                  el("span", "", "sha " + (tr.sha256_short || "-")),
                  el("span", "", tr.verified === true ? "verified" : tr.verified === false ? "mismatch" : "unverified"));
      item.append(meta);
      const bar = el("div", "bar");
      const fill = el("i");
      fill.style.width = fmtPct(tr.ratio);
      if (tr.phase === "failed") fill.style.background = "#ff5f63";
      bar.append(fill);
      item.append(bar);
      if (tr.error) item.append(el("div", "meta", tr.error));
      box.appendChild(item);
    }
  }

  function renderLayout(state) {
    const plan = state.layout || {};
    const targets = plan.targets || [];
    const select = $("layout-target");
    if (!layoutTargetsReady && targets.length) {
      select.textContent = "";
      for (const t of targets) {
        const opt = el("option", "", (t.role === "main" ? "主屏 · " : t.role === "side" ? "副屏 · " : "指定屏 · ") + t.id);
        opt.value = t.role === "main" || t.role === "side" ? t.role : "display:" + t.id;
        select.appendChild(opt);
      }
      const span = el("option", "", "跨屏 span");
      span.value = "span";
      select.appendChild(span);
      select.value = "side";
      layoutTargetsReady = true;
    }
    if (select.value && select.value !== plan.target) select.value = plan.target;

    const map = $("layout-map");
    map.textContent = "";
    const virtual = plan.virtual || { x: 0, y: 0, width: 1, height: 1 };
    const boxW = map.clientWidth || 320, boxH = map.clientHeight || 96;
    const scale = Math.min((boxW - 10) / Math.max(1, virtual.width),
                           (boxH - 10) / Math.max(1, virtual.height));
    const ox = 5 + (boxW - 10 - virtual.width * scale) / 2;
    const oy = 5 + (boxH - 10 - virtual.height * scale) / 2;
    const active = plan.display && plan.display.id;
    for (const t of targets) {
      const scr = el("div", "scr" + (t.id === active ? " active" : ""));
      scr.style.left = (ox + (t.x - virtual.x) * scale) + "px";
      scr.style.top = (oy + (t.y - virtual.y) * scale) + "px";
      scr.style.width = Math.max(6, t.width * scale - 2) + "px";
      scr.style.height = Math.max(6, t.height * scale - 2) + "px";
      scr.appendChild(el("label", "", t.id + (t.role === "main" ? " MAIN" : t.role === "side" ? " SIDE" : "")));
      map.appendChild(scr);
    }
    const win = plan.window || {};
    const w = el("div", "win");
    w.style.left = (ox + (win.x - virtual.x) * scale) + "px";
    w.style.top = (oy + (win.y - virtual.y) * scale) + "px";
    w.style.width = Math.max(4, win.width * scale) + "px";
    w.style.height = Math.max(4, win.height * scale) + "px";
    map.appendChild(w);
    const zones = $("layout-zones");
    zones.textContent = "";
    for (const [name, rect] of Object.entries(plan.zones || {})) {
      zones.appendChild(el("div", "", name + " " + rect.width + "×" + rect.height));
    }
    $("layout-note").textContent = "target=" + (plan.target || "-") +
      " · 窗口 " + win.x + "," + win.y + " " + win.width + "×" + win.height +
      " · 校验 " + (plan.validation && plan.validation.ok ? "ok" : "fail");
  }

  function renderVmware(state) {
    const vm = state.vmware || {};
    const ready = $("vm-ready");
    const vmx = (vm.status || {}).vmx_exists;
    const running = (vm.status || {}).running;
    let text = "VM 未创建", cls = "pill warn";
    if (vm.error) { text = "预览失败"; cls = "pill bad"; }
    else if (vmx && running) { text = "VM 运行中"; cls = "pill ok"; }
    else if (vmx) { text = "VM 已建未启动"; cls = "pill warn"; }
    else if (vm.media && vm.media.ready) { text = "ISO 就绪 · VM 未建"; cls = "pill warn"; }
    ready.textContent = text;
    ready.className = cls;
    const kv = $("vmware");
    kv.textContent = "";
    const host = vm.host || {};
    const gates = vm.gates || {};
    const estimate = vm.estimate || {};
    const rows = [
      ["vmx", vmx ? "exists" : "missing"],
      ["运行", running ? "running" : "stopped"],
      ["可用内存", (host.available_memory_gb || 0) + " GB"],
      ["D: 可用", (host.d_free_gb || 0) + " GB"],
      ["门槛", (gates.memory_gate_gb || "-") + " GB / " + (gates.disk_gate_gb || "-") + " GB"],
      ["磁盘需求", (estimate.required_disk_gb || "-") + " GB"],
      ["ISO", vm.media && vm.media.ready ? "ready" : "未就位"],
    ];
    for (const [k, v] of rows) kv.append(el("b", "", k), el("span", "", v));
    const blocked = vm.blocked || [];
    $("vm-note").textContent = blocked.length
      ? "资源不足：" + blocked.map((b) => b.detail).join("；")
      : (vm.execute === false ? "只读预览：不会创建/启动/修改 VM。" : "-");
  }

  function renderIssues(state) {
    const items = state.issues || [];
    $("issue-count").textContent = items.length;
    const box = $("issues");
    box.textContent = "";
    if (!items.length) { box.appendChild(el("div", "note", "当前没有需要处理的错误")); return; }
    for (const issue of items) {
      const node = el("div", "issue " + (issue.severity || "warn"));
      const t = el("div", "t");
      t.append(el("b", "", issue.title || issue.code), el("span", "code", issue.code));
      node.append(t, el("div", "d", issue.detail || ""), el("div", "h", issue.hint || ""));
      box.appendChild(node);
    }
  }

  function renderLimits(state) {
    const limits = state.limits || {};
    const fps = Number(limits.max_fps || 0);
    const served = Number(limits.frames_served || 0);
    const cache = limits.cache || {};
    $("low-res").checked = !!limits.enabled;
    $("fps-label").textContent = "帧率上限 " + fps.toFixed(1) + " fps · 已出帧 " + served +
      " · 限流 " + (limits.frames_throttled || 0);
    $("fps-bar").style.width = Math.min(100, (served / Math.max(1, served + (limits.frames_throttled || 1))) * 100) + "%";
    const ratio = Number(cache.bytes || 0) / Math.max(1, Number(cache.max_bytes || 1));
    $("cache-label").textContent = "缓存 " + humanBytes(cache.bytes) + " / " + humanBytes(cache.max_bytes) +
      " · " + (cache.entries || 0) + " 帧 · 淘汰 " + (cache.evictions || 0);
    $("cache-bar").style.width = fmtPct(ratio);
    $("frame-counters").textContent = "ops " + JSON.stringify((state.session || {}).ops || {});
  }

  function renderFrameMeta(state) {
    const shot = state.shot || {};
    $("frame-meta").textContent = shot.width
      ? (shot.width + "×" + shot.height + " · " + humanBytes(shot.bytes))
      : "-";
    $("frame-source").textContent = "frame 来源：" + (shot.source || "-") +
      (shot.simulated ? "（合成）" : "");
    $("frame-hash").textContent = "sha256 " + (shot.sha256 || "-");
    if (state.connected) {
      $("frame-empty").style.display = $("shot").classList.contains("on") ? "none" : "grid";
    } else {
      $("frame-empty").style.display = "grid";
      $("frame-empty").textContent = state.mode === "browser_only"
        ? "BROWSER_ONLY：没有 Guest Agent，不显示伪造桌面"
        : "未连接客体 · 画面为空";
    }
  }

  function renderEvents(items) {
    for (const item of items || []) {
      if (!item || item.seq === undefined || item.seq <= lastSeq) continue;
      lastSeq = item.seq;
      const line = el("div", "line" + (String(item.event).includes("stop") ? " stop" :
                                      String(item.event).includes("connect") ? " ok" : ""));
      const t = el("span", "t", String(item.at || "").slice(11, 19) + " ");
      line.append(t, el("span", "", item.event + " " + JSON.stringify(item.payload || {})));
      $("log").appendChild(line);
      while ($("log").childElementCount > 220) $("log").removeChild($("log").firstChild);
    }
    $("log").scrollTop = $("log").scrollHeight;
  }

  function render(state) {
    current = state;
    renderChips(state);
    renderCapability(state);
    renderIdentity(state);
    renderOperation(state);
    renderAuthorization(state);
    renderLink(state);
    renderApps(state);
    renderTransfers(state);
    renderLayout(state);
    renderVmware(state);
    renderIssues(state);
    renderLimits(state);
    renderFrameMeta(state);
    renderEvents(state.events);
    const connected = state.connected;
    document.querySelectorAll('button[data-op="disconnect"], button[data-op="pause"], button[data-op="resume"], button[data-op="stop"]').forEach((b) => {
      b.disabled = !connected;
    });
  }

  async function loadState() {
    try {
      const data = await api("/api/state");
      render(data.state);
    } catch (err) {
      $("state").textContent = "面板失联";
      $("state").className = "chip stop";
    }
  }

  // ---- screenshot --------------------------------------------------------
  async function loadShot(force) {
    if (!current || !current.connected) return;
    const now = Date.now();
    const minGap = ((current.limits || {}).window_ms || 500);
    if (!force && now - shotAt < minGap) return;
    if (shotInflight) return;
    shotInflight = true;
    try {
      const res = await fetch("/api/shot?t=" + now, { cache: "no-store" });
      if (!res.ok) {
        let body = null;
        try { body = await res.json(); } catch (e) { /* ignore */ }
        const code = body && body.error && body.error.code;
        if (code === "RESOURCE_LIMIT") return;
        $("shot").classList.remove("on");
        $("frame-empty").style.display = "grid";
        $("frame-empty").textContent = code ? ("截图不可用：" + code) : "截图不可用";
        return;
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const old = $("shot").dataset.url;
      $("shot").src = url;
      $("shot").dataset.url = url;
      if (old) URL.revokeObjectURL(old);
      $("shot").classList.add("on");
      $("frame-empty").style.display = "none";
      shotAt = now;
      const source = res.headers.get("X-S08-Frame") || "-";
      const seq = res.headers.get("X-S08-Seq") || "-";
      const sha = res.headers.get("X-S08-Frame-Sha256") || "-";
      const sim = res.headers.get("X-S08-Simulated") === "1";
      $("frame-source").textContent = "frame 来源：" + source + (sim ? "（合成）" : "");
      $("frame-hash").textContent = "sha256 " + sha + " · seq " + seq;
      $("frame-meta").textContent = humanBytes(blob.size) + " · " + source;
    } catch (err) {
      localLog("shot error " + err, true);
    } finally {
      shotInflight = false;
    }
  }

  // ---- actions -----------------------------------------------------------
  function openModal(kind, payload) {
    pending = { kind, payload };
    $("modal-text").textContent = kind === "session"
      ? "授权动作：workspace.session.start。确认码只出现在启动工作台的终端；输入后才会建立会话。"
      : "授权动作：guest.app.launch（" + payload.app_id + "）。确认码只出现在启动工作台的终端。";
    $("modal").classList.remove("hidden");
    $("modal-code").value = "";
    $("modal-code").focus();
  }

  function closeModal() {
    $("modal").classList.add("hidden");
    pending = null;
    $("modal-code").value = "";
  }

  async function launchApp(appId) {
    try {
      const res = await act("launch-app", { app_id: appId });
      if (res.ok && res.result && res.result.needs_human_grant) {
        openModal("launch", { approval_id: res.result.approval.approval_id, app_id: appId });
      } else if (!res.ok) {
        localLog("launch failed " + (res.error && res.error.code), true);
      }
      await loadState();
    } catch (err) {
      localLog("launch error " + err, true);
    }
  }

  const handlers = {
    async connect() {
      const res = await act("request-session");
      if (res.ok) openModal("session", { approval_id: res.result.approval_id });
      else localLog("request failed " + (res.error && res.error.code), true);
      await loadState();
    },
    async disconnect() { await act("disconnect"); await loadState(); },
    async pause() { await act("pause"); await loadState(); await loadShot(true); },
    async resume() { await act("resume"); await loadState(); await loadShot(true); },
    async stop() { await act("stop"); await loadState(); },
    async refresh() { await act("refresh"); await loadState(); await loadShot(true); },
    async redetect() { await act("redetect"); await loadState(); },
    async "open-browser"() {
      const res = await act("open-browser");
      if (!res.ok) localLog("browser entry failed " + (res.error && res.error.code), true);
    },
    async "deploy-preview"() { await act("deploy-preview"); await loadState(); },
    async "demo-put"() {
      const res = await act("demo-put");
      if (!res.ok) localLog("put failed " + (res.error && res.error.code), true);
      await loadState();
    },
    async "demo-get"() {
      const res = await act("demo-get");
      if (!res.ok) localLog("get failed " + (res.error && res.error.code), true);
      await loadState();
    },
    async "reset-transfers"() { await act("reset-transfers"); await loadState(); },
    async "set-layout"() { await act("set-layout", { target: $("layout-target").value }); await loadState(); },
    async "apply-layout"() {
      const res = await act("apply-layout", { target: $("layout-target").value });
      if (!res.ok) localLog("layout failed " + (res.error && res.error.code), true);
      await loadState();
    },
  };

  document.querySelectorAll("button[data-op]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const op = btn.dataset.op;
      const fn = handlers[op];
      if (!fn) return;
      btn.disabled = true;
      try { await fn(); }
      catch (err) { localLog(op + " error " + err, true); }
      finally { btn.disabled = false; }
    });
  });

  $("low-res").addEventListener("change", async () => {
    await act("set-low-resource", { enabled: $("low-res").checked });
    await loadState();
  });

  $("shot-width").addEventListener("change", async () => {
    await act("set-width", { width: Number($("shot-width").value) });
    await loadState();
    await loadShot(true);
  });

  $("modal-submit").addEventListener("click", async () => {
    if (!pending) return;
    const code = ($("modal-code").value || "").trim();
    if (code.length !== 6) return;
    $("modal-submit").disabled = true;
    try {
      const res = pending.kind === "session"
        ? await act("grant-connect", { approval_id: pending.payload.approval_id, code })
        : await act("grant-launch", { approval_id: pending.payload.approval_id, code,
                                      app_id: pending.payload.app_id });
      if (!res.ok) {
        localLog("grant failed " + (res.error && res.error.code), true);
        return;
      }
      closeModal();
      await loadState();
      await loadShot(true);
    } catch (err) {
      localLog("grant error " + err, true);
    } finally {
      $("modal-submit").disabled = false;
    }
  });

  $("modal-cancel").addEventListener("click", closeModal);
  $("modal-code").addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") $("modal-submit").click();
  });

  // ---- live log ----------------------------------------------------------
  try {
    const stream = new EventSource("/api/events");
    stream.addEventListener("log", (ev) => {
      $("live").classList.remove("off");
      try { renderEvents([JSON.parse(ev.data)]); } catch (e) { /* ignore */ }
    });
    stream.onerror = () => $("live").classList.add("off");
  } catch (e) {
    $("live").classList.add("off");
  }

  // ---- loops -------------------------------------------------------------
  loadState().then(() => loadShot(true));
  setInterval(loadState, 1800);
  setInterval(() => {
    if (document.visibilityState !== "visible") return;
    loadShot(false);
  }, 700);
})();

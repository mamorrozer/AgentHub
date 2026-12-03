(() => {
  const $ = (id) => document.getElementById(id);
  async function api(path, options) {
    const res = await fetch(path, Object.assign({ cache: "no-store" }, options || {}));
    if (!res.ok) throw new Error("HTTP " + res.status);
    return res.json();
  }
  function act(op) {
    return api("/api/action", { method: "POST",
      headers: { "Content-Type": "application/json", "X-S08-Workspace": "1" },
      body: JSON.stringify({ op }) });
  }
  function check(name, ok, note) {
    const box = document.createElement("div");
    box.className = "check";
    const t = document.createElement("div");
    t.className = "t";
    const dot = document.createElement("span");
    dot.className = "dot " + (ok === true ? "ok" : ok === null ? "warn" : "bad");
    const label = document.createElement("span");
    label.textContent = name;
    t.append(dot, label);
    const n = document.createElement("div");
    n.className = "note";
    n.textContent = note || "";
    box.append(t, n);
    return box;
  }
  function render(state) {
    $("mode").textContent = "mode: " + state.mode;
    $("at").textContent = "at: " + String(state.at || "").slice(11, 19);
    $("cap").textContent = state.label || "-";
    const checks = (state.capability || {}).checks || {};
    const box = $("checks");
    box.textContent = "";
    box.append(
      check("VM 存在", checks.vm && checks.vm.vmx_exists, "vmx"),
      check("VM 运行", checks.vm && checks.vm.running, "vmrun"),
      check("host-only 网络", checks.network && checks.network.host_only_assigned, "192.168.36.1"),
      check("TCP 8770", checks.network && checks.network.tcp_reachable, "Guest Agent"),
      check("TLS / SPKI pin", checks.tls && checks.tls.pin_match, "pin"),
      check("证书一致", checks.cert && checks.cert.local_pin_match, "cert ↔ pin")
    );
    const matrix = $("matrix");
    matrix.textContent = "";
    const rows = [["模式", state.mode], ["标签", state.label],
                  ["可连接", (state.capability || {}).can_connect ? "yes" : "no"],
                  ["浏览器入口", (state.capability || {}).browser_entry ? "enabled" : "disabled"],
                  ["工作台", (state.panel || {}).url || "-"]];
    for (const [k, v] of rows) {
      const b = document.createElement("b"); b.textContent = k;
      const s = document.createElement("span"); s.textContent = String(v);
      matrix.append(b, s);
    }
    const issues = $("issues");
    issues.textContent = "";
    for (const issue of state.issues || []) {
      const node = document.createElement("div");
      node.className = "issue " + (issue.severity || "warn");
      const t = document.createElement("div"); t.className = "t";
      const b = document.createElement("b"); b.textContent = issue.title || issue.code;
      const c = document.createElement("span"); c.className = "code"; c.textContent = issue.code;
      t.append(b, c);
      const d = document.createElement("div"); d.className = "d"; d.textContent = issue.detail || "";
      const h = document.createElement("div"); h.className = "h"; h.textContent = issue.hint || "";
      node.append(t, d, h);
      issues.appendChild(node);
    }
    const vm = state.vmware || {};
    $("vm").textContent = "VMware 预览：vmx=" + ((vm.status || {}).vmx_exists ? "exists" : "missing") +
      " · 可用内存 " + ((vm.host || {}).available_memory_gb || 0) + " GB" +
      " · D: " + ((vm.host || {}).d_free_gb || 0) + " GB" +
      " · ISO " + ((vm.media || {}).ready ? "ready" : "未就位") +
      " · " + ((vm.blocked || []).length ? ("资源不足：" + vm.blocked.map((x) => x.detail).join("；")) : "无阻塞");
  }
  async function load() {
    try {
      const data = await api("/api/state");
      render(data.state);
    } catch (err) {
      $("cap").textContent = "面板失联";
    }
  }
  $("refresh").addEventListener("click", load);
  $("redetect").addEventListener("click", async () => { await act("redetect"); await load(); });
  $("preview").addEventListener("click", async () => { await act("deploy-preview"); await load(); });
  $("open-full").addEventListener("click", () => { location.href = "/"; });
  load();
  setInterval(load, 2500);
})();

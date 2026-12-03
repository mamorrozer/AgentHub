/* AgentHub P03 — 使用首页。
   只渲染服务端事实（/api/l05/ux/overview），不推断版本、不虚构状态。 */
(() => {
  "use strict";

  const $ = (s, r = document) => r.querySelector(s);
  const esc = (v) => String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const LS_PROJECT = "agenthub.ux.project";
  const state = { boot: null, doc: null, project: "", busy: false, doctor: null };

  async function api(path, options = {}) {
    const init = { method: options.method || "GET", credentials: "same-origin", headers: {} };
    if (state.boot && state.boot.security && state.boot.security.state_token) {
      init.headers["X-L05-Token"] = state.boot.security.state_token;
    }
    if (options.body) {
      init.method = "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    const res = await fetch(path, init);
    let doc = null;
    try { doc = await res.json(); } catch (e) { doc = { ok: false, error: "响应不是 JSON" }; }
    if (!res.ok || !doc.ok) {
      const err = new Error(doc.error || ("HTTP " + res.status));
      err.code = doc.code || ("HTTP_" + res.status);
      throw err;
    }
    return doc.data;
  }

  function toast(message, kind = "ok") {
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.textContent = message;
    document.body.appendChild(el);
    setTimeout(() => el.classList.add("show"), 16);
    setTimeout(() => { el.classList.remove("show"); setTimeout(() => el.remove(), 240); }, 3600);
  }

  const chip = (t, tone = "") => `<span class="chip ${tone}">${esc(t)}</span>`;
  const kv = (k, v) => `<div class="ux-fact"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div></div>`;

  function syncClock() {
    const d = new Date();
    $("#clock").textContent = d.toTimeString().slice(0, 8);
  }

  function fillProjects(doc) {
    const sel = $("#projectSelect");
    const items = (doc.projects && doc.projects.items) || [];
    sel.innerHTML = items.length
      ? items.map((p) => `<option value="${esc(p.id || p.path)}">${esc(p.name)}</option>`).join("")
      : `<option value="">（还没有项目）</option>`;
    if (state.project && items.some((p) => (p.id || p.path) === state.project)) sel.value = state.project;
    else if (items[0]) state.project = items[0].id || items[0].path;
    try { if (state.project) localStorage.setItem("agenthub.l05.project", state.project); } catch (e) {}
  }

  // ---------------------------------------------------------------- blocks
  function bannerBlock(banners) {
    if (!banners || !banners.length) return "";
    return banners.map((b) => `<div class="banner ${b.level === "warn" ? "fixture" : "partial"}"
      style="margin:0 0 10px"><span><b>${esc(b.title)}</b> — ${esc(b.detail)}</span></div>`).join("");
  }

  function heroBlock(d) {
    const id = d.identity, run = d.runtime, cost = d.cost || {};
    const stateText = { RUNNING: "运行中", STOPPED: "未运行", STARTING_OR_STALE: "进程在但端口无响应" }[run.state] || run.state;
    return `<div class="ux-hero">
      <div class="panel">
        <div class="panel-head">
          <h3>当前运行版本</h3>
          ${chip("build " + id.build_id, "blue")}
          ${chip("可用性层 " + (d.ux_version || "?"), "mint")}
        </div>
        <div class="row" style="gap:12px;flex-wrap:wrap">
          <div style="font-family:var(--mono);font-size:28px;font-weight:600;letter-spacing:-.5px">${esc(id.version)}</div>
          ${chip(id.channel, id.channel === "release" ? "mint" : "amber")}
          ${chip(id.identity_state === "STRONG" ? "VERSION.json" : "弱身份", id.identity_state === "STRONG" ? "mint" : "amber")}
          <span class="status ${run.running ? "live" : "unknown"}"><i class="dot"></i>控制台 ${esc(stateText)}</span>
        </div>
        <div class="ux-facts">
          ${kv("程序根", id.app_root)}
          ${kv("数据根", id.data_root)}
          ${kv("控制台数据", id.l05_data_root)}
          ${kv("控制台地址", run.url)}
          ${kv("PID / 启动", (run.pid || "-") + " · " + (run.started_at || "-"))}
          ${kv("解释器", id.interpreter + " · Python " + id.python)}
        </div>
        <div class="ux-actions">
          ${run.running
            ? `<button class="btn btn-primary" data-act="open-console">打开控制台</button>
               <button class="btn" data-act="restart">重启</button>
               <button class="btn btn-danger" data-act="stop">停止</button>`
            : `<button class="btn" data-act="open-console" disabled title="控制台未运行">打开控制台</button>
               <button class="btn btn-primary" data-act="start-hint">启动</button>`}
          <button class="btn" data-act="doctor">运行体检</button>
          <button class="btn btn-ghost" data-act="open-workspace">独立窗口打开工作空间</button>
        </div>
        <div class="hint" style="margin-top:10px">
          命令行等价：<span class="code">agenthub.cmd start | stop | restart | doctor | status</span>
        </div>
      </div>
      <div class="panel">
        <div class="panel-head"><h3>开始清单</h3><span class="hint">每次打开都重新核对</span></div>
        ${(d.start_here || []).map((s) => `<div class="check ${s.done ? "done" : ""}">
          <div class="mark">${s.done ? "✓" : "○"}</div>
          <div class="body"><div class="t">${esc(s.title)}</div><div class="d">${esc(s.detail)}</div></div>
        </div>`).join("")}
        <div class="ux-cmd" style="margin-top:14px">
          <code>低成本模式：${cost.available ? (cost.enabled ? "开启" : "关闭") : "未集成"}</code>
          <button class="btn btn-sm" data-act="cost-toggle" ${cost.switchable ? "" : "disabled"}>切换</button>
        </div>
        <div class="hint" style="margin-top:8px">${esc(cost.note || "")}</div>
      </div>
    </div>
    <div class="panel" id="doctorPanel" style="margin-top:16px" hidden></div>`;
  }

  function projectsBlock(d) {
    const p = d.projects || {};
    const guide = p.guide || {};
    const items = (p.items || []).map((it) => `<div class="ux-row">
        <div><div class="t">${esc(it.name)} <span class="ux-tag">${it.steps.done}/${it.steps.total} 完成</span></div>
          <div class="s">${esc(it.goal || "（未写目标）")}</div></div>
        <div class="row" style="gap:6px">
          ${it.steps.failed ? chip(it.steps.failed + " 失败", "red") : ""}
          <button class="btn btn-sm" data-act="use-project" data-path="${esc(it.id || it.path)}">使用</button>
        </div>
      </div>`).join("");
    return `<div class="panel">
      <div class="panel-head"><h3>项目</h3><span class="hint">${p.count} 个 · ${esc(p.root)}</span></div>
      ${items || `<div class="ux-empty">还没有项目：在下面写一句目标就能创建。</div>`}
      <div class="ux-form">
        <div class="field"><span>新建：一句话目标</span>
          <input id="newGoal" placeholder="例如：修复定价折扣顺序并补一张回归用例"></div>
        <button class="btn btn-primary" data-act="create">创建项目</button>
      </div>
      <div class="ux-form">
        <div class="field"><span>导入：已有目录</span>
          <input id="importPath" placeholder="D:\\code\\my-repo"></div>
        <div class="field" style="flex:0 0 130px"><span>方式</span>
          <select id="importMode"><option value="copy">copy 复制</option>
            <option value="link">link 原地登记</option></select></div>
        <button class="btn" data-act="import">导入</button>
      </div>
      <div class="hint" style="margin-top:10px">${esc((guide.create || {}).detail || "")}</div>
    </div>`;
  }

  function clientsBlock(d) {
    const c = d.clients || {};
    const rows = (c.items || []).map((it) => `<div class="ux-row">
        <div><div class="t">${esc(it.name)} ${it.verified ? chip("已验证", "mint") : chip("未验证", "grey")}</div>
          <div class="s">${esc(it.readiness)} · 凭据 ${esc(it.auth)} · 计费 ${esc(it.billing)}</div></div>
        <div class="right">${it.gates && it.gates.real_model_request
          ? `<span class="ux-tag">${esc(it.gates.real_model_request)}</span>` : ""}</div>
      </div>`).join("");
    const steps = (c.wizard || []).map((w) => `<div class="check">
        <div class="mark">${w.id === "credential" ? "🔒" : "→"}</div>
        <div class="body"><div class="t">${esc(w.title)}</div><div class="d">${esc(w.detail)}</div>
          ${w.command ? `<div class="ux-cmd"><code>${esc(w.command)}</code>
            <button class="btn btn-sm" data-copy="${esc(w.command)}">复制</button></div>` : ""}
        </div></div>`).join("");
    return `<div class="panel">
      <div class="panel-head"><h3>AI 客户端</h3>
        <span class="hint">来源 ${esc(c.source)} · 已安装 ${esc(c.installed)} · 已验证 ${esc(c.execution_verified)}</span></div>
      ${rows || `<div class="ux-empty">${esc(c.fix || "没有客户端清单")}</div>`}
      <div class="notice" style="margin-top:12px">${esc(c.panel_rule || "")}</div>
      <div style="margin-top:12px">${steps}</div>
    </div>`;
  }

  function remoteBlock(d) {
    const r = d.remote || {};
    const pending = r.pending || 0;
    const rows = (r.items || []).map((it) => `<div class="ux-row">
        <div><div class="t">${esc(it.task_id || "")} ${chip(it.kind || "", it.expired ? "amber" : "purple")}</div>
          <div class="s">${esc(it.summary || it.goal || "")}</div>
          <div class="s">投稿 ${esc(it.submitted_by || "-")} · 收到 ${esc(it.received_at || "-")} · 到期 ${esc(it.expires_at || "-")}</div></div>
      </div>`).join("");
    return `<div class="panel">
      <div class="panel-head"><h3>远程草稿</h3>
        ${pending ? chip(pending + " 条待审批", "amber") : chip("无待审批", "mint")}</div>
      ${rows || `<div class="ux-empty">${esc(r.note || "没有远程草稿。")}</div>`}
      <div class="ux-cmd"><code>${esc(r.approve_command || "agenthub-admin.cmd task-approve <task-id>")}</code>
        <button class="btn btn-sm" data-copy="${esc(r.approve_command || "")}">复制</button></div>
      <div class="warnbox" style="margin-top:10px">${esc(r.panel_policy || "面板不提供批准入口。")}</div>
    </div>`;
  }

  function workflowsBlock(d) {
    const w = d.workflows || {};
    const cards = (w.items || []).map((it) => `<div class="flow-card">
        <div class="row" style="justify-content:space-between">
          <h4>${esc(it.title)}</h4>
          ${chip(it.status === "ready" ? "可用" : "未集成", it.status === "ready" ? "mint" : "grey")}
        </div>
        <div class="why">${esc(it.summary)}</div>
        <div class="stages">${(it.stages || []).map((s, i) =>
          chip((i + 1) + ". " + s, "blue")).join("")}</div>
        <div class="why">适合：${esc(it.choose_when)}</div>
        <div class="foot">
          <a class="btn btn-sm" href="${esc(it.start_url)}">打开入口</a>
          <span class="ux-tag">${esc(it.template)}</span>
        </div>
      </div>`).join("");
    return `<div class="panel" style="margin-top:16px">
      <div class="panel-head"><h3>四个工作流</h3><span class="hint">来源 ${esc(w.source)} · 选模板只预填目标</span></div>
      <div class="ux-grid-3">${cards}</div>
      <div class="hint" style="margin-top:10px">${esc(w.policy || "")}</div>
    </div>`;
  }

  function taskBlock(d) {
    const t = d.task;
    if (!t) {
      return `<div class="panel"><div class="panel-head"><h3>任务与交付报告</h3></div>
        <div class="ux-empty">先选择一个项目。</div></div>`;
    }
    if (t.error) {
      return `<div class="panel"><div class="panel-head"><h3>任务与交付报告</h3></div>
        <div class="warnbox">${esc(t.error)}</div></div>`;
    }
    const c = t.counts || {};
    const fails = (t.failures || []).map((f) => `<div class="ux-row">
        <div><div class="t">${esc(f.step_id)} ${esc(f.title)}</div>
          <div class="s">${esc(f.reason_code)} ${esc(f.error)}</div>
          <div class="s" style="color:#ffd79b">修复：${esc(f.fix.label)} — ${esc(f.fix.action)}</div></div>
        <div>${chip("失败", "red")}</div>
      </div>`).join("");
    return `<div class="panel">
      <div class="panel-head"><h3>任务与交付报告</h3>
        <span class="hint">${esc(t.name)} · ${c.done}/${c.total} 完成 · ${c.failed} 失败</span></div>
      ${fails || `<div class="ux-empty">没有失败步骤。</div>`}
      <div class="ux-actions" style="margin-top:12px">
        <button class="btn" data-act="report">生成精简交付报告</button>
      </div>
      <div id="reportBox" style="margin-top:12px" hidden></div>
    </div>`;
  }

  function workspaceBlock(d) {
    const vm = (d.workspace || {}).vm || {};
    const b = (vm.browser || {});
    const services = (vm.services || []).map((s) => chip(s.name + " " + s.state,
      s.state === "RUNNING" ? "mint" : "grey")).join(" ");
    return `<div class="panel">
      <div class="panel-head"><h3>工作空间 / VM</h3>
        ${vm.ready ? chip("真实 VM 就绪", "mint") : chip("真实 VM 未就绪", "amber")}</div>
      <div class="ux-row"><div>
        <div class="t">${esc(vm.detail || "")}</div>
        <div class="s">VMware：${vm.vmware && vm.vmware.installed ? esc(vm.vmware.path) : "未检测到"} · 定义 ${(vm.vmx || []).length} 个 · 授权会话 ${vm.authorized_session ? "有" : "无"}</div>
        <div class="s">${services}</div>
      </div></div>
      <div class="ux-row"><div>
        <div class="t">浏览器轻量模式 ${b.available ? chip("可用", "mint") : chip("不可用", "grey")}</div>
        <div class="s">${esc(b.detail || "")}</div>
        <div class="s">${esc(b.url || "")}</div>
      </div><button class="btn btn-sm" data-act="open-workspace">独立窗口打开</button></div>
      <div class="hint" style="margin-top:8px">${esc(vm.note || "")}</div>
    </div>`;
  }

  function updateBlock(d) {
    const u = d.update || {};
    const rows = (u.items || []).map((i) => `<div class="ux-row">
        <div><div class="t">${esc(i.name)} <span class="ux-tag">${i.exists ? i.files + " 文件" : "未创建"}</span></div>
          <div class="s">${esc(i.path)}</div></div>
        <div>${i.exists ? chip("保留", "mint") : chip("待创建", "grey")}</div>
      </div>`).join("");
    return `<div class="panel">
      <div class="panel-head"><h3>更新保护</h3><span class="hint">升级前看一眼</span></div>
      ${rows}
      <div class="notice" style="margin-top:12px">${esc(u.note || "")}</div>
      <div class="ux-cmd"><code>agenthub.cmd update-check --snapshot</code>
        <button class="btn btn-sm" data-copy="agenthub.cmd update-check --snapshot">复制</button></div>
    </div>`;
  }

  function render(doc) {
    state.doc = doc;
    const railMeta = `${doc.identity.version} · ${doc.identity.build_id}`;
    $("#railMeta").textContent = railMeta;
    $("#view").innerHTML = `<div class="stack">
      ${bannerBlock(doc.banners)}
      ${heroBlock(doc)}
      <div class="ux-grid">${projectsBlock(doc)}${clientsBlock(doc)}</div>
      <div class="ux-grid">${remoteBlock(doc)}${taskBlock(doc)}</div>
      ${workflowsBlock(doc)}
      <div class="ux-grid">${workspaceBlock(doc)}${updateBlock(doc)}</div>
    </div>`;
    fillProjects(doc);
    if (state.doctor) renderDoctor(state.doctor, doc);
  }

  function renderDoctor(d, doc) {
    const panel = $("#doctorPanel");
    if (!panel) return;
    const tone = { OK: "mint", WARN: "amber", FAIL: "red" }[d.status] || "grey";
    panel.hidden = false;
    panel.innerHTML = `<div class="panel-head"><h3>体检结果</h3>
        ${chip(d.status + " · OK " + d.counts.OK + " / WARN " + d.counts.WARN + " / FAIL " + d.counts.FAIL, tone)}
        <button class="btn btn-sm" data-act="doctor">重新运行</button></div>
      ${d.checks.map((c) => `<div class="doctor-row">
        <div>${chip(c.status, { OK: "mint", WARN: "amber", FAIL: "red" }[c.status] || "grey")}</div>
        <div>${esc(c.label)}</div>
        <div>${esc(c.detail)}${c.status !== "OK" && c.fix ? `<div class="fix">修复：${esc(c.fix)}</div>` : ""}</div>
      </div>`).join("")}
      <div class="hint" style="margin-top:10px">${esc((doc.identity || {}).data_root || "")}</div>`;
  }

  // ---------------------------------------------------------------- actions
  async function post(action, payload = {}) {
    if (state.busy) throw new Error("上一个操作还没结束");
    state.busy = true;
    try {
      const res = await api("/api/l05/ux/action", { method: "POST", body: Object.assign({ action }, payload) });
      if (res && res.ok === false) throw new Error(res.error || res.fix || "操作失败");
      toast(res.message || "已完成", "ok");
      return res;
    } finally {
      state.busy = false;
    }
  }

  async function load(opts = {}) {
    const qs = state.project ? "?project=" + encodeURIComponent(state.project) : "";
    try {
      state.doc = await api("/api/l05/ux/overview" + qs);
      render(state.doc);
      if (!opts.keepDoctor) state.doctor = null;
    } catch (err) {
      $("#view").innerHTML = `<div class="panel"><div class="warnbox"><b>读取失败</b> · ${esc(err.message)}
        <div class="hint" style="margin-top:8px">运行 agenthub.cmd doctor 查看具体原因。</div></div></div>`;
    }
  }

  async function onClick(ev) {
    const copy = ev.target.closest("[data-copy]");
    if (copy) {
      const text = copy.dataset.copy;
      try { await navigator.clipboard.writeText(text); toast("已复制命令"); }
      catch (e) {
        const box = document.createElement("textarea");
        box.value = text; document.body.appendChild(box); box.select();
        document.execCommand("copy"); box.remove(); toast("已复制命令");
      }
      return;
    }
    const el = ev.target.closest("[data-act]");
    if (!el) return;
    const act = el.dataset.act;
    try {
      if (act === "start-hint") {
        toast("在项目外的任意终端运行：agenthub.cmd start", "info");
        return;
      }
      if (act === "restart") {
        await post("restart");
        toast("控制台将在约 3 秒后重启，本页会自动刷新", "info");
        setTimeout(() => location.reload(), 5000);
        return;
      }
      if (act === "stop") {
        if (!confirm("停止控制台？界面会断开，数据不受影响。")) return;
        await post("stop");
        return;
      }
      if (act === "open-console") { await post("open", { view: "home" }); return; }
      if (act === "open-workspace") { await post("open-workspace"); return; }
      if (act === "cost-toggle") {
        const cost = (state.doc && state.doc.cost) || {};
        await post("cost-mode", { enabled: !cost.enabled });
        await load({ keepDoctor: true });
        return;
      }
      if (act === "doctor") {
        state.doctor = await api("/api/l05/ux/doctor");
        renderDoctor(state.doctor, state.doc);
        toast("体检完成");
        return;
      }
      if (act === "use-project") {
        state.project = el.dataset.path;
        localStorage.setItem(LS_PROJECT, state.project);
        await load();
        return;
      }
      if (act === "create") {
        const goal = ($("#newGoal") || {}).value || "";
        if (!goal.trim()) { toast("先写一句目标", "err"); return; }
        const res = await api("/api/l05/ux/action", { method: "POST", body: { action: "project-create", goal } });
        if (res && res.ok === false) throw new Error(res.error || "创建失败");
        toast((res && res.message) || "已创建");
        await bootFlow();
        return;
      }
      if (act === "import") {
        const source = ($("#importPath") || {}).value || "";
        if (!source.trim()) { toast("先填目录", "err"); return; }
        const mode = ($("#importMode") || {}).value || "copy";
        const res = await api("/api/l05/ux/action", { method: "POST", body: { action: "project-import", path: source, mode } });
        if (res && res.ok === false) throw new Error(res.error || "导入失败");
        toast((res && res.message) || "已导入");
        await bootFlow();
        return;
      }
      if (act === "report") {
        const res = await api("/api/l05/ux/report" + (state.project ? "?project=" + encodeURIComponent(state.project) : ""));
        const box = $("#reportBox");
        box.hidden = false;
        box.innerHTML = `<pre class="ux-pre">${esc(res.report.report_md)}</pre>
          <div class="hint" style="margin-top:8px">已保存 ${esc(res.report.path || "")}</div>`;
        toast("报告已生成");
        return;
      }
      if (act === "refresh") { await load(); return; }
    } catch (err) {
      toast(err.message, "err");
    }
    if (act !== "doctor" && act !== "use-project" && act !== "report") {
      try { await load({ keepDoctor: true }); } catch (e) { /* toast already shown */ }
    }
  }

  async function bootFlow() {
    state.boot = await api("/api/l05/bootstrap");
    const fromUrl = new URLSearchParams(location.search).get("project");
    if (fromUrl) state.project = fromUrl;
    else if (!state.project) state.project = localStorage.getItem(LS_PROJECT) || "";
    await load();
    const items = (state.doc.projects && state.doc.projects.items) || [];
    if (state.project && !items.some((p) => (p.id || p.path) === state.project)) {
      state.project = items[0] ? (items[0].id || items[0].path) : "";
      localStorage.setItem(LS_PROJECT, state.project);
      await load();
    }
  }

  document.addEventListener("DOMContentLoaded", async () => {
    syncClock(); setInterval(syncClock, 1000);
    $("#projectSelect").addEventListener("change", async (e) => {
      state.project = e.target.value;
      localStorage.setItem(LS_PROJECT, state.project);
      await load();
    });
    $("#btnRefresh").addEventListener("click", () => load({ keepDoctor: true }));
    document.addEventListener("click", onClick);
    try { await bootFlow(); }
    catch (err) {
      $("#view").innerHTML = `<div class="panel"><div class="warnbox">无法读取 bootstrap：${esc(err.message)}
        <div class="hint" style="margin-top:8px">控制台可能刚重启，刷新页面即可。</div></div></div>`;
    }
  });
})();

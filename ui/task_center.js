/* AgentHub · AI 协作任务中心 (S02)
 *
 * Read-only aggregation of the N02 ledger, N02 inbox drafts, N04 engineering
 * workflows and outbox artefacts.  The only writes this page performs are:
 *   - N02 draft files (through the task centre module, never by hand)
 *   - task centre plan / staged / request / report files
 * There is no call path to approve, run, reject, reconcile, repair or grant.
 */
(() => {
  "use strict";

  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const esc = (v) => String(v === null || v === undefined ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

  const app = {
    boot: null,
    token: "",
    view: "overview",
    collection: null,
    detail: null,
    selected: null,          // {source, task_id}
    form: null,
    composed: null,
    filters: { source: "", state: "", project: "", client: "", template: "", q: "", stale: false },
    batch: false,
    batchRows: [],
  };

  // ---------------------------------------------------------------- transport
  async function apiGet(path, params) {
    const q = new URLSearchParams();
    Object.entries(params || {}).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") q.set(k, v);
    });
    const url = path + (q.toString() ? "?" + q.toString() : "");
    const res = await fetch(url, { credentials: "same-origin" });
    let doc;
    try { doc = await res.json(); } catch (e) { throw new Error("网关返回非 JSON（HTTP " + res.status + "）"); }
    if (!doc.ok) throw new ApiError(doc.error || "请求失败", doc.code || "HTTP_" + res.status);
    return doc.data;
  }

  async function apiPost(action, payload) {
    const res = await fetch("/api/taskcenter/action", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-L05-Token": app.token },
      body: JSON.stringify({ action, payload: payload || {} }),
    });
    let doc;
    try { doc = await res.json(); } catch (e) { throw new Error("网关返回非 JSON（HTTP " + res.status + "）"); }
    if (!doc.ok) throw new ApiError(doc.error || "请求失败", doc.code || "HTTP_" + res.status);
    return doc.data;
  }

  class ApiError extends Error {
    constructor(message, code) {
      super(message);
      this.code = code;
    }
  }

  // A deliberately small markdown renderer: headings, bullet lists, pipe
  // tables and inline code only.  It renders the report the module wrote, not
  // arbitrary remote content.
  function md(text) {
    const lines = String(text || "").split("\n");
    const out = [];
    let table = null;
    let list = null;
    const flushTable = () => {
      if (table) { out.push("<table>" + table.join("") + "</table>"); table = null; }
    };
    const flushList = () => {
      if (list) { out.push("<ul>" + list.join("") + "</ul>"); list = null; }
    };
    const inline = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    for (const raw of lines) {
      const line = raw.replace(/\r/g, "");
      if (/^\|/.test(line)) {
        flushList();
        const cells = line.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
        if (cells.every((c) => /^:?-{2,}:?$/.test(c))) continue;
        const tag = table && table.length ? "td" : "th";
        table = table || [];
        table.push("<tr>" + cells.map((c) => "<" + tag + ">" + inline(c) + "</" + tag + ">").join("") + "</tr>");
        continue;
      }
      flushTable();
      if (!line.trim()) { flushList(); continue; }
      if (/^#/.test(line)) {
        flushList();
        const level = line.match(/^#+/)[0].length;
        out.push((level <= 1 ? "<h2>" : "<h3>") + inline(line.replace(/^#+\s*/, "")) + (level <= 1 ? "</h2>" : "</h3>"));
        continue;
      }
      if (/^[-*] /.test(line)) { list = list || []; list.push("<li>" + inline(line.slice(2)) + "</li>"); continue; }
      flushList();
      out.push("<p>" + inline(line.replace(/^>\s*/, "")) + "</p>");
    }
    flushTable();
    flushList();
    return out.join("");
  }

  function toast(text, isError) {
    let el = $(".toast");
    if (!el) {
      el = document.createElement("div");
      el.className = "toast";
      document.body.appendChild(el);
    }
    el.textContent = text;
    el.classList.toggle("err", !!isError);
    el.classList.add("show");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 2600);
  }

  async function copy(text) {
    try {
      await navigator.clipboard.writeText(text);
      toast("已复制到剪贴板");
    } catch (e) {
      toast("复制失败，请手动选择", true);
    }
  }

  function banner(text) {
    const el = $("#banner");
    if (!text) { el.hidden = true; el.textContent = ""; return; }
    el.hidden = false;
    el.textContent = text;
  }

  function setView(view) {
    app.view = view;
    $$("#nav .nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    ["overview", "form", "reports", "plans", "about"].forEach((name) => {
      $("#view-" + name).hidden = name !== view;
    });
    const titles = {
      overview: ["任务总览", "远程草稿、待审批、运行中、完成、失败与 UNCERTAIN 的统一视图（只读聚合 N02 账本与 N04 工程工作流）"],
      form: ["新建草稿", "四类草稿：快速修复 / 并行开发 / 软件测试 / 发行准备；支持批量、依赖、优先级与 Worker 偏好"],
      reports: ["报告与交接", "精简报告、完整报告、SHA-256 产物索引，以及可直接交给下一个 AI 对话的交接文本"],
      plans: ["批次与暂存", "任务中心的批量计划文件与尚未投递的暂存草稿"],
      about: ["边界说明", "这个页面能做什么、不会做什么"],
    }[view];
    $("#page-title").textContent = titles[0];
    $("#page-sub").textContent = titles[1];
    if (view === "form") loadForm();
    if (view === "plans") loadPlans();
    syncUrl();
  }

  function syncUrl() {
    const q = new URLSearchParams();
    q.set("view", app.view);
    if (app.filters.source) q.set("source", app.filters.source);
    if (app.filters.state) q.set("state", app.filters.state);
    if (app.selected) q.set("task", app.selected.source + "::" + app.selected.task_id);
    history.replaceState(null, "", "/task_center.html?" + q.toString());
  }

  function shortTime(value) {
    if (!value) return "—";
    const text = String(value);
    const date = new Date(text);
    if (Number.isNaN(date.getTime())) return text;
    const pad = (part) => String(part).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
      `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }

  // ------------------------------------------------------------------ boot
  async function boot() {
    try {
      app.boot = await apiGet("/api/l05/bootstrap");
      app.token = (app.boot.security || {}).state_token || "";
    } catch (e) {
      banner("无法读取网关会话状态：" + e.message + "（页面仍可只读浏览，写入按钮会失败）");
    }
    const params = new URLSearchParams(location.search);
    if (params.get("view")) app.view = params.get("view");
    if (params.get("source")) app.filters.source = params.get("source");
    if (params.get("state")) app.filters.state = params.get("state");
    const taskParam = params.get("task") || "";
    if (taskParam.includes("::")) {
      const [source, ...rest] = taskParam.split("::");
      app.selected = { source, task_id: rest.join("::") };
    }
    const src = $("#source-select");
    src.addEventListener("change", () => {
      app.filters.source = src.value;
      app.selected = null;
      loadOverview();
    });
    $("#btn-refresh").addEventListener("click", () => {
      if (app.view === "overview") loadOverview(true);
      if (app.view === "form") loadForm(true);
      if (app.view === "plans") loadPlans();
    });
    $$("#nav .nav-item").forEach((btn) => btn.addEventListener("click", () => setView(btn.dataset.view)));
    wireFilters();
    wireForm();
    wireReports();
    await loadOverview();
    setView(app.view);
    if (app.selected) selectTask(app.selected.source, app.selected.task_id);
    else placeholderDetail();
    const auto = params.get("auto");
    if (auto) {
      if (app.view === "reports") {
        $("#report-scope").value = ["concise", "full", "index"].includes(auto) ? auto : "concise";
        $("#btn-report").click();
        $("#btn-handoff-all").click();
      }
      if (app.view === "plans") loadPlans();
    }
  }

  function placeholderDetail() {
    $("#detail").innerHTML = `
      <h3>任务详情</h3>
      <div class="sub">点击左侧任意一行，查看该任务的模型、客户端、工作区、版本、预算、DAG 步骤、失败原因、产物哈希与审批摘要。</div>
      <dl class="kv">
        <dt>只读</dt><dd>所有数据来自 N02 账本与 N04 工程工作流；本页不复制账本。</dt>
        <dt>审批</dt><dd>批准与执行只能在本地 agenthub-admin.cmd 完成；这里只展示摘要并可复制命令。</dd>
        <dt>取消</dt><dd>“写入取消请求”只写 requests/ 下的请求文件，不改变任务状态。</dd>
      </dl>
      <h4>失败任务示例</h4>
      <div class="hint">在左侧 FAILED 卡片点一下可只看失败任务；选中后能看到失败步骤、reason_code、日志建议与修复命令（仅供复制）。</div>`;
  }

  // -------------------------------------------------------------- overview
  function wireFilters() {
    let timer = null;
    $("#f-q").addEventListener("input", (ev) => {
      clearTimeout(timer);
      timer = setTimeout(() => { app.filters.q = ev.target.value.trim(); loadOverview(); }, 260);
    });
    $("#f-project").addEventListener("change", (ev) => { app.filters.project = ev.target.value; loadOverview(); });
    $("#f-client").addEventListener("change", (ev) => { app.filters.client = ev.target.value; loadOverview(); });
    $("#f-template").addEventListener("change", (ev) => { app.filters.template = ev.target.value; loadOverview(); });
    $("#f-stale").addEventListener("change", (ev) => { app.filters.stale = ev.target.checked; loadOverview(); });
  }

  async function loadOverview(keepToast) {
    const params = {
      source: app.filters.source,
      state: app.filters.state,
      project: app.filters.project,
      client: app.filters.client,
      template: app.filters.template,
      q: app.filters.q,
      stale: app.filters.stale ? "show" : "hide",
    };
    try {
      const data = await apiGet("/api/taskcenter/overview", params);
      app.collection = data;
      renderSourceSelect(data);
      renderCounts(data);
      renderFacets(data);
      renderTable(data);
      if (!keepToast) banner("");
      renderSources(data);
      $("#ov-meta").textContent =
        "生成 " + shortTime(data.generated_at) + " · 任务 " + data.total +
        " · 隐藏残留 " + (data.stale_hidden || 0);
      $("#rail-version").textContent = [
        (data.runtime || {}).baseline_id ? "基线 " + data.runtime.baseline_id : "",
        (data.runtime || {}).version ? "v" + data.runtime.version : "",
      ].filter(Boolean).join(" · ") || "—";
      if (app.selected) {
        const still = (data.tasks || []).some((t) => t.source === app.selected.source && t.task_id === app.selected.task_id);
        if (still) await selectTask(app.selected.source, app.selected.task_id, true);
        else { app.selected = null; $("#detail").innerHTML = '<div class="hint">该任务不在此筛选结果中。</div>'; }
      }
    } catch (e) {
      banner("总览加载失败：" + e.message + (e.code ? "（" + e.code + "）" : ""));
    }
  }

  function renderSourceSelect(data) {
    const sel = $("#source-select");
    const current = app.filters.source;
    const sources = data.sources || [];
    sel.innerHTML = '<option value="">全部来源</option>' + sources.map((s) =>
      `<option value="${esc(s.id)}"${s.id === current ? " selected" : ""}>${esc(s.label || s.id)}${s.state !== "ok" ? " · " + esc(s.state) : ""}</option>`
    ).join("");
    sel.value = current;
  }

  const TONES = { pending: "amber", approved: "blue", running: "blue", failed: "red", uncertain: "violet", done: "mint", remote_draft: "", closed: "" };

  function renderCounts(data) {
    const labels = data.group_labels || {};
    const order = data.group_order || Object.keys(data.counts || {});
    $("#counts").innerHTML = order.map((key) => {
      const n = (data.counts || {})[key] || 0;
      return `<div class="count ${app.filters.state === key ? "active" : ""}" data-group="${esc(key)}" data-tone="${TONES[key] || ""}">
        <div class="k">${esc(String(key).toUpperCase())}</div>
        <div class="v">${n}</div>
        <div class="n">${esc(labels[key] || key)}</div>
      </div>`;
    }).join("");
    $$("#counts .count").forEach((el) => el.addEventListener("click", () => {
      const key = el.dataset.group;
      app.filters.state = app.filters.state === key ? "" : key;
      loadOverview();
    }));
  }

  function renderFacets(data) {
    const facets = data.facets || {};
    fillSelect("#f-project", facets.projects || [], "全部工程");
    fillSelect("#f-client", (facets.clients || []).map((c) => c.client), "全部客户端",
      (facets.clients || []).reduce((m, c) => { m[c.client] = c.display_name; return m; }, {}));
    fillSelect("#f-template", Object.keys(facets.templates || {}), "全部模板",
      data.templates && data.templates.titles ? data.templates.titles : {});
  }

  function fillSelect(sel, values, allLabel, labels) {
    const el = $(sel);
    const keep = app.filters[mapField(sel)];
    el.innerHTML = `<option value="">${esc(allLabel)}</option>` + values.map((v) =>
      `<option value="${esc(v)}"${v === keep ? " selected" : ""}>${esc((labels || {})[v] ? (labels[v] + " · " + v) : v)}</option>`
    ).join("");
    el.value = keep || "";
  }

  function mapField(sel) {
    return { "#f-project": "project", "#f-client": "client", "#f-template": "template" }[sel];
  }

  function renderSources(data) {
    const bad = (data.sources || []).filter((s) => s.state !== "ok");
    if (!bad.length) return;
    banner("有来源不可用：" + bad.map((s) => (s.label || s.id) + " → " + s.state + (s.detail ? "（" + s.detail + "）" : "")).join("；"));
  }

  function renderTable(data) {
    const rows = data.tasks || [];
    if (!rows.length) {
      $("#task-rows").innerHTML = '<tr><td colspan="8" class="hint" style="padding:18px">没有匹配的任务。</td></tr>';
      return;
    }
    $("#task-rows").innerHTML = rows.map((t) => {
      const clientsAll = t.runtime.clients || [];
      const clients = clientsAll.slice(0, 2).map((c) =>
        esc(c.client) + "<span class='hint'> · " + esc(c.model || "?") + "</span>").join("<br>")
        + (clientsAll.length > 2 ? '<div class="hint">+' + (clientsAll.length - 2) + " 个客户端</div>" : "");
      const budget = t.runtime.budget || {};
      const budgetText = [
        budget.max_model_launches !== undefined ? "模型 " + budget.max_model_launches : "",
        budget.max_runtime_seconds !== undefined ? budget.max_runtime_seconds + "s" : "",
      ].filter(Boolean).join(" / ") || "—";
      const dag = t.dag || {};
      const pct = dag.percent || 0;
      const deps = (t.depends_on || []).join(", ");
      const sel = app.selected && app.selected.source === t.source && app.selected.task_id === t.task_id;
      return `<tr data-source="${esc(t.source)}" data-id="${esc(t.task_id)}" class="${sel ? "selected" : ""}">
        <td><span class="pill ${esc(t.state_group)}">${esc(t.state)}</span>${t.draft_state ? '<div class="hint">' + esc(t.draft_state) + "</div>" : ""}${t.running_orphan ? '<div class="hint" style="color:#e8b454">疑似孤儿</div>' : ""}</td>
        <td><div class="tid">${esc(t.task_id)}</div><div class="goal">${esc(t.goal)}</div></td>
        <td>${esc(t.project_name || t.project_id)}<div class="hint">${esc(t.source_label)}</div></td>
        <td>${esc(t.template_title || t.template)}<div class="hint">${esc(t.mode)} · <span class="num">${esc(t.priority)}</span></div></td>
        <td class="num">${esc(deps || "—")}</td>
        <td>${clients || "—"}</td>
        <td><div class="num">${dag.done || 0}/${dag.total || 0} · ${pct}%</div>
          <div class="bar ${(dag.failed_steps || []).length ? "fail" : ""}"><span style="width:${Math.max(0, Math.min(100, pct))}%"></span></div>
          <div class="hint num">${esc(budgetText)}</div></td>
        <td class="num">${esc(shortTime(t.updated_at || t.received_at))}</td>
      </tr>`;
    }).join("");
    $$("#task-rows tr").forEach((tr) => {
      if (!tr.dataset.id) return;
      tr.addEventListener("click", () => selectTask(tr.dataset.source, tr.dataset.id));
    });
  }

  // ---------------------------------------------------------------- detail
  async function selectTask(source, taskId, quiet) {
    app.selected = { source, task_id: taskId };
    $$("#task-rows tr").forEach((tr) => tr.classList.toggle(
      "selected", tr.dataset.source === source && tr.dataset.id === taskId));
    $("#detail").innerHTML = '<div class="hint">读取任务详情…</div>';
    try {
      const doc = await apiGet("/api/taskcenter/task", { source, task_id: taskId });
      app.detail = doc;
      renderDetail(doc);
    } catch (e) {
      $("#detail").innerHTML = `<div class="hint" style="color:#ef6b6b">详情读取失败：${esc(e.message)}（${esc(e.code || "")}）</div>`;
    }
    if (!quiet) syncUrl();
  }

  function renderDetail(doc) {
    const t = doc.task || {};
    const rt = t.runtime || {};
    const budget = rt.budget || {};
    const version = rt.version || {};
    const clients = (rt.clients || []).map((c) =>
      `<div>${esc(c.display_name || c.client)} <span class="hint">${esc(c.client)} · ${esc(c.model)}${c.used === false ? " · 计划中" : ""}</span></div>`).join("");
    const dag = t.dag || {};
    const steps = (dag.steps || []).map((s) => {
      const ok = ["COMPLETED", "COMPLETED_REVIEW_REQUIRED", "ACCEPTED"].includes(String(s.status).toUpperCase());
      const bad = ["FAILED", "REJECTED", "BLOCKED", "ERROR", "TIMEOUT", "UNCERTAIN"].includes(String(s.status).toUpperCase());
      return `<div class="step ${ok ? "ok" : bad ? "bad" : ""}">
        <span class="sid">${esc(s.step_id)}</span>
        <span class="hint">${esc(s.role || "")} · ${esc(s.agent || "")}</span>
        <span class="st">${esc(s.status)}</span>
        ${s.reason_code ? `<span class="why" title="${esc(s.reason_detail || s.error || "")}">${esc(s.reason_code)}</span>` : ""}
      </div>`;
    }).join("") || '<div class="hint">无步骤数据</div>';
    const failure = t.failure ? renderFailure(t.failure) : "";
    const artifacts = (t.artifacts || []).length
      ? `<table class="plan" style="margin-top:0"><tr><th>产物</th><th>步骤</th><th>字节</th><th>SHA-256</th><th>复核</th></tr>` +
        (t.artifacts || []).map((a) => `<tr><td>${esc(a.name)}${a.exists ? "" : ' <span class="why">missing</span>'}</td>
          <td>${esc(a.step_id || "—")}</td><td class="num">${esc(a.bytes === null || a.bytes === undefined ? "—" : a.bytes)}</td>
          <td class="num" title="${esc(a.sha256 || "")}">${esc((a.sha256 || "").slice(0, 16))}…</td>
          <td>${esc(a.status || "—")}</td></tr>`).join("") + "</table>"
      : '<div class="hint">尚无产物记录。</div>';
    const card = doc.approval_card || {};
    const approval = (card.approval || t.approval || {});
    const approvalBlock = `
      <h4>审批（只读）</h4>
      <dl class="kv">
        <dt>状态</dt><dd>${esc(approval.state || "—")}</dd>
        <dt>当前预检</dt><dd>${esc((approval.availability || {}).code || "UNKNOWN")}（执行入口会重新验证）</dd>
        <dt>摘要</dt><dd class="num">${esc(approval.digest || "—")}</dd>
        <dt>过期（本地）</dt><dd class="num">${esc(shortTime(approval.expires_at) || "—")}</dd>
        <dt>批准人</dt><dd>${esc(approval.approved_by || "—")}</dd>
        <dt>预算</dt><dd class="num">${esc(JSON.stringify(card.budget || (t.runtime || {}).budget || {}))}</dd>
      </dl>
      ${approval.phrase ? `<div class="copyrow"><pre>${esc(approval.phrase)}</pre><button class="btn ghost" data-copy="${esc(approval.phrase)}">复制短语</button></div>` : ""}
      ${approval.command ? `<div class="copyrow"><pre>${esc(approval.command)}</pre><button class="btn ghost" data-copy="${esc(approval.command)}">复制命令</button></div>` : ""}
      <div class="notice">${esc(card.warning || approval.note || approval.rule || "网页不代批、不授予预算；批准必须在本地 CLI 完成")}</div>`;

    $("#detail").innerHTML = `
      <h3>${esc(t.task_id)}</h3>
      <div class="sub"><span class="pill ${esc(t.state_group)}">${esc(t.state)}</span>
        ${esc(t.template_title || t.template)} · ${esc(t.project_name || t.project_id)} · ${esc(t.source_label)}</div>
      <dl class="kv">
        <dt>目标</dt><dd>${esc(t.goal)}</dd>
        <dt>优先级</dt><dd>${esc(t.priority)}${(t.depends_on || []).length ? " · 依赖 " + esc(t.depends_on.join(", ")) : ""}</dd>
        <dt>计划</dt><dd>${t.plan ? esc(t.plan.name) + " <span class='hint'>" + esc(t.plan.id) + "</span>" : "—"}</dd>
        <dt>Worker</dt><dd>${esc(t.worker_pref)}</dd>
        <dt>客户端</dt><dd>${clients || "—"}</dd>
        <dt>模型调用</dt><dd class="num">${esc(rt.model_calls === null || rt.model_calls === undefined ? "—" : rt.model_calls)}</dd>
        <dt>预算</dt><dd class="num">${esc(JSON.stringify(budget) === "{}" ? "—" : JSON.stringify(budget))}</dd>
        <dt>工作区</dt><dd class="num">${esc(rt.workspace || "—")}</dd>
        <dt>运行版本</dt><dd>${esc(version.state === "recorded"
          ? [version.version, version.build_id, version.channel].filter(Boolean).join(" · ")
          : (version.note || (version.state === "not_run" ? "未运行" : "未记录")))}
          ${version.baseline_id && version.version ? `<span class="hint">（基线 ${esc(version.baseline_id)}）</span>` : ""}</dd>
        <dt>内容哈希</dt><dd class="num">${esc((t.content_sha256 || "").slice(0, 24) || "—")}</dd>
      </dl>
      <h4>DAG 进度 ${dag.done || 0}/${dag.total || 0}（${dag.percent || 0}%）</h4>
      <div class="hint" style="margin-bottom:6px">依据：${esc(dag.source || "—")}</div>
      <div class="steps">${steps}</div>
      ${failure}
      <h4>产物（登记 ${t.artifact_count || 0} · 存在 ${t.artifact_present_count || 0} · 校验通过 ${t.artifact_verified_count === null || t.artifact_verified_count === undefined ? "—" : t.artifact_verified_count}）</h4>
      ${artifacts}
      <h4>结果回读</h4>
      <dl class="kv">
        <dt>结果文件</dt><dd class="num">${esc((t.result || {}).rel_path || "—")}</dd>
        <dt>结果状态</dt><dd>${esc((t.result || {}).status || (t.result || {}).controller_status || "—")}</dd>
      </dl>
      <div class="row-actions" style="margin-top:8px">
        <button class="btn ghost" id="btn-slice">查看结果切片</button>
        <button class="btn ghost" id="btn-copy-req">复制需求生成新草稿</button>
        <button class="btn danger" id="btn-cancel">写入取消请求</button>
      </div>
      <pre class="code" id="slice-out" hidden></pre>
      ${approvalBlock}`;

    $$("#detail [data-copy]").forEach((b) => b.addEventListener("click", () => copy(b.dataset.copy)));
    const sliceBtn = $("#btn-slice");
    if (sliceBtn) sliceBtn.addEventListener("click", () => showSlice(t.source, t.task_id));
    const reqBtn = $("#btn-copy-req");
    if (reqBtn) reqBtn.addEventListener("click", () => copyRequirement(t.source, t.task_id));
    const cancelBtn = $("#btn-cancel");
    if (cancelBtn) cancelBtn.addEventListener("click", () => cancelRequest(t.source, t.task_id));
  }

  function renderFailure(f) {
    const steps = (f.failed_steps || []).map((s) =>
      `<div class="hint">失败步骤 ${esc(s.step_id || "—")} · ${esc(s.agent || "")} · ${esc(s.reason_code || "")}</div>`).join("");
    const actions = (f.actions || []).map((a) => `<li>${esc(a)}</li>`).join("");
    return `<h4>失败原因</h4>
      <div class="failbox">
        <div class="code">${esc(f.code || "FAILED")}</div>
        ${f.summary ? `<p>${esc(f.summary)}</p>` : ""}
        ${steps}
        <p>${esc(f.suggestion || "")}</p>
        <div class="hintline">${esc(f.hint || "")}</div>
        ${actions ? `<ul class="hintline">${actions}</ul>` : ""}
      </div>
      ${f.repair_command ? `<div class="copyrow"><pre>${esc(f.repair_command)}</pre><button class="btn ghost" data-copy="${esc(f.repair_command)}">复制修复命令</button></div>` : ""}
      <div class="notice">修复只能由本地 CLI 执行；本页不触发 repair，也不改预算。</div>`;
  }

  async function showSlice(source, taskId) {
    const out = $("#slice-out");
    out.hidden = false;
    out.textContent = "读取结果切片…";
    try {
      const data = await apiGet("/api/taskcenter/result", { source, task_id: taskId, max_bytes: 8192 });
      out.textContent = [
        "文件：" + (data.rel_path || "—"),
        "字节：" + (data.bytes === undefined ? "—" : data.bytes) + " · 偏移 " + (data.offset || 0) + " · SHA-256 " + (data.sha256 || "—"),
        "---",
        data.text || data.data || JSON.stringify(data, null, 2),
      ].join("\n");
    } catch (e) {
      out.textContent = "读取失败：" + e.message + "（" + (e.code || "") + "）";
    }
  }

  async function copyRequirement(source, taskId) {
    try {
      const data = await apiPost("copy-requirement", {
        source, task_id: taskId, write: true, hours: 12,
        goal_suffix: "（由任务中心从原任务复制需求生成，需重新本地审批）",
      });
      const r = data.result || {};
      toast("已生成新草稿：" + ((r.draft || {}).task_id || "—") + "（未复用旧审批）");
      loadOverview();
    } catch (e) {
      toast("复制需求失败：" + e.message, true);
    }
  }

  async function cancelRequest(source, taskId) {
    const reason = prompt("取消请求原因（只写请求文件，不改任务状态）", "operator request from task centre page");
    if (reason === null) return;
    try {
      const data = await apiPost("cancel-request", { source, task_id: taskId, reason });
      toast("已写入取消请求：" + ((data.result || {}).path || "requests/"));
    } catch (e) {
      toast("写入取消请求失败：" + e.message, true);
    }
  }

  // ------------------------------------------------------------------ form
  function wireForm() {
    $("#batch-mode").addEventListener("change", (ev) => {
      app.batch = ev.target.checked;
      $("#batch-panel").hidden = !app.batch;
      $("#btn-validate").textContent = app.batch ? "校验批次形状" : "校验";
    });
    $("#btn-add-row").addEventListener("click", () => {
      app.batchRows.push({ template: "A_quick_fix", project_id: "", goal: "", priority: "P2", depends_on_index: "" });
      renderBatchRows();
    });
    $("#btn-validate").addEventListener("click", () => validateForm(false));
    $("#btn-stage").addEventListener("click", () => validateForm(true));
    $("#btn-write").addEventListener("click", () => validateForm(false, true));
    $("#f-source").addEventListener("change", () => { renderFormProjects(); });
    $("#f-form-project").addEventListener("change", () => { renderFormFiles(); });
    $("#f-template-sel").addEventListener("change", () => { renderFormHint(); selectTemplateCard(); });
    $$("#template-cards").forEach((el) => el.addEventListener("click", () => {
      const card = el.closest(".tcard");
      if (!card) return;
      $("#f-template-sel").value = card.dataset.template;
      selectTemplateCard();
      renderFormHint();
    }));
  }

  async function loadForm(force) {
    if (app.form && !force) { renderForm(); return; }
    try {
      app.form = await apiGet("/api/taskcenter/form");
      renderForm();
    } catch (e) {
      toast("表单选项加载失败：" + e.message, true);
    }
  }

  function renderForm() {
    const f = app.form;
    if (!f) return;
    const templates = f.templates || {};
    $("#template-cards").innerHTML = Object.keys(templates).map((name) => {
      const t = templates[name];
      return `<div class="tcard ${name === $("#f-template-sel").value ? "active" : ""}" data-template="${esc(name)}">
        <div class="t">${esc(t.title)}</div>
        <div class="k">${esc(name)} · ${esc(t.level)}${t.review_required ? " · 需复核" : ""}</div>
        <div class="g">${esc(t.goal_hint)}</div>
        <div class="p">DAG ${ (t.planned || []).length } 步 · 预算 ${esc(t.min_runtime_seconds)}s / 0 模型调用</div>
      </div>`;
    }).join("");
    fillSelectEl("#f-template-sel", Object.keys(templates), "", Object.fromEntries(
      Object.keys(templates).map((k) => [k, templates[k].title])));
    fillSelectEl("#f-priority", (f.defaults || {}).priorities || ["P0", "P1", "P2", "P3"], "", {});
    $("#f-priority").value = (f.defaults || {}).priority || "P2";
    $("#f-hours").value = (f.defaults || {}).hours || 12;
    $("#f-worker").value = (f.defaults || {}).worker || "local";
    $("#form-hint").textContent = (f.defaults || {}).worker_note || "";
    fillSelectEl("#f-source", (f.sources || []).map((s) => s.id), "", Object.fromEntries(
      (f.sources || []).map((s) => [s.id, s.label])));
    if (!app.filters.source) app.filters.source = (f.sources || [])[0] ? f.sources[0].id : "";
    $("#f-source").value = app.filters.source || "";
    renderFormProjects();
    selectTemplateCard();
    if (app.batch && !app.batchRows.length) {
      app.batchRows.push({ template: "A_quick_fix", project_id: "", goal: "", priority: "P2", depends_on_index: "" });
      renderBatchRows();
    }
  }

  function fillSelectEl(sel, values, allLabel, labels) {
    const el = $(sel);
    el.innerHTML = (allLabel ? `<option value="">${esc(allLabel)}</option>` : "") + values.map((v) =>
      `<option value="${esc(v)}">${esc((labels || {})[v] || v)}</option>`).join("");
    if (values.length) el.value = values[0];
  }

  function currentSourceDoc() {
    const id = $("#f-source").value;
    return (app.form.sources || []).find((s) => s.id === id) || { projects: [] };
  }

  function renderFormProjects() {
    const src = currentSourceDoc();
    const template = $("#f-template-sel").value || "A_quick_fix";
    const usable = (src.projects || []).filter((p) => p.state === "ok" &&
      ((p.templates || []).includes(template) || (p.workflow_enabled && (p.templates || []).length === 0)));
    const el = $("#f-form-project");
    el.innerHTML = usable.map((p) => `<option value="${esc(p.id)}">${esc(p.name || p.id)}${p.synthetic ? " · 合成工程" : ""}</option>`).join("");
    if (!usable.length) el.innerHTML = '<option value="">（该来源下没有可用于此模板的工程）</option>';
    renderFormFiles();
    renderFormHint();
  }

  function renderFormFiles() {
    const src = currentSourceDoc();
    const project = (src.projects || []).find((p) => p.id === $("#f-form-project").value);
    const files = (project || {}).files || [];
    const el = $("#f-files");
    const preferred = files.filter((f) => /^(src|tests|docs)\//.test(f.path) || f.path === "README.md" || f.path === "VERSION");
    const defaults = new Set((preferred.length ? preferred : files).slice(0, 8).map((f) => f.path));
    el.innerHTML = files.map((f) => `<label class="${defaults.has(f.path) ? "on" : ""}"><input type="checkbox" value="${esc(f.path)}"${defaults.has(f.path) ? " checked" : ""} />${esc(f.path)} <span class="hint">${f.bytes}B</span></label>`).join("")
      || '<span class="hint">该工程 files/ 下没有可声明的输入文件。</span>';
    $$("#f-files input").forEach((box) => box.addEventListener("change", () => {
      box.parentElement.classList.toggle("on", box.checked);
    }));
  }

  function renderFormHint() {
    const spec = (app.form.templates || {})[$("#f-template-sel").value] || {};
    $("#f-goal").placeholder = spec.goal_hint || "";
    if (!$("#f-goal").value.trim() && !$("#f-goal").dataset.touched && spec.goal_hint) {
      $("#f-goal").value = spec.goal_hint;
    }
    $("#form-hint").textContent = [
      spec.title ? spec.title + "：" : "",
      "DAG " + ((spec.planned || []).length || 0) + " 步",
      "owned_files：" + ((spec.default_owned_files || []).join(", ") || "（空）"),
      "产物：" + ((spec.outbox_artifacts || []).join(", ") || "—"),
      "必须能力：" + ((spec.required_capabilities || []).join(", ") || "—"),
    ].join(" · ");
  }

  function selectTemplateCard() {
    const value = $("#f-template-sel").value;
    $$("#template-cards .tcard").forEach((c) => c.classList.toggle("active", c.dataset.template === value));
    renderFormProjects();
  }

  function renderBatchRows() {
    $("#batch-rows").innerHTML = app.batchRows.map((row, i) => `
      <div class="brow">
        <div class="idx">${i + 1}</div>
        <select data-k="template" data-i="${i}">${Object.keys((app.form || {}).templates || {}).map((k) =>
          `<option value="${esc(k)}"${k === row.template ? " selected" : ""}>${esc(app.form.templates[k].title)}</option>`).join("")}</select>
        <select data-k="project_id" data-i="${i}">${((currentSourceDoc().projects) || []).filter((p) => p.state === "ok").map((p) =>
          `<option value="${esc(p.id)}"${p.id === row.project_id ? " selected" : ""}>${esc(p.name || p.id)}</option>`).join("")}</select>
        <input data-k="goal" data-i="${i}" value="${esc(row.goal)}" placeholder="目标（留空用模板默认）" />
        <select data-k="priority" data-i="${i}">${["P0", "P1", "P2", "P3"].map((k) =>
          `<option value="${k}"${k === row.priority ? " selected" : ""}>${k}</option>`).join("")}</select>
        <select data-k="depends_on_index" data-i="${i}"><option value="">无依赖</option>${app.batchRows.map((_, j) =>
          j === i ? "" : `<option value="${j}"${String(row.depends_on_index) === String(j) ? " selected" : ""}>依赖第 ${j + 1} 项</option>`).join("")}</select>
        <button class="btn ghost" data-del="${i}">×</button>
      </div>`).join("");
    $$("#batch-rows select, #batch-rows input").forEach((el) => el.addEventListener("change", () => {
      const row = app.batchRows[+el.dataset.i];
      if (!row) return;
      row[el.dataset.k] = el.value;
      renderBatchRows();
    }));
    $$("#batch-rows [data-del]").forEach((el) => el.addEventListener("click", () => {
      app.batchRows.splice(+el.dataset.del, 1);
      renderBatchRows();
    }));
  }

  function formItem() {
    return {
      source: $("#f-source").value,
      template: $("#f-template-sel").value,
      project_id: $("#f-form-project").value,
      goal: $("#f-goal").value.trim(),
      priority: $("#f-priority").value,
      hours: Number($("#f-hours").value || 12),
      files: $$("#f-files input:checked").map((o) => o.value),
      constraints: $("#f-constraints").value.split("\n").map((s) => s.trim()).filter(Boolean),
    };
  }

  async function validateForm(stageOnly, write) {
    const status = $("#form-status");
    const out = $("#form-out");
    const buttons = ["#btn-validate", "#btn-stage", "#btn-write"].map((selector) => $(selector));
    if (buttons.some((button) => button.disabled)) return;
    buttons.forEach((button) => { button.disabled = true; });
    status.textContent = "处理中…";
    try {
      if (app.batch) {
        const items = app.batchRows.map((row) => ({
          template: row.template,
          project_id: row.project_id,
          goal: row.goal,
          priority: row.priority,
          depends_on_index: row.depends_on_index === "" ? null : Number(row.depends_on_index),
          hours: Number($("#f-hours").value || 12),
        }));
        const data = await apiPost("batch-create", {
          source: $("#f-source").value, items, name: $("#f-batch-name").value.trim(),
          priority: $("#f-priority").value, staged_only: stageOnly || !write,
        });
        const r = data.result || {};
        out.textContent = JSON.stringify(r, null, 2);
        status.textContent = "批次计划 " + (r.plan_id || "—") + " · 写入 " + (r.written || 0) + " / " + ((r.tasks || []).length);
        toast("批次草稿已生成：" + (r.plan_id || "—"));
        return;
      }
      const item = formItem();
      const data = await apiPost("draft-compose", item);
      const check = data.check || {};
      if ((stageOnly || write) && check.ok === true) {
        const response = await apiPost("draft-write", {
          source: item.source, draft: data.draft, staged_only: stageOnly,
        });
        const result = response.result || {};
        out.textContent = JSON.stringify(result, null, 2);
        if (result.written && result.path) {
          status.textContent = "已写入 N02 草稿箱：" + result.path;
          toast("草稿已写入 inbox，下一步在本地扫描并审批");
        } else if (result.duplicate && result.path) {
          status.textContent = "草稿箱中已有同一草稿：" + result.path;
        } else if (stageOnly && result.staged) {
          status.textContent = "已暂存：" + result.staged;
          toast("草稿已暂存");
        } else {
          throw new Error("服务未返回草稿写入凭证");
        }
        loadOverview();
        return;
      }
      out.textContent = JSON.stringify({ draft: data.draft, check }, null, 2);
      status.textContent = check.ok
        ? "校验通过" + ((check.warnings || []).length ? "（有 " + check.warnings.length + " 条警告）" : "")
        : "校验未通过：" + ((check.errors || []).map((e) => e.code + " " + e.message).join("；"));
      toast(check.ok ? "草稿形状校验通过" : "草稿未通过校验", !check.ok);
    } catch (e) {
      status.textContent = "失败：" + e.message;
      out.textContent = JSON.stringify({ error: e.message, code: e.code }, null, 2);
      toast(e.message, true);
    } finally {
      buttons.forEach((button) => { button.disabled = false; });
    }
  }

  // --------------------------------------------------------------- reports
  function wireReports() {
    $("#btn-report").addEventListener("click", async () => {
      const button = $("#btn-report");
      const scope = $("#report-scope").value;
      button.disabled = true;
      app.reportText = "";
      $("#report-path").textContent = "";
      $("#report-out").innerHTML = '<p class="hint">生成中…</p>';
      try {
        const data = await apiPost("report-write", { scope, source: app.filters.source });
        const written = data.result || {};
        if (!(written.path || written.md) || !written.sha256) {
          throw new Error("服务未返回报告写入凭证");
        }
        app.reportText = written.text || "";
        $("#report-out").innerHTML = md(app.reportText) || '<p class="hint">（空）</p>';
        $("#report-path").textContent = [written.path || written.md, written.json,
          "SHA-256 " + (written.sha256.md || written.sha256)].filter(Boolean).join(" · ");
        toast("报告已保存");
      } catch (e) {
        $("#report-out").innerHTML = '<p class="hint" style="color:#ef6b6b">失败：' + esc(e.message) + "（" + esc(e.code || "") + "）</p>";
      } finally {
        button.disabled = false;
      }
    });
    $("#btn-copy-report").addEventListener("click", () => copy(app.reportText || ""));
    $("#btn-handoff-all").addEventListener("click", () => handoff(""));
    $("#btn-handoff-task").addEventListener("click", () => {
      if (!app.selected) { toast("先在总览选择一个任务", true); return; }
      handoff(app.selected.task_id, app.selected.source);
    });
    $("#btn-copy-handoff").addEventListener("click", () => copy(app.handoffText || $("#handoff-out").textContent));
  }

  async function handoff(taskId, source) {
    $("#handoff-out").textContent = "生成中…";
    try {
      const data = await apiGet("/api/taskcenter/handoff", { task_id: taskId || "", source: source || app.filters.source || "" });
      app.handoffText = data.text || "";
      $("#handoff-out").textContent = app.handoffText || JSON.stringify(data, null, 2);
      $("#handoff-path").textContent = (data.path || "") + " · 任务数 " + (data.task_count || 0);
      toast("交接文本已生成");
    } catch (e) {
      $("#handoff-out").textContent = "失败：" + e.message;
    }
  }

  // ----------------------------------------------------------------- plans
  async function loadPlans() {
    try {
      const data = await apiGet("/api/taskcenter/plans");
      const plans = data.plans || [];
      $("#plans-list").innerHTML = plans.length ? plans.map((p) => `
        <div class="plan">
          <div class="head"><span class="id">${esc(p.plan_id)}</span><span class="hint">${esc(p.name || "")} · ${esc(shortTime(p.created_at))} · ${esc(p.file || "")}</span></div>
          <table>
            <tr><th>任务</th><th>优先级</th><th>依赖</th><th>Worker 偏好</th></tr>
            ${(p.tasks || []).map((t) => `<tr><td class="tid">${esc(t.task_id)}</td><td>${esc(t.priority)}</td>
              <td class="num">${esc((t.depends_on || []).join(", ") || "—")}</td><td>${esc(t.worker_pref || "local")}</td></tr>`).join("")}
          </table>
        </div>`).join("") : '<div class="hint">还没有批次计划。</div>';
      const staged = data.staged || [];
      $("#staged-list").innerHTML = staged.length
        ? staged.map((s) => `<div class="hint">${esc(s.file)} · ${esc(s.bytes)}B</div>`).join("")
        : '<div class="hint">暂存区为空。</div>';
    } catch (e) {
      toast("批次读取失败：" + e.message, true);
    }
  }

  boot().catch((e) => banner("页面初始化失败：" + e.message));
})();

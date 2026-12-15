(() => {
  "use strict";

  const MODE_LABEL = {
    read_only: "只读",
    files_writable: "指定文件可写（独占工作区）",
    task_workspace: "任务独占工作区",
  };
  const L05_TOKEN = (document.querySelector('meta[name="l05-state-token"]') || {}).content || "";
  const S = {
    health: null,
    projects: [],
    detail: null,
    scan: null,
    plan: null,
    tab: "overview",
    busy: false,
  };

  // ---------------------------------------------------------------- utilities
  function $(id) { return document.getElementById(id); }
  function node(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }
  function append(parent, ...children) {
    for (const child of children) {
      if (child === null || child === undefined) continue;
      if (Array.isArray(child)) parent.append(...child.filter(Boolean));
      else parent.append(child);
    }
    return parent;
  }
  function clear(parent) { while (parent.firstChild) parent.removeChild(parent.firstChild); }
  function kv(rows) {
    const box = node("div", "kv");
    for (const [k, v] of rows) {
      append(box, node("div", "k", k), node("div", "v" + (String(v).length > 36 ? " mono" : ""), v));
    }
    return box;
  }
  function stat(value, label) {
    const box = node("div", "stat");
    append(box, node("div", "n", value), node("div", "l", label));
    return box;
  }
  function tag(text, cls) { return node("span", "tag" + (cls ? " " + cls : ""), text); }
  function code(text) { return node("pre", "code-block", text); }
  function banner(kind, icon, text) {
    const box = node("div", "banner" + (kind ? " " + kind : ""));
    append(box, node("span", "icon", icon || "i"), node("div", "", text));
    return box;
  }
  function section(title, ...children) {
    const wrap = node("div", "");
    const head = node("div", "section-title");
    append(head, node("h3", "", title), node("div", "line", ""));
    append(wrap, head, ...children);
    return wrap;
  }
  function table(headers, rows, cls) {
    const t = node("table", "table" + (cls ? " " + cls : ""));
    const head = node("thead");
    const hr = node("tr");
    for (const h of headers) hr.append(node("th", "", h));
    head.append(hr);
    const body = node("tbody");
    for (const row of rows) {
      const tr = node("tr");
      for (const cell of row) {
        const td = node("td");
        if (cell instanceof Node) td.append(cell);
        else td.textContent = cell === null || cell === undefined ? "—" : String(cell);
        tr.append(td);
      }
      body.append(tr);
    }
    append(t, head, body);
    return t;
  }
  function field(label, control, hint) {
    const box = node("div", "field");
    const lb = node("label", "", label);
    append(box, lb, control);
    if (hint) box.append(node("div", "hint", hint));
    return box;
  }
  function button(label, cls, onClick) {
    const b = node("button", "btn" + (cls ? " " + cls : ""), label);
    b.type = "button";
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }
  function fmtTime(value) {
    if (!value) return "—";
    const date = new Date(value);
    return isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  }
  function toast(message, kind) {
    const box = node("div", "toast" + (kind ? " " + kind : ""), message);
    $("toasts").append(box);
    setTimeout(() => box.remove(), kind === "bad" ? 7000 : 4200);
  }
  function setPill(el, text, kind) {
    clear(el);
    append(el, node("span", "dot"), node("span", "", text));
    el.className = "pill" + (kind ? " " + kind : "");
  }

  // v0.4.0 unified panel envelope: {ok, data, error}. Accept a bare document too.
  function unwrap(doc) {
    if (doc && doc.ok === true && doc.data && typeof doc.data === "object") return doc.data;
    return doc || {};
  }

  async function apiGet(path, params) {
    const url = new URL(path, window.location.origin);
    for (const [k, v] of Object.entries(params || {})) {
      if (v !== undefined && v !== null) url.searchParams.set(k, v);
    }
    const response = await fetch(url.toString(), {
      headers: { "accept": "application/json" },
      credentials: "same-origin",
    });
    let doc;
    try { doc = await response.json(); } catch (err) { throw new Error("响应不是 JSON (HTTP " + response.status + ")"); }
    doc = unwrap(doc);
    if (!doc.ok) throw new ApiError(doc.error || doc.code || "请求失败", doc.code, doc);
    return doc;
  }
  async function action(name, payload) {
    const headers = { "content-type": "application/json", "accept": "application/json" };
    if (L05_TOKEN) headers["X-L05-Token"] = L05_TOKEN;
    const response = await fetch("/api/s03/action", {
      method: "POST",
      headers,
      credentials: "same-origin",
      body: JSON.stringify({ action: name, ...(payload || {}) }),
    });
    let doc;
    try { doc = await response.json(); } catch (err) { throw new Error("响应不是 JSON (HTTP " + response.status + ")"); }
    doc = unwrap(doc);
    const importOutcome = name === "import-apply" && ["REGISTERED_NOT_READY", "REJECTED"].includes(doc.status);
    if (!response.ok || (!doc.ok && !importOutcome)) {
      throw new ApiError(doc.error || doc.message || doc.code || "请求失败", doc.code, doc);
    }
    return doc;
  }
  class ApiError extends Error {
    constructor(message, code, doc) { super(message); this.code = code; this.doc = doc; }
  }

  // ---------------------------------------------------------------- modal
  function confirmModal(title, message, confirmLabel, danger) {
    return new Promise((resolve) => {
      const root = $("modalRoot");
      clear(root);
      const back = node("div", "modal-back");
      const modal = node("div", "modal");
      const body = node("div", "panel-body");
      append(body,
        node("h3", "", title),
        node("p", "hint", message),
      );
      const actions = node("div", "modal-actions");
      const cancel = button("取消", "ghost", () => { root.removeChild(back); resolve(false); });
      const ok = button(confirmLabel || "确认", danger ? "danger" : "primary", () => {
        root.removeChild(back); resolve(true);
      });
      append(actions, cancel, ok);
      body.append(actions);
      modal.append(body);
      back.append(modal);
      root.append(back);
    });
  }

  // ---------------------------------------------------------------- boot
  async function boot() {
    try {
      S.health = await apiGet("/api/s03/projects/health");
      renderHealth();
    } catch (err) {
      setPill($("pillK07"), "K07 不可用", "bad");
      toast("健康检查失败：" + err.message, "bad");
    }
    await refreshProjects();
  }

  function renderHealth() {
    const h = S.health || {};
    const k = h.k07 || {};
    setPill($("pillK07"),
      k.available ? "K07 · " + (k.project_count ?? 0) + " 工程" : "K07 不可用",
      k.available ? (k.fail_closed ? "warn" : "good") : "bad");
    setPill($("pillRegistry"), "注册 " + ((h.registry || {}).registered ?? 0) + " / " + ((h.registry || {}).total ?? 0), "");
    $("dataRootTag").textContent = h.data_root || "data root";
    $("scanK07").textContent = k.available
      ? (k.code || "OK") + " · revision " + (k.revision || "—")
      : (k.code || "K07_UNAVAILABLE");
    renderLimits(h.limits || []);
  }

  function renderLimits(limits) {
    const box = $("limitsList");
    clear(box);
    for (const item of limits) {
      const card = node("div", "limit");
      append(card, node("h4", "", item.title), node("p", "", item.detail));
      box.append(card);
    }
  }

  async function refreshProjects() {
    try {
      const doc = await apiGet("/api/s03/projects");
      S.projects = doc.projects || [];
      $("projectCount").textContent = String(doc.count || 0);
      setPill($("pillRegistry"), "注册 " + ((doc.registry || {}).registered ?? 0) + " / " + ((doc.registry || {}).total ?? 0), "");
      renderProjects();
      if (S.detail && S.projects.some((p) => p.project_id === S.detail.project_id)) {
        await selectProject(S.detail.project_id, false);
      }
    } catch (err) {
      toast("加载项目列表失败：" + err.message, "bad");
    }
  }

  function renderProjects() {
    const list = $("projectList");
    clear(list);
    if (!S.projects.length) {
      list.append(node("div", "empty", "还没有项目。使用上方导入向导登记一个。"));
      return;
    }
    for (const project of S.projects) {
      const item = node("button", "project-item" + (S.detail && S.detail.project_id === project.project_id ? " active" : ""));
      item.type = "button";
      const name = node("div", "name");
      append(name, node("span", "", project.display_name || project.project_id));
      const mode = (project.grant || {}).mode;
      if (mode) name.append(tag(mode === "read_only" ? "只读" : "可写", mode === "read_only" ? "" : "warn"));
      if (project.status === "exited") name.append(tag("已退出", "bad"));
      append(item, name,
        node("div", "meta",
          (project.stack || "未识别") + " · " + (project.import_mode || "copy") + " · " + (project.registered ? "已登记" : "未登记")),
        node("div", "id", project.project_id));
      item.addEventListener("click", () => selectProject(project.project_id));
      list.append(item);
    }
  }

  async function selectProject(projectId, scroll) {
    try {
      S.detail = await apiGet("/api/s03/projects/detail", { id: projectId });
      S.tab = S.tab || "overview";
      $("detailPanel").classList.remove("hidden");
      renderProjects();
      renderDetail();
      if (scroll !== false) $("detailPanel").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      toast("加载项目详情失败：" + err.message, "bad");
    }
  }

  // ---------------------------------------------------------------- import
  async function doScan() {
    const path = $("sourcePath").value.trim();
    if (!path) { toast("请先填写工程目录", "bad"); return; }
    $("btnScan").disabled = true;
    $("scanStatus").classList.remove("hidden");
    clear($("scanStatus"));
    $("scanStatus").append(banner("", "…", "正在只读扫描；不会执行项目代码。"));
    try {
      const doc = await action("scan-preview", { path });
      S.scan = doc;
      $("scanBadge").className = "pill good flex-end";
      clear($("scanBadge"));
      append($("scanBadge"), node("span", "dot"), node("span", "", "扫描完成"));
      $("scanState").textContent = "完成 · " + (doc.totals || {}).files + " 文件";
      $("lastProjectId").textContent = doc.project_id || "—";
      $("scanStatus").classList.add("hidden");
      renderScan(doc);
      $("btnPlan").disabled = false;
      if (!$("projectName").value.trim()) $("projectName").value = doc.source.split(/[\\/]/).filter(Boolean).pop();
      if (!$("goalText").value.trim()) {
        $("goalText").value = "导入" + ((doc.stack || {}).primary_label || "工程") + "：" +
          (((doc.readme || {}).summary) || "").slice(0, 160);
      }
      $("planResult").classList.add("hidden");
    } catch (err) {
      $("scanStatus").classList.remove("hidden");
      clear($("scanStatus"));
      $("scanStatus").append(banner("bad", "!", err.message));
      $("btnPlan").disabled = true;
      toast(err.message, "bad");
    } finally {
      $("btnScan").disabled = false;
    }
  }

  function renderScan(scan) {
    const box = $("scanResult");
    clear(box);
    box.classList.remove("hidden");
    const stack = scan.stack || {};
    const readme = scan.readme || {};
    const totals = scan.totals || {};

    box.append(banner("good", "✓",
      "只读扫描完成：read_only=" + String(scan.read_only) +
      "，executed=" + String(scan.executed) +
      "，已执行命令 " + ((scan.commands_executed || []).length) + " 条。"));

    const grid = node("div", "grid-3");
    const stackCard = node("div", "stat");
    append(stackCard,
      node("div", "n", stack.primary_label || "未识别"),
      node("div", "l", "主栈 · 置信度 " + (stack.confidence || "low") + " · score " + (stack.score ?? "—")));
    if ((stack.frameworks || []).length) {
      const tags = node("div", "flex");
      for (const fw of stack.frameworks) tags.append(tag(fw.name, "accent"));
      stackCard.append(tags);
    }
    const readmeCard = node("div", "stat");
    append(readmeCard,
      node("div", "n", readme.title || "无 README"),
      node("div", "l", (readme.summary || readme.note || "根目录没有 README").slice(0, 180)));
    const idCard = node("div", "stat");
    append(idCard,
      node("div", "n mono", scan.project_id || "—"),
      node("div", "l", "source identity · " + ((scan.identity || {}).algorithm || "sha256")));
    append(grid, stackCard, readmeCard, idCard);
    box.append(grid);

    const stats = node("div", "grid-3");
    append(stats,
      stat(totals.files ?? 0, "纳入清单文件"),
      stat(totals.bytes_human || "0 B", "纳入清单字节"),
      stat(((scan.exclusions || {}).counts || {}).secret ?? 0, "凭据项（仅计数）"));
    box.append(stats);

    box.append(section("目录结构（深度 2）", renderTree((scan.structure || {}).tree || [])));

    const buildRows = [];
    for (const item of scan.build || []) {
      for (const command of item.commands || []) {
        buildRows.push([item.label, command.purpose, command.command, "未执行"]);
      }
    }
    box.append(section("构建入口（仅检测，不执行）",
      buildRows.length ? table(["系统", "用途", "命令", "状态"], buildRows)
        : node("div", "hint", "没有检测到构建入口。")));

    const testRows = (scan.tests || []).map((t) => [
      t.label, t.command || "—", t.evidence ? (t.evidence.slice(0, 2).join(" · ")) : "—", "未执行"]);
    box.append(section("测试入口（仅检测，不执行）",
      testRows.length ? table(["测试", "建议命令", "证据", "状态"], testRows)
        : node("div", "hint", "没有检测到测试入口。")));

    const git = scan.git || {};
    box.append(section("Git（只读解析 .git 元数据）", kv([
      ["状态", git.state || "none"],
      ["分支", git.branch || "—"],
      ["HEAD", git.head || "—"],
      ["远端", (git.remotes || []).join(", ") || "—"],
      ["dirty", git.dirty || "UNKNOWN"],
      ["说明", git.note || ""],
    ])));

    const counts = (scan.exclusions || {}).counts || {};
    const exRows = Object.entries(counts).map(([k, v]) => [k, String(v)]);
    box.append(section("排除项（凭据只返回数量）", table(["类别", "数量"], exRows)));

    box.append(section("源码身份", kv([
      ["根目录", scan.source],
      ["卷序列", (scan.identity || {}).volume_serial || "—"],
      ["identity", (scan.identity || {}).digest || "—"],
      ["fingerprint", (scan.fingerprint || {}).digest || "—"],
      ["抽样", (scan.fingerprint || {}).sampled ? "是" : "否"],
      ["截断", scan.truncated ? (scan.truncation_reason || "是") : "否"],
    ])));
  }

  function renderTree(nodes) {
    const box = node("div", "scan-tree");
    if (!nodes.length) { box.append(node("div", "hint", "没有可展示的目录。")); return box; }
    for (const item of nodes) {
      const row = node("div", "tree-row");
      append(row,
        node("span", "indent", "  ".repeat(Math.max(0, (item.depth || 1) - 1)) + (item.kind === "dir" ? "▸" : "·")),
        node("span", "", item.name || item.path),
        node("span", "count", (item.files ?? 0) + " files"));
      box.append(row);
    }
    return box;
  }

  async function doPlan() {
    const path = $("sourcePath").value.trim();
    $("btnPlan").disabled = true;
    try {
      const doc = await action("import-plan", {
        path,
        name: $("projectName").value.trim(),
        goal: $("goalText").value.trim(),
        import_mode: $("importMode").value,
      });
      S.plan = doc;
      renderPlan(doc);
      if (doc.already_registered) {
        toast("同一源码身份已登记，未重复写入", "good");
        await selectProject(doc.project_id);
      }
    } catch (err) {
      toast(err.message, "bad");
    } finally {
      $("btnPlan").disabled = false;
    }
  }

  function renderPlan(plan) {
    const box = $("planResult");
    clear(box);
    box.classList.remove("hidden");
    $("applyResult").classList.add("hidden");
    if (plan.already_registered) {
      box.append(banner("good", "✓", "该源码身份已经在注册表中：" + plan.project_id + "。没有创建副本。"));
      return;
    }
    const writes = plan.writes || [];
    const conflictRows = (plan.conflicts || []).map((c) => [c.path, c.kind, c.blocking ? "阻塞" : "提示", c.note || ""]);

    box.append(banner(plan.can_apply ? "warn" : "bad", plan.can_apply ? "!" : "×",
      plan.can_apply
        ? "导入计划已生成，尚未写入。确认后才会创建目标目录并登记。"
        : "存在阻塞冲突，不能导入；请先处理下列文件。"));
    box.append(kv([
      ["项目 ID", plan.project_id],
      ["源目录", plan.source],
      ["目标", plan.target],
      ["导入方式", plan.import_mode],
      ["目标栈", ((plan.scan || {}).stack || {}).primary_label],
      ["默认授权", "只读（写模式需 CLI 审批）"],
    ]));
    box.append(section("将要写入的内容", table(["路径", "类型", "说明"],
      writes.map((w) => [w.path, w.kind, w.note || ""]))));
    if (conflictRows.length) {
      box.append(section("冲突", table(["路径", "类型", "级别", "说明"], conflictRows)));
    }
    const actions = node("div", "flex");
    if (plan.can_apply) {
      const apply = button("确认导入", "primary", () => doApply(plan.token));
      const cancel = button("取消", "ghost", () => {
        $("planResult").classList.add("hidden");
        S.plan = null;
      });
      actions.append(apply, cancel);
      $("btnApply").classList.remove("hidden");
      $("btnApply").disabled = false;
      $("btnCancelPlan").classList.remove("hidden");
    }
    box.append(actions);
  }

  async function doApply(token) {
    $("btnApply").disabled = true;
    try {
      const doc = await action("import-apply", { token });
      $("planResult").classList.add("hidden");
      $("btnApply").classList.add("hidden");
      $("btnCancelPlan").classList.add("hidden");
      S.plan = null;
      const box = $("applyResult");
      clear(box);
      box.classList.remove("hidden");
      const ready = doc.status === "READY" && doc.task_ready === true && doc.ok === true;
      const registered = doc.status === "REGISTERED_NOT_READY";
      const message = doc.message || doc.warning || doc.code || "服务未确认项目已就绪";
      box.append(banner(ready ? "good" : registered ? "warn" : "bad", ready ? "✓" : "!", message));
      if (registered) box.append(node("p", "hint", "排查后可用页面上的重新同步入口处理此项目。"));
      if (!ready && !registered) box.append(node("p", "hint", "处理以上原因后，可保留输入重新生成导入计划。"));
      box.append(kv([
        ["项目 ID", doc.project_id],
        ["目标", ((doc.profile || {}).target || {}).path],
        ["只读授权", (((doc.profile || {}).grant || {}).active_id) || "未生效"],
        ["K07", (((doc.profile || {}).k07 || {}).revision) || "未投影"],
        ["警告", doc.warning || "无"],
      ]));
      await refreshProjects();
      if (doc.project_id && (registered || ready)) await selectProject(doc.project_id);
      if (ready) toast("工程已就绪，只读权限已生效", "good");
    } catch (err) {
      toast(err.message, "bad");
    } finally {
      $("btnApply").disabled = false;
    }
  }

  // ---------------------------------------------------------------- detail
  function renderDetail() {
    const d = S.detail;
    if (!d) return;
    $("detailName").textContent = d.profile.display_name || d.project_id;
    $("detailId").textContent = d.project_id + " · " + ((d.profile.stack || {}).primary_label || "未识别");
    setPill($("detailRegistered"),
      d.registry.registered ? "已登记" : "已解除登记",
      d.registry.registered ? "good" : "warn");
    renderOverview();
    renderPermissions();
    renderTimeline();
    renderExit();
    tabButton(S.tab);
  }

  function tabButton(name) {
    for (const b of $("detailTabs").querySelectorAll(".tab")) {
      b.classList.toggle("active", b.dataset.tab === name);
    }
    for (const name2 of ["overview", "permissions", "timeline", "exit"]) {
      $("tab-" + name2).classList.toggle("hidden", name2 !== name);
    }
  }

  function renderOverview() {
    const d = S.detail;
    const box = $("tab-overview");
    clear(box);
    const profile = d.profile;
    const scan = profile.scan_summary || {};
    const stack = profile.stack || {};
    const counts = (scan.exclusions || {}).counts || {};
    const access = d.access || {};

    box.append(banner(access.read ? "good" : "warn", access.read ? "✓" : "!",
      access.read
        ? "只读访问已生效：" + (d.grants.active.mode === "read_only" ? "只读授权" : "可写授权（源仍只读）") +
          "，K07 工程 " + (d.k07.entry ? d.k07.entry.id : "—") + "。"
        : "当前没有生效的读取授权；K07 对源目录默认拒绝。"));
    const stats = node("div", "grid-3");
    append(stats,
      stat((scan.totals || {}).files ?? 0, "纳入清单文件"),
      stat(((scan.totals || {}).bytes_human) || "0 B", "源码体积"),
      stat(d.grants.counts.active ?? 0, "活动授权"));
    box.append(stats);

    box.append(section("项目身份", kv([
      ["项目 ID", profile.project_id],
      ["显示名", profile.display_name],
      ["状态", profile.status],
      ["导入方式", profile.import_mode],
      ["源目录", (profile.source || {}).path],
      ["目标目录", (profile.target || {}).path],
      ["source identity", (profile.source || {}).identity_digest],
      ["指纹", (profile.fingerprint || {}).digest],
      ["Git", (profile.git || {}).state + " / " + ((profile.git || {}).branch || "—")],
      ["K07", (d.k07.entry || {}).id || "未投影"],
    ])));

    const evRows = (stack.evidence || []).map((e) => [e.path, e.kind, e.weight, e.note || ""]);
    box.append(section("技术栈与证据（" + (stack.confidence || "low") + "）",
      (stack.frameworks || []).length
        ? node("div", "flex", (stack.frameworks || []).map((f) => tag(f.name, "accent")))
        : node("div", "hint", "没有框架证据。"),
      evRows.length ? table(["证据文件", "类型", "权重", "说明"], evRows)
        : node("div", "hint", "没有足够证据。")));

    const cmdRows = [];
    for (const t of (profile.tests || [])) {
      if (t.command) cmdRows.push(["测试", t.label, t.command, "仅建议"]);
    }
    for (const b of (profile.build || [])) {
      for (const c of (b.commands || [])) cmdRows.push(["构建", b.label, c.command, "仅建议"]);
    }
    box.append(section("项目级测试/构建命令（不会自动执行）",
      cmdRows.length ? table(["类型", "来源", "命令", "状态"], cmdRows)
        : node("div", "hint", "没有检测到命令。")));

    box.append(section("排除项（凭据仅计数）",
      table(["类别", "数量"], Object.entries(counts))));

    const templates = profile.templates || {};
    box.append(section("项目级任务模板与成本策略",
      node("div", "flex", (templates.tasks || []).map((t) => tag(t.title, "accent"))),
      kv([
        ["建议工作流", templates.suggested_workflow || "—"],
        ["成本模式", (templates.cost_policy || {}).mode || "—"],
        ["本地优先", String((templates.cost_policy || {}).prefer_local)],
        ["并行上限", String((templates.cost_policy || {}).max_parallel)],
        ["启动预算", String((templates.cost_policy || {}).launch_budget)],
        ["在线 Worker", (templates.cost_policy || {}).online_workers || "未改变"],
      ]),
      node("div", "hint", (templates.cost_policy || {}).note || "")));
  }

  function renderPermissions() {
    const d = S.detail;
    const box = $("tab-permissions");
    clear(box);
    const active = (d.grants || {}).active;
    if (active) {
      const card = node("div", "banner " + (active.mode === "read_only" ? "good" : "warn"));
      const body = node("div");
      append(body,
        node("b", "", "当前授权 · " + (MODE_LABEL[active.mode] || active.mode)),
        node("div", "hint", "grant " + active.grant_id + " · 到期 " + fmtTime(active.expires_at) +
          (active.workspace ? " · workspace " + active.workspace : "")),
        node("div", "hint", "K07 revision " + (active.k07_revision || "—")));
      const revoke = button("撤销该授权", "danger sm", () => doRevoke(active));
      body.append(revoke);
      card.append(node("span", "icon", "✓"), body);
      box.append(card);
    } else {
      box.append(banner("warn", "!", "没有活动授权。K07 对源目录默认拒绝读取。"));
    }

    box.append(banner("", "i",
      "权限变更预览不会生效。批准只能在真实终端执行：UI/API 没有 approve 动作。"));

    const form = node("div", "grid-2");
    const left = node("div");
    const mode = node("select", "select");
    for (const [value, label] of Object.entries(MODE_LABEL)) {
      const option = node("option", "", label);
      option.value = value;
      mode.append(option);
    }
    const writes = node("textarea", "textarea");
    writes.placeholder = "每行一条相对路径规则，例如 notes/** 或 docs/*.md";
    const expiry = node("input", "input");
    expiry.type = "number";
    expiry.min = "0";
    expiry.step = "1";
    expiry.value = "24";
    const readSource = node("input");
    readSource.type = "checkbox";
    readSource.checked = true;
    const readWrap = node("label", "hint");
    append(readWrap, readSource, node("span", "", " 允许读取已登记工程（写模式仍只写工作区)"));

    function syncMode() {
      const readOnly = mode.value === "read_only";
      writes.disabled = readOnly;
      expiry.disabled = readOnly;
      if (readOnly) writes.value = "";
      readWrap.classList.toggle("hidden", readOnly);
    }
    mode.addEventListener("change", syncMode);
    append(left,
      field("授权模式", mode),
      field("可写相对路径", writes, "源工程永远不会被原地写入；写入落在任务独占工作区。"),
      field("有效期（小时）", expiry, "可写模式必填，上限 168 小时；只读默认 720 小时。"),
      readWrap);
    const previewBtn = button("生成权限变更预览", "primary", () => doGrantPreview(mode.value, writes.value, expiry.value, readSource.checked));
    left.append(previewBtn);
    const right = node("div");
    right.append(banner("warn", "!",
      "指定文件可写 = 只写独占工作区，不是原地改源。K07 当前没有写工具；写租约只是应用层约束。"));
    form.append(left, right);
    box.append(form);

    const result = node("div", "hidden");
    result.id = "grantPreviewResult";
    box.append(result);

    if ((d.grants.pending || []).length) {
      box.append(section("待审批", table(["票据", "模式", "到期"],
        (d.grants.pending || []).map((g) => [g.ticket || "—", MODE_LABEL[g.mode] || g.mode, fmtTime(g.ticket_expires_at)]))));
    }
    if ((d.grants.history || []).length) {
      box.append(section("授权历史", table(["时间", "动作", "角色", "说明"],
        (d.grants.history || []).map((g) => [fmtTime(g.revoked_at || g.approved_at || g.created_at),
          g.status, g.approver || g.requested_by || "—", g.revoke_reason || g.mode || ""]))));
    }
  }

  async function doGrantPreview(mode, writeText, expires, readSource) {
    try {
      const doc = await action("grant-preview", {
        project_id: S.detail.project_id,
        mode,
        write_allow: writeText.split(/\r?\n/).map((s) => s.trim()).filter(Boolean),
        expires_hours: expires === "" ? null : Number(expires),
        read_source: readSource,
      });
      renderGrantPreview(doc);
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  function renderGrantPreview(doc) {
    const result = $("grantPreviewResult");
    clear(result);
    result.classList.remove("hidden");
    result.append(banner("warn", "!", "预览已生成，尚未生效。必须在真实终端执行审批命令。"));
    result.append(kv([
      ["模式", MODE_LABEL[doc.grant.mode] || doc.grant.mode],
      ["票据", doc.ticket],
      ["过期", fmtTime(doc.grant.expires_at)],
      ["工作区", doc.diff.workspace || "无（只读）"],
      ["替换", doc.diff.current_grant_id || "无"],
    ]));
    result.append(section("读取根", table(["别名", "路径"],
      (doc.diff.read_roots || []).map((r) => [r.alias, r.path]))));
    if ((doc.diff.write_allow || []).length) {
      result.append(section("可写规则", node("div", "flex",
        doc.diff.write_allow.map((p) => tag(p, "warn")))));
    }
    result.append(section("风险与边界", kv([
      ["OS 隔离", "否（应用层路径检查）"],
      ["源工程写入", "禁止"],
      ["写入范围", "独占工作区"],
      ["凭据排除", String(doc.risks.credentials_excluded)],
      ["reparse", String(doc.risks.reparse_points)],
      ["hardlink", String(doc.risks.hardlinks)],
      ["扫描截断", doc.risks.truncated_scan ? "是" : "否"],
    ]), node("div", "hint", (doc.risks.notes || []).join(" / "))));
    const command = doc.approval.command;
    result.append(section("本地审批入口（复制到终端）", code(command),
      node("div", "flex",
        button("复制命令", "sm", () => copyText(command)),
        node("span", "hint", "审批后点击右上角刷新，K07 按新 revision 生效。"))));
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      toast("已复制", "good");
    } catch (err) {
      window.prompt("复制以下命令", text);
    }
  }

  async function doRevoke(grant) {
    const ok = await confirmModal("撤销授权",
      "撤销后 K07 立即按新 revision 拒绝该工程的读取。不会删除任何项目文件。",
      "撤销", true);
    if (!ok) return;
    try {
      const doc = await action("grant-revoke", { grant_id: grant.grant_id, reason: "ui revoke" });
      toast("授权已撤销；K07 revision " + ((doc.k07 || {}).revision || "—"), "good");
      await selectProject(S.detail.project_id, false);
      await refreshProjects();
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  function renderTimeline() {
    const box = $("tab-timeline");
    clear(box);
    const t = S.detail.timeline;
    if (!t) { box.append(node("div", "hint", "没有时间线数据。")); return; }
    if (t.state !== "active") {
      box.append(banner("warn", "!", t.note || "项目已退出或不可用。"));
      return;
    }
    const counts = t.counts || {};
    const stats = node("div", "grid-3");
    append(stats,
      stat(counts.steps ?? 0, "步骤"),
      stat(counts.artifacts ?? 0, "产物"),
      stat(counts.events ?? 0, "事件"));
    box.append(stats);
    box.append(section("任务步骤", (t.tasks || []).length
      ? table(["步骤", "状态", "Agent", "产物", "错误"], (t.tasks || []).map((s) => [
        s.title || s.step_id, s.status || "—", s.agent || "—", s.artifacts ?? 0, s.error || ""]))
      : node("div", "hint", "尚未运行任务。")));
    if ((t.controller && t.controller.tasks || []).length) {
      box.append(section("Controller 任务", table(["ID", "状态", "角色"],
        t.controller.tasks.map((x) => [x.id || x.task_id || "—", x.status || "—", x.role || "—"]))));
    }
    box.append(section("产物", (t.artifacts.items || []).length
      ? table(["路径", "状态", "SHA"], t.artifacts.items.map((a) => [a.path, a.status || "—", (a.sha256 || "").slice(0, 12)]))
      : node("div", "hint", "没有产物。")));
    box.append(section("项目记忆", (t.memory.items || []).length
      ? table(["时间", "类型", "内容"], t.memory.items.map((m) => [fmtTime(m.at), m.kind || "—", m.text || ""]))
      : node("div", "hint", "没有记忆记录。" + (t.memory.note ? " " + t.memory.note : ""))));
    const events = (t.history || {}).events || [];
    box.append(section("历史事件", events.length ? timelineList(events) : node("div", "hint", "没有历史事件。")));
  }

  function timelineList(events) {
    const wrap = node("div", "timeline");
    for (const event of events) {
      const item = node("div", "tl-item" + (event.kind === "step_failed" ? " bad" : " done"));
      append(item,
        node("div", "tl-title", event.kind || "event"),
        node("div", "tl-meta", fmtTime(event.at) + (event.step_id ? " · " + event.step_id : "")),
        event.detail ? node("div", "hint", event.detail) : null);
      wrap.append(item);
    }
    return wrap;
  }

  function renderExit() {
    const box = $("tab-exit");
    clear(box);
    const d = S.detail;
    box.append(banner("warn", "!",
      "安全退出默认只解除登记并撤销授权；不删除项目目录、源码、.agenthub_personal 或任何产物。"));
    const profile = d.profile;
    if (profile.status === "exited") {
      const preservation = (profile.exit || {}).preservation || {};
      box.append(banner(preservation.ok ? "good" : "bad", preservation.ok ? "✓" : "!",
        preservation.ok
          ? "已退出登记；复核 " + preservation.preserved_files + "/" + preservation.checked_files + " 个文件未变。"
          : "已退出登记，但文件复核不完整；请查看明细。"));
      box.append(kv([
        ["退出时间", fmtTime(profile.exited_at)],
        ["删除文件", String((profile.exit || {}).deleted_files ?? 0)],
        ["缺失", (preservation.missing || []).join(", ") || "无"],
        ["变化", (preservation.changed || []).join(", ") || "无"],
      ]));
      return;
    }
    const actions = node("div", "flex");
    actions.append(button("安全退出（只解除登记）", "danger", () => doExit()));
    box.append(actions);
    box.append(node("div", "hint", "如果项目处于只读授权，退出前会先撤销授权，再解除注册表登记。"));
  }

  async function doExit() {
    const ok = await confirmModal("安全退出项目",
      "只解除登记并撤销授权，不删除任何项目文件。此操作不可通过本页撤销。",
      "解除登记", true);
    if (!ok) return;
    try {
      const doc = await action("exit", { project_id: S.detail.project_id });
      toast(doc.message || "已退出", doc.ok ? "good" : "bad");
      await selectProject(S.detail.project_id, false);
      await refreshProjects();
    } catch (err) {
      toast(err.message, "bad");
    }
  }

  // ---------------------------------------------------------------- wiring
  $("btnScan").addEventListener("click", doScan);
  $("btnPlan").addEventListener("click", doPlan);
  $("btnApply").addEventListener("click", () => { if (S.plan) doApply(S.plan.token); });
  $("btnCancelPlan").addEventListener("click", () => {
    $("planResult").classList.add("hidden");
    $("btnApply").classList.add("hidden");
    $("btnCancelPlan").classList.add("hidden");
    S.plan = null;
  });
  $("btnRefresh").addEventListener("click", refreshProjects);
  $("btnDetailRefresh").addEventListener("click", async () => {
    if (S.detail) await selectProject(S.detail.project_id, false);
    await refreshProjects();
  });
  $("btnCloseDetail").addEventListener("click", () => $("detailPanel").classList.add("hidden"));
  $("sourcePath").addEventListener("keydown", (event) => { if (event.key === "Enter") doScan(); });
  for (const tab of $("detailTabs").querySelectorAll(".tab")) {
    tab.addEventListener("click", () => { S.tab = tab.dataset.tab; tabButton(S.tab); });
  }

  boot();
})();

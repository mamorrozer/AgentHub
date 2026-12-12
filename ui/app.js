/* AgentHub v0.4.0 — shell boot, routing, actions, secondary pane. */

import {
  $, $$, esc, icon, api, state, toast, announce, copyText, openModal, closeModal,
  openDrawer, closeDrawer, handoffText, approvalCommand, sourceText, truthBadge,
  projectName, projectRow, currentProject, fmtTime, num, st, chip, truthKey,
} from "./core.js";
import {
  renderHome, renderProjects, renderTasks, renderAI, renderWorkspace, renderTesting,
  renderDev, renderSettings, taskDrawerHtml,
} from "./views.js";

const RENDER = {
  home: renderHome, projects: renderProjects, tasks: renderTasks, ai: renderAI,
  workspace: renderWorkspace, testing: renderTesting, dev: renderDev, settings: renderSettings,
};
const DEFAULT_SUB = {
  projects: "overview", tasks: "overview", ai: "clients", workspace: "browser",
  testing: "overview", dev: "overview", settings: "general",
};
const NAV = ["home", "projects", "tasks", "ai", "workspace", "testing", "dev", "settings"];

let channel = null;
try { channel = new BroadcastChannel("agenthub-v040"); } catch (e) { channel = null; }

function applyTheme() {
  const mode = state.theme;
  const actual = mode === "system"
    ? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark")
    : mode;
  document.documentElement.dataset.theme = actual;
  const use = $("#themeIcon use");
  if (use) use.setAttribute("href", actual === "dark" ? "#i-sun" : "#i-moon");
  $("#btnTheme")?.setAttribute("title", actual === "dark" ? "切换到浅色" : "切换到深色");
  $$("[data-theme-set]").forEach((b) => {
    const wanted = b.dataset.themeSet;
    b.classList.toggle("on", wanted === mode || (mode === "system" && wanted === "system"));
  });
}

function applyDensity() {
  document.documentElement.dataset.density = state.density;
  $$("[data-density-set]").forEach((b) => b.classList.toggle("on", b.dataset.densitySet === state.density));
}

function setTheme(mode) {
  state.theme = mode;
  localStorage.setItem("agenthub.v040.theme", mode);
  applyTheme();
}

function setDensity(mode) {
  state.density = mode;
  localStorage.setItem("agenthub.v040.density", mode);
  applyDensity();
}

function sourceClass(source) {
  if (source === "legacy") return "synthetic";
  const k = truthKey(source);
  return ["live", "offline", "synthetic", "unconfigured", "unavailable", "failed"].includes(k) ? k : "unconfigured";
}

function syncUrl(extra = {}) {
  const params = new URLSearchParams(location.search);
  params.set("view", state.view);
  if (state.sub) params.set("sub", state.sub); else params.delete("sub");
  if (state.project) params.set("project", state.project); else params.delete("project");
  if (state.source && state.source !== "auto") params.set("source", state.source); else params.delete("source");
  if (state.filter === "all") params.delete("task_status");
  else params.set("task_status", state.filter);
  Object.entries(extra).forEach(([k, v]) => v ? params.set(k, v) : params.delete(k));
  history.replaceState(null, "", `${location.pathname}?${params.toString()}`);
}

function readSub(view) {
  const params = new URLSearchParams(location.search);
  const s = params.get("sub");
  const allowed = ["projects", "tasks", "ai", "workspace", "testing", "dev", "settings"].includes(view)
    ? ({ projects: ["overview", "files", "memory", "artifacts", "timeline"], tasks: ["overview", "drafts", "batches", "dag", "results", "approvals"], ai: ["clients", "models", "routing", "cost"], workspace: ["browser", "desktop", "sessions"], testing: ["overview", "requirements", "cases", "matrix", "defects", "evidence"], dev: ["overview", "tasks", "patches", "conflicts", "merge"], settings: ["general", "diagnostics", "interface", "security", "legend"] })[view] || []
    : [];
  return s && allowed.includes(s) ? s : DEFAULT_SUB[view] || "";
}

function setView(view, sub = "") {
  if (!NAV.includes(view)) view = "home";
  state.view = view;
  state.sub = sub || readSub(view);
  syncUrl();
  applyActiveNav();
  render();
  $("#main").scrollTo?.({ top: 0 });
}

function applyActiveNav() {
  $$(".nav-item").forEach((b) => {
    const on = b.dataset.view === state.view;
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  });
  $("#crumbView").textContent = ({
    home: "首页", projects: "项目", tasks: "任务", ai: "AI", workspace: "工作空间",
    testing: "软件测试", dev: "开发协作", settings: "设置",
  })[state.view] || "首页";
  const subLabel = {
    projects: { overview: "概览", files: "文件权限", memory: "项目记忆", artifacts: "产物与报告", timeline: "时间线" },
    tasks: { overview: "概览", drafts: "草稿", batches: "批次", dag: "DAG", results: "结果", approvals: "审批" },
    ai: { clients: "客户端", models: "模型与额度", routing: "路由决策", cost: "成本" },
    workspace: { browser: "独立浏览器", desktop: "独立桌面", sessions: "会话与证据" },
    testing: { overview: "总览", requirements: "需求", cases: "用例", matrix: "靶标矩阵", defects: "缺陷", evidence: "证据" },
    dev: { overview: "总览", tasks: "任务拆分", patches: "补丁", conflicts: "冲突", merge: "合并与发行" },
    settings: { general: "版本与数据根", diagnostics: "诊断", interface: "界面与副屏", security: "安全边界", legend: "状态定义" },
  }[state.view] || {};
  const sub = $("#crumbSub");
  if (state.sub && subLabel[state.sub]) {
    sub.hidden = false;
    sub.textContent = "/ " + subLabel[state.sub];
  } else { sub.hidden = true; }
  document.title = `AgentHub · ${$("#crumbView").textContent}${state.sub && subLabel[state.sub] ? " · " + subLabel[state.sub] : ""}`;
}

async function load(showToast = false) {
  if (state.loading) return;
  state.loading = true;
  $("#view").innerHTML = `<div class="panel"><div class="muted">正在读取 ${esc(({ home: "首页", projects: "项目", tasks: "任务", ai: "AI", workspace: "工作空间", testing: "软件测试", dev: "开发协作", settings: "设置" })[state.view])}…</div></div>`;
  try {
    const model = await api.model(state.source);
    model.source_mode = state.source === "auto" ? "auto" : state.source;
    state.model = model;
    window.__AH_MODEL__ = model;
    window.__AH_FILTER__ = state.filter;
    if (!state.project || !(model.projects || []).some((p) => p.id === state.project)) {
      state.project = model.current_project || ((model.projects || [])[0] || {}).id || "";
    }
    fillProjects();
    fillShell();
    render();
    if (showToast) toast("已刷新");
    channel?.postMessage({ type: "model", project: state.project, source: model.source, version: model.version });
  } catch (err) {
    state.error = err;
    state.model = null;
    window.__AH_MODEL__ = null;
    renderError(err);
  } finally {
    state.loading = false;
  }
}

function fillProjects() {
  const sel = $("#projectSelect");
  const list = (state.model && state.model.projects) || [];
  sel.innerHTML = list.length
    ? list.map((p) => {
        const c = p.counts || {};
        const tail = c.total ? ` · ${c.completed || 0}/${c.total}` : "";
        return `<option value="${esc(p.id)}">${esc(p.name)}${esc(tail)}</option>`;
      }).join("")
    : `<option value="">（无工程）</option>`;
  if (list.some((p) => p.id === state.project)) sel.value = state.project;
}

function fillShell() {
  const m = state.model;
  if (!m) return;
  const src = sourceClass(m.source);
  $("#sourceChip").className = `source-chip ${src}`;
  $("#sourceChipText").textContent = sourceText(m.source);
  $("#railSource").textContent = sourceText(m.source);
  $("#railSource").className = `rail-mode ${src}`;
  $("#railVersion").textContent = `v${m.version || "0.4.2"} · ${m.source === "synthetic" ? "合成样本" : m.source === "legacy" ? "L05 兼容回退" : "实时数据"}`;
  const h = m.home || {};
  const actions = h.actions || [];
  const failed = (m.tasks && m.tasks.summary && m.tasks.summary.failed) || 0;
  const defects = (m.testing && m.testing.counts && m.testing.counts.confirmed_defects) || 0;
  const devErrors = (m.dev && m.dev.project && m.dev.project.counts && m.dev.project.counts.conflict_errors) || 0;
  const setCount = (id, n, tone = "") => {
    const el = $(id);
    if (!el) return;
    el.hidden = !n;
    el.textContent = n;
    el.className = `nav-count ${tone}`;
  };
  setCount("#navHomeCount", actions.length);
  $("#navProjectCount").textContent = (m.projects || []).length;
  setCount("#navTaskCount", failed);
  setCount("#navTestCount", defects, "quiet");
  $("#navAiDot").hidden = !(m.ai && m.ai.summary && (m.ai.summary.blocked || (m.ai.summary.online_worker === "unavailable")));
  $("#navDevDot").hidden = !devErrors;

  const s = m.source;
  const banner = $("#banner");
  banner.className = `banner ${sourceClass(s)}`;
  if (m.fallback_reason) {
    banner.innerHTML = `<strong>兼容回退</strong> — 统一接口不可用（${esc(m.fallback_reason)}），已回退到 L05 只读 Fixture；这是兼容契约数据，不是真实验证。未接入的模块显示具体原因，不伪造数据。
      <span class="banner-link" data-go="settings" data-go-sub="diagnostics" role="button" tabindex="0">查看诊断</span>`;
    banner.hidden = false;
  } else if (s === "legacy") {
    banner.innerHTML = `<strong>L05 兼容模式</strong> — 显式使用 v0.3.0 Fixture 契约，仅验证界面兼容层；S07 / S09 等未接入模块会显示具体原因。
      <span class="banner-link" data-go="settings" data-go-sub="general" role="button" tabindex="0">接口与替换方式</span>`;
    banner.hidden = false;
  } else if (s === "synthetic") {
    banner.innerHTML = `<strong>合成数据</strong> — T01 集成结果尚未接入本 UI，本页全部为 v0.4.0 UI 合成样本；不连接 Worker、模型、桌面或 VM，不写预算账本。
      <span class="banner-link" data-go="settings" data-go-sub="general" role="button" tabindex="0">接口与替换方式</span>
      <span class="banner-link" data-go="settings" data-go-sub="legend" role="button" tabindex="0">状态定义</span>`;
    banner.hidden = false;
  } else if (s === "live") {
    banner.hidden = true;
  } else {
    banner.innerHTML = `<strong>${esc(sourceText(s))}</strong> — ${esc((m.limitations || [])[0] || "请查看设置页的服务状态。")}`;
    banner.hidden = false;
  }
}

function render() {
  if (!state.model) return;
  applyActiveNav();
  applyTheme();
  applyDensity();
  const renderer = RENDER[state.view];
  $("#view").innerHTML = renderer(state.model);
  if (state.view === "projects" && state.sub === "memory") {
    loadS06Context();
  }
}

async function loadS06Context() {
  const box = $("#s06ContextBox");
  if (!box) return;
  const pid = currentProject();
  if (!pid) {
    box.innerHTML = `<div class="empty">请先选择一个项目</div>`;
    return;
  }
  box.innerHTML = `<div class="muted small">正在读取 S06 工程上下文…</div>`;
  try {
    const res = await api.getJSON(`/api/l06/context/overview?project=${encodeURIComponent(pid)}`);
    if (!res.available) {
      box.innerHTML = `<div class="warnbox">${esc(res.reason || "S06 上下文模块未安装")}</div>`;
      return;
    }
    const p = res.panel || {};
    const counts = p.counts || {};
    const proj = p.project || {};
    const store = p.store || {};
    const items = (p.claims_preview || p.highlights || []).slice(0, 8);
    box.innerHTML = `
      <div class="kv">
        <span class="k">项目根</span><span class="v mono tiny">${esc(proj.root || "—")}</span>
        <span class="k">存储位置</span><span class="v mono tiny">${esc(store.dir || store.root || "—")}</span>
        <span class="k">证据源 / 声明 / 冲突</span><span class="v"><b>${esc(counts.sources ?? 0)}</b> 个证据源 · <b>${esc(counts.claims ?? 0)}</b> 条声明 · <b>${esc(counts.conflicts ?? 0)}</b> 个冲突</span>
      </div>
      ${items.length ? `<div class="list mt-s">${items.map((c) => `<div class="list-item"><span class="chip blue">${esc(c.class || c.kind || "fact")}</span><div class="li-main"><div class="li-title">${esc(c.text || c.subject || "")}</div><div class="li-sub mono tiny">${esc(c.source || c.path || "")}</div></div></div>`).join("")}</div>` : `<div class="notice mt-s">已索引 ${esc(counts.sources ?? 0)} 个证据源。</div>`}`;
  } catch (err) {
    box.innerHTML = `<div class="dangerbox">${esc(err.code || "S06_ERROR")} · ${esc(err.message)}</div>`;
  }
}

function renderError(err) {
  $("#sourceChip").className = "source-chip unconfigured";
  $("#sourceChipText").textContent = "未接入";
  $("#railSource").textContent = "未接入";
  $("#railSource").className = "rail-mode unconfigured";
  $("#banner").hidden = true;
  $("#view").innerHTML = `<div class="page-head"><div><h1>无法读取界面数据</h1>
    <p class="lede">没有静默切换到合成数据。请修复接口，或尝试 L05 兼容接口。</p></div></div>
    <div class="panel"><div class="dangerbox"><b>${esc(err.code || "READ_FAILED")}</b> · ${esc(err.message)}</div>
      <div class="row mt wrap">
        <button class="btn btn-sm" data-act="refresh">重试</button>
        <button class="btn btn-sm" data-source-set="legacy">尝试 L05 兼容接口</button>
      </div>
      <div class="notice mt-s">UI 不会把失败画成“暂无数据”，也不会用合成数据冒充真实状态。</div>
    </div>`;
}

/* ---------------- secondary pane ---------------- */
function renderSecondary() {
  document.body.classList.add("pane-mode");
  const m = state.model;
  if (!m) return;
  const actions = ((m.home || {}).actions || []).slice(0, 6);
  const running = (((m.tasks || {}).groups || {}).running) || [];
  const approvals = ((m.tasks || {}).approvals) || [];
  $("#crumbView").textContent = "处理队列";
  $("#crumbSub").hidden = false;
  $("#crumbSub").textContent = "副屏";
  $("#sourceChip").className = `source-chip ${sourceClass(m.source)}`;
  $("#sourceChipText").textContent = sourceText(m.source);
  $("#view").innerHTML = `<div class="page-head"><div><h1>处理队列</h1>
    <p class="lede">副屏只读：查看待处理、运行中与审批。审批仍需回到主窗口或本机控制台。</p></div>
    <div class="head-actions"><span class="tiny faint">${esc(projectName(currentProject()))}</span></div></div>
    <div class="panel"><div class="panel-head"><h2>需要你处理</h2><span class="hint">${actions.length}</span></div>
      <div class="list">${actions.map((a) => `<div class="list-item"><div class="li-main">
        <div class="li-title">${esc(a.title)} ${truthBadge(a.truth, "")}</div>
        <div class="li-sub">${esc(a.why)}</div></div></div>`).join("") || `<div class="empty">没有待处理事项</div>`}</div>
    </div>
    <div class="panel mt"><div class="panel-head"><h2>运行中</h2><span class="hint">${running.length}</span></div>
      <div class="list">${running.map((t) => `<div class="list-item"><div class="li-main"><div class="li-title mono">${esc(t.step_id)} · ${esc(t.title)}</div><div class="li-sub">${esc(t.agent)} · ${esc(projectName(t.project))}</div></div><div class="li-end">${st(t.status)}</div></div>`).join("") || `<div class="empty">没有运行中的步骤</div>`}</div>
    </div>
    <div class="panel mt"><div class="panel-head"><h2>待审批</h2><span class="hint">${approvals.length}</span></div>
      ${approvals.map((a) => `<div class="approval-card mt-s"><div class="spread"><span class="ac-id">${esc(a.id)}</span>${st(a.state || "PENDING")}</div>
        <div class="ac-title">${esc(a.kind === "budget" ? `预算申请 · ${a.client} ${a.amount} 次` : a.task_id ? `任务审批 · ${a.task_id}` : "审批事项")}</div>
        <div class="ac-meta">${esc(projectName(a.project))} · ${esc(a.task_id ? `草稿有效至（本地） ${fmtTime(a.expires_at)}${a.approval_expires_at ? ` · 批准有效至（本地） ${fmtTime(a.approval_expires_at)}` : ""}` : `到期（本地） ${fmtTime(a.expires_at)}`)}</div>
        <div class="ac-cmd">${esc(a.command || "当前不可审批或执行")}${a.confirm_phrase ? `\n确认短语：${esc(a.confirm_phrase)}` : ""}</div>
        ${a.availability ? `<div class="notice">${esc(a.availability.code || "UNKNOWN")} · ${esc(a.note || "执行入口会重新验证")}</div>` : ""}
        <div class="ac-foot"><button class="btn btn-sm" data-copy="${esc(encodeURIComponent(approvalCommand(a)))}">${icon("i-copy")}复制命令</button><span class="faint">不能在此批准</span></div>
      </div>`).join("") || `<div class="empty">没有待审批</div>`}
    </div>
    <div class="notice mt">副屏与主窗口通过 BroadcastChannel 同步工程与刷新；副屏不持有审批接口。</div>`;
  $("#btnRefresh").onclick = () => load(true);
}

/* ---------------- actions ---------------- */
async function handleAct(name, el) {
  if (name === "refresh") { await load(true); return; }
  if (name === "close-modal") { closeModal(); return; }
  if (name === "close-drawer") { closeDrawer(); return; }
  if (name === "secondary") { openSecondary(); return; }
  if (name === "import" || name === "scan") { importWizard(name); return; }
  if (name === "new-draft") { draftModal(); return; }
  if (name === "probe") { probeModal(); return; }
  if (name === "export") {
    const rows = ((state.model.tasks || {}).artifacts || []).map((a) => `${a.path}\t${a.bytes ?? "?"}\t${a.sha256 || "MISSING"}\t${a.verified ? "verified" : "unverified"}`);
    copyText(rows.join("\n"), "产物清单已复制");
    return;
  }
  if (name === "simulate") { toast("合成界面：控件由本机服务执行，页面不直接操作真实进程。", "info"); return; }
  toast(`未实现的操作：${name}`, "err");
}

function importWizard(mode) {
  _pendingImportPlan = null;
  const body = `<div class="notice">S03 只读扫描与导入：不执行目标自带代码或脚本，不复制凭据（.env/密钥/.git/node_modules）。</div>
    <label class="field mt-s"><span>工程目录（绝对路径）</span><input id="importPath" placeholder="例如：C:\\Work\\my-project" autocomplete="off"></label>
    <label class="field"><span>导入方式</span><select id="importMode"><option value="attach">attach（原地只读接入）</option><option value="copy">copy（复制到数据区）</option></select></label>
    <label class="field"><span>显示名称（可选）</span><input id="importName" placeholder="默认取目录名"></label>
    <label class="field"><span>工程目标（可选）</span><input id="importGoal" placeholder="例如：修复核心缺陷并补充回归测试"></label>
    <div id="importResultBox" class="mt-s" role="status" aria-live="polite"></div>`;
  openModal(mode === "scan" ? "S03 只读扫描" : "S03 导入工程", body,
    `<button class="btn" data-act="close-modal">关闭</button><button class="btn btn-primary" data-act="import-run">开始只读扫描</button>`);
}

let _pendingImportPlan = null;

async function showScanResult() {
  const path = ($("#importPath")?.value || "").trim();
  const mode = $("#importMode")?.value || "attach";
  const name = ($("#importName")?.value || "").trim();
  const goal = ($("#importGoal")?.value || "").trim();
  const box = $("#importResultBox");
  if (!box || box.getAttribute("aria-busy") === "true") return;
  _pendingImportPlan = null;
  if (!path) { toast("请填写工程目录绝对路径", "err"); return; }
  setModalBusy(box, true);
  box.innerHTML = `<div class="muted small">正在调用 S03 只读扫描与导入计划…</div>`;
  try {
    const plan = await api.postJSON("/api/s03/action", {
      action: "import-plan", path, import_mode: mode, name, goal,
    });
    if (!box.isConnected || !$("#modal").open) return;
    if (plan.already_registered) {
      if (box) box.innerHTML = `<div class="warnbox">该工程已登记（${esc(plan.project_id)}），未重复导入。</div>`;
      return;
    }
    const scan = plan.scan || {};
    const stack = (scan.stack || {}).primary_label || (scan.stack || {}).primary || "未知";
    const files = ((scan.totals || {}).files ?? (scan.fingerprint || {}).file_count ?? "?");
    const secrets = (((scan.exclusions || {}).counts || {}).secret ?? 0);
    if (box) {
      box.innerHTML = `<div class="panel mt-s">
        <div class="row wrap" style="margin-bottom:8px">${truthBadge("live", "S03 真实扫描")}${chip(mode, "blue")}${chip(`排除敏感文件 ${secrets} 个`, "mint")}</div>
        <div class="kv">
          <span class="k">项目 ID</span><span class="v mono">${esc(plan.project_id)}</span>
          <span class="k">技术栈</span><span class="v">${esc(stack)} · 文件 ${esc(files)}</span>
          <span class="k">目标路径</span><span class="v mono tiny">${esc(plan.target)}</span>
        </div>
        ${(plan.blocking_conflicts || []).length ? `<div class="dangerbox mt-s">存在阻断冲突：${esc(plan.blocking_conflicts.map((c) => c.path).join(", "))}</div>` : ""}
      </div>`;
    }
    if (plan.can_apply && plan.token) {
      _pendingImportPlan = plan;
      $("#modalFoot").innerHTML = importFooter(mode === "copy" ? "确认复制并登记" : "确认只读接入", "import-apply");
    }
  } catch (err) {
    if (box.isConnected) box.innerHTML = `<div class="dangerbox">${esc(err.code || "SCAN_FAILED")} · ${esc(err.message)}</div>`;
  } finally {
    if (box.isConnected) setModalBusy(box, false);
  }
}

function importFooter(primary, action = "import-run") {
  return `<button class="btn" data-act="close-modal">关闭</button><button class="btn btn-primary" data-act="${action}">${primary}</button>`;
}

function setModalBusy(box, busy) {
  box.setAttribute("aria-busy", String(busy));
  box.closest("#modal").querySelectorAll("#modalBody input, #modalBody select, #modalBody textarea, #modalFoot .btn-primary")
    .forEach((control) => { control.disabled = busy; });
}

async function applyImportPlan() {
  const box = $("#importResultBox");
  if (!box || box.getAttribute("aria-busy") === "true") return;
  const token = _pendingImportPlan?.token;
  if (!token) { toast("请重新扫描并确认导入计划", "err"); return; }
  _pendingImportPlan = null;
  setModalBusy(box, true);
  box.textContent = "正在登记项目并检查只读权限与任务接入…";
  try {
    const res = await api.postJSON("/api/s03/action", { action: "import-apply", token },
      ["REGISTERED_NOT_READY", "REJECTED"]);
    if (!box.isConnected || !$("#modal").open) return;
    if (res.status === "READY" && res.task_ready === true && res.ok === true && res.project_id) {
      state.project = res.project_id;
      localStorage.setItem("agenthub.v040.project", state.project);
      syncUrl();
      closeModal();
      toast("工程导入成功");
      await load(false);
      return;
    }
    const registered = res.status === "REGISTERED_NOT_READY";
    const reason = res.message || res.warning || res.code || "服务未确认项目已就绪";
    const recovery = registered
      ? '<p>排查授权或登记问题后，可在项目管理页重新同步，已登记项目无需再次导入。</p><a href="/projects">打开项目管理</a>'
      : '<p>请处理以上原因，再重新扫描生成导入计划。</p>';
    box.innerHTML = `<div class="${registered ? "warnbox" : "dangerbox"}">
      <strong>${registered ? "已登记，尚未就绪" : "导入未完成"}</strong><p>${esc(reason)}</p>${recovery}</div>`;
    if (registered) await load(false);
  } catch (err) {
    if (box.isConnected) box.innerHTML = `<div class="dangerbox">${esc(err.code || "IMPORT_FAILED")} · ${esc(err.message)}</div>`;
  } finally {
    if (box.isConnected && $("#modal").open) {
      $("#modalFoot").innerHTML = importFooter("重新扫描");
      setModalBusy(box, false);
    }
  }
}

let _pendingDraft = null;
let _pendingDraftSource = "n02";

async function draftModal() {
  _pendingDraft = null;
  let form = null;
  try {
    form = await api.getJSON("/api/taskcenter/form");
  } catch (err) {
    toast("无法读取任务中心表单：" + err.message, "err");
    return;
  }
  const sources = (form.sources || []).filter((s) => s.state === "ok" || s.state === "no-ledger");
  const sourceObj = sources[0] || {};
  _pendingDraftSource = sourceObj.id || "n02";
  const readyProjects = (sourceObj.projects || []).filter((p) => p.state === "ok");
  const cur = currentProject();
  const curAlias = cur === "v030-demo" ? "v030-demo" : (cur ? `s03-${cur.replace(/_/g, "-").toLowerCase()}` : "");
  const projOptions = readyProjects.map((p) =>
    `<option value="${esc(p.id)}" ${p.id === cur || p.id === curAlias ? "selected" : ""}>${esc(p.name)} (${esc(p.id)})</option>`
  ).join("") || `<option value="">（没有就绪工程，请先导入）</option>`;
  const body = `<div class="grid grid-2">
    <label class="field"><span>模板</span><select id="draftTemplate"><option value="A_quick_fix">A · 快速修复</option><option value="B_parallel_dev">B · 并行开发</option><option value="C_software_testing">C · 软件测试</option><option value="D_release">D · 版本发行</option></select></label>
    <label class="field"><span>优先级</span><select id="draftPriority"><option>P1</option><option selected>P2</option><option>P3</option></select></label>
  </div>
  <label class="field"><span>目标（一句话）</span><textarea id="draftGoal" placeholder="例如：修复核心模块的边界条件并补充回归测试"></textarea></label>
  <label class="field"><span>工程（来自 S02/N02 已登记列表）</span><select id="draftProject">${projOptions}</select></label>
  <div id="draftResultBox" class="mt-s"></div>
  <div class="warnbox mt-s">草稿只写 inbox；批准与执行仍在本机终端执行。</div>`;
  openModal("S02 新建任务草稿", body,
    `<button class="btn" data-act="close-modal">取消</button><button class="btn btn-primary" data-act="draft-preview">校验并生成草稿</button>`);
}

async function showDraftPreview() {
  const goal = ($("#draftGoal")?.value || "").trim();
  if (!goal) { toast("请先填写目标", "err"); return; }
  const template = $("#draftTemplate")?.value || "A_quick_fix";
  const priority = $("#draftPriority")?.value || "P2";
  const project_id = $("#draftProject")?.value || "";
  const box = $("#draftResultBox");
  if (!project_id) { toast("没有可用的工程", "err"); return; }
  if (!box || box.getAttribute("aria-busy") === "true") return;
  _pendingDraft = null;
  setModalBusy(box, true);
  box.innerHTML = `<div class="muted small">正在通过 N02 协议校验器组装并校验草稿…</div>`;
  try {
    const res = await api.postJSON("/api/taskcenter/action", {
      action: "draft-compose",
      payload: { source: _pendingDraftSource, template, project_id, goal, priority },
    });
    if (!box.isConnected || !$("#modal").open) return;
    const check = res.check || {};
    if (check.ok !== true || !res.draft?.task_id) {
      const errs = (check.errors || []).map((e) => `${e.code}: ${e.message}`).join("；");
      if (box) box.innerHTML = `<div class="dangerbox">N02 协议校验未通过，禁止写入：${esc(errs)}</div>`;
      return;
    }
    if (box) {
      box.innerHTML = `<div class="panel">
        <div class="row wrap" style="margin-bottom:8px">${truthBadge("live", "N02 校验通过")}${chip(res.draft.task_id, "mint")}</div>
        <pre class="code" style="max-height:220px">${esc(JSON.stringify(res.draft, null, 2))}</pre>
      </div>`;
    }
    _pendingDraft = res.draft;
    $("#modalFoot").innerHTML = `<button class="btn" data-act="close-modal">取消</button><button class="btn btn-primary" data-act="draft-write">写入 N02 草稿箱</button>`;
  } catch (err) {
    if (box.isConnected) box.innerHTML = `<div class="dangerbox">${esc(err.code || "COMPOSE_FAILED")} · ${esc(err.message)}</div>`;
  } finally {
    if (box.isConnected) setModalBusy(box, false);
  }
}

async function writeDraftToInbox() {
  if (!_pendingDraft) { toast("没有已校验的草稿", "err"); return; }
  const box = $("#draftResultBox");
  if (!box || box.getAttribute("aria-busy") === "true") return;
  setModalBusy(box, true);
  try {
    const res = await api.postJSON("/api/taskcenter/action", {
      action: "draft-write",
      payload: { source: _pendingDraftSource, draft: _pendingDraft },
    });
    if (!box.isConnected || !$("#modal").open) return;
    const result = res.result || {};
    if (!result.path || (!result.written && !result.duplicate)) {
      throw new Error("服务未返回草稿写入凭证");
    }
    const tid = _pendingDraft.task_id;
    _pendingDraft = null;
    const message = result.duplicate ? "草稿已在 N02 草稿箱中" : "草稿已写入 N02 草稿箱";
    toast(message);
    const source = _pendingDraftSource;
    const scan = "agenthub-admin.cmd task-scan";
    box.innerHTML = `<div class="panel">
      <div class="row wrap">${truthBadge("live", message)} <code>${esc(tid)}</code></div>
      <p>在当前安装目录的 Windows 终端运行登记命令，再点击「跟踪此任务」。已登记的任务可直接跟踪。</p>
      <div class="row wrap"><code>${scan}</code>
        <button type="button" class="btn" data-copy="${encodeURIComponent(scan)}">复制登记命令</button></div>
      <p role="status" id="draftTrackStatus">审批和执行仍需本人在终端完成。</p>
    </div>`;
    $("#modalFoot").innerHTML = `<button type="button" class="btn" data-act="close-modal">关闭</button>
      <button type="button" class="btn btn-primary" id="draftTrack">跟踪此任务</button>`;
    const track = $("#draftTrack");
    const status = $("#draftTrackStatus");
    track.addEventListener("click", async () => {
      if (track.disabled) return;
      track.disabled = true;
      status.textContent = "正在核对任务登记状态…";
      try {
        const query = new URLSearchParams({source, task_id: tid});
        const doc = await api.getJSON("/api/taskcenter/task?" + query);
        if (!track.isConnected || !$("#modal").open) return;
        if (doc.source?.id !== source || doc.task?.task_id !== tid || !doc.ledger?.state || doc.ledger.state !== doc.task.state) {
          status.textContent = "暂时无法确认登记状态，请核对终端输出后重试。";
          return;
        }
        const target = new URLSearchParams({source, task: source + "::" + tid});
        window.location.assign("/task_center.html?" + target);
      } catch (err) {
        status.textContent = "未能读取任务，请确认登记成功后重试。" + (err.code || "");
      } finally {
        track.disabled = false;
      }
    });
    await load(false);
  } catch (err) {
    if (box.isConnected) box.innerHTML = `<div class="dangerbox">${esc(err.code || "WRITE_FAILED")} · ${esc(err.message)}</div>`;
  } finally {
    if (box.isConnected) setModalBusy(box, false);
  }
}

function probeModal() {
  openModal("客户端只读探测（计划）", `<div class="row wrap" style="margin-bottom:12px">${truthBadge("unconfigured", "未执行真实探测")}</div>
    <div class="kv">
      <span class="k">范围</span><span class="v">安装路径、版本、认证快照；不发起模型请求</span>
      <span class="k">网络</span><span class="v">无；不回传凭据</span>
      <span class="k">结果</span><span class="v">WorkBuddy 未登录、Codex 预算 0——仍为不可用</span>
      <span class="k">原因</span><span class="v">真实探测需要 L01 端点与用户允许；页面不偷偷执行</span>
    </div>
    <div class="code mt-s">${esc("agenthub-admin.cmd probe-clients --read-only")}</div>`,
    `<button class="btn" data-act="close-modal">关闭</button><button class="btn" data-copy="${esc(encodeURIComponent("agenthub-admin.cmd probe-clients --read-only"))}">${icon("i-copy")}复制探测命令</button>`);
}

function openSecondary() {
  const q = new URLSearchParams({ view: "home", pane: "secondary", project: currentProject(), source: state.source });
  const win = window.open(`${location.pathname}?${q.toString()}`, "agenthub-secondary", "width=520,height=900,menubar=no,toolbar=no");
  if (!win) toast("浏览器拦截了副屏窗口，请允许弹窗", "err");
}

function clientModal(id) {
  const c = ((state.model.ai || {}).clients || []).find((x) => x.id === id);
  if (!c) return;
  const models = (c.models || []).map((m) => `<div class="list-item"><span class="mono small">${esc(m.id)}</span><div class="li-main"><div class="li-sub">${esc(m.label || "")}</div></div>${m.allowed ? chip("allowed", "mint") : chip("denied", "red")}</div>`).join("") || `<div class="muted small">没有模型目录</div>`;
  openModal(`${c.name} · 客户端详情`, `<div class="row wrap" style="margin-bottom:12px">${st(c.connection, CLIENT_LABEL[c.connection] || c.connection)}${truthBadge((c.verification || {}).truth, (c.verification || {}).label)}${c.selectable ? chip("可选", "mint") : chip("不可选", "red")}</div>
    <div class="kv">
      <span class="k">状态原因</span><span class="v">${esc(c.state_reason)}</span>
      <span class="k">认证</span><span class="v">${esc((c.auth || {}).label)} · ${esc((c.auth || {}).evidence || "")}</span>
      <span class="k">计费</span><span class="v">${esc((c.billing || {}).source)} · ${esc((c.billing || {}).price)}</span>
      <span class="k">额度</span><span class="v">${esc(num((c.quota || {}).execute_limit))} · spent ${esc(num((c.quota || {}).spent))} · reserved ${esc(num((c.quota || {}).reserved))}</span>
      <span class="k">在线验证</span><span class="v">${c.online_verified ? "本次已验证" : "未在线验证"}</span>
      <span class="k">阻塞原因</span><span class="v">${esc(c.block_reason || "无")}</span>
    </div>
    <div class="eyebrow mt">模型</div><div class="list">${models}</div>
    <div class="notice mt-s">“已登录”不等于“在线可用”。本弹窗不发起请求，也不读取凭据。</div>`,
    `<button class="btn" data-act="close-modal">关闭</button><button class="btn" data-copy="${esc(encodeURIComponent(JSON.stringify({ id: c.id, verification: c.verification, quota: c.quota, block_reason: c.block_reason }, null, 2)))}">${icon("i-copy")}复制状态</button>`);
}

const CLIENT_LABEL = { connected: "客户端在位", connected_unverified: "在位·未复验", blocked: "已阻塞", unavailable: "不可用" };

function batchModal(id) {
  const b = ((state.model.tasks || {}).batches || []).find((x) => x.batch_id === id);
  if (!b) return;
  openModal(`批次 ${id}`, `<div class="kv">
      <span class="k">策略</span><span class="v">${esc(b.strategy)}</span>
      <span class="k">创建</span><span class="v">${esc(fmtTime(b.created_at))}</span>
      <span class="k">状态</span><span class="v">${st(b.state)}</span>
    </div>
    <div class="eyebrow mt">任务</div>
    <div class="list">${(b.tasks || []).map((id) => `<div class="list-item"><span class="mono tiny">${esc(id)}</span></div>`).join("")}</div>
    <div class="notice mt-s">批次登记不等于批准执行；需本机 task-approve 后才会派发。</div>`,
    `<button class="btn" data-act="close-modal">关闭</button><button class="btn" data-copy="${esc(encodeURIComponent(`${b.batch_id}\n${(b.tasks || []).join("\n")}`))}">${icon("i-copy")}复制批次</button>`);
}

function draftModalView(id) {
  const d = ((state.model.tasks || {}).drafts || []).find((x) => x.task_id === id);
  if (!d) return;
  openModal(`草稿 ${id}`, `<div class="row wrap" style="margin-bottom:10px">${st(d.state)}${truthBadge(d.truth, "")}${chip(d.template, "grey")}</div>
    <div class="kv"><span class="k">目标</span><span class="v">${esc(d.goal)}</span>
    <span class="k">工程</span><span class="v">${esc(projectName(d.project_id))}</span>
    <span class="k">模式</span><span class="v">${esc(d.mode)} · ${esc(d.priority)}</span>
    <span class="k">更新</span><span class="v">${esc(fmtTime(d.updated_at))}</span>
    <span class="k">内容 SHA</span><span class="v mono">${esc(d.content_sha256 || "未写入")}</span></div>
    ${d.last_error ? `<div class="warnbox mt-s">${esc(d.last_error)}</div>` : ""}
    <div class="code mt-s">${esc(`agenthub-admin.cmd task-scan --inbox inbox/drafts\nagenthub-admin.cmd task-approve ${d.task_id}`)}</div>
    <div class="notice mt-s">网页只能查看和复制；批准必须本机 owner 执行。</div>`,
    `<button class="btn" data-act="close-modal">关闭</button><button class="btn" data-copy="${esc(encodeURIComponent(`agenthub-admin.cmd task-approve ${d.task_id}`))}">${icon("i-copy")}复制审批命令</button>`);
}

function artifactModal(project, path) {
  const a = ((state.model.tasks || {}).artifacts || []).find((x) => x.project === project && x.path === path);
  if (!a) return;
  openModal(`产物 · ${path}`, `<div class="row wrap" style="margin-bottom:10px">${a.missing ? truthBadge("failed", "缺失") : a.verified ? truthBadge("live", " SHA 已校验") : truthBadge("unknown", "未校验")}</div>
    <div class="kv"><span class="k">工程</span><span class="v">${esc(projectName(project))}</span>
    <span class="k">步骤</span><span class="v mono">${esc(a.step_id)}</span>
    <span class="k">大小</span><span class="v">${esc(a.bytes == null ? "未知" : a.bytes + " B")}</span>
    <span class="k">SHA-256</span><span class="v mono tiny">${esc(a.sha256 || "—")}</span></div>
    ${a.missing ? `<div class="dangerbox mt-s">文件不存在，不能预览。不会用空文件补位。</div>` : `<pre class="code mt-s">${esc(`# 预览请求（真实模式）\nGET /api/l05/artifact?project=${project}&path=${path}`)}</pre>`}
    <div class="notice mt-s">预览只允许项目内相对路径；页面不读取项目外文件。</div>`,
    `<button class="btn" data-act="close-modal">关闭</button>${a.missing ? "" : `<button class="btn" data-copy="${esc(encodeURIComponent(`GET /api/l05/artifact?project=${project}&path=${path}`))}">${icon("i-copy")}复制预览请求</button>`}`);
}

function showTaskDrawer(project, step) {
  openDrawer(`任务 ${step}`, `${projectName(project)} · ${project}`, taskDrawerHtml(project, step));
}

/* ---------------- bind ---------------- */
function bind() {
  $("#nav").addEventListener("click", (e) => {
    const b = e.target.closest(".nav-item");
    if (!b) return;
    // AE03：带 href 的条目是外挂页面（手工协作台），交给浏览器导航，
    // 不走视图切换，否则会把 state.view 设成 undefined 让主区变空。
    if (b.getAttribute("href") && !b.dataset.view) return;
    state.sub = "";
    setView(b.dataset.view);
    closeRail();
  });

  $("#btnMenu").addEventListener("click", () => {
    const rail = $("#rail");
    const open = rail.classList.toggle("open");
    $("#railScrim").hidden = !open;
    $("#btnMenu").setAttribute("aria-expanded", String(open));
  });
  $("#railScrim").addEventListener("click", closeRail);

  $("#projectSelect").addEventListener("change", async (e) => {
    state.project = e.target.value;
    localStorage.setItem("agenthub.v040.project", state.project);
    syncUrl();
    await load();
  });

  $("#btnRefresh").addEventListener("click", () => load(true));
  $("#btnTheme").addEventListener("click", () => {
    const actual = document.documentElement.dataset.theme;
    setTheme(actual === "dark" ? "light" : "dark");
  });
  $("#btnSecondary").addEventListener("click", openSecondary);
  $("#btnSecondaryRail").addEventListener("click", openSecondary);

  $("#view").addEventListener("click", async (e) => {
    const copy = e.target.closest("[data-copy]");
    if (copy) { await copyText(decodeURIComponent(copy.dataset.copy), "已复制"); return; }
    const go = e.target.closest("[data-go]");
    if (go) { setView(go.dataset.go, go.dataset.goSub || ""); return; }
    const sub = e.target.closest("[data-subnav]");
    if (sub) { state.sub = sub.dataset.subnav; syncUrl(); applyActiveNav(); render(); $("#main").scrollTo?.({ top: 0 }); return; }
    const proj = e.target.closest("[data-project-pick]");
    if (proj) {
      state.project = proj.dataset.projectPick;
      localStorage.setItem("agenthub.v040.project", state.project);
      $("#projectSelect").value = state.project;
      syncUrl(); await load(); return;
    }
    const tf = e.target.closest("[data-tfilter]");
    if (tf) { state.filter = tf.dataset.tfilter; window.__AH_FILTER__ = state.filter; syncUrl(); render(); return; }
    const task = e.target.closest("[data-task]");
    if (task) {
      const [p, s] = task.dataset.task.split("|");
      showTaskDrawer(p, s); return;
    }
    const client = e.target.closest("[data-client]");
    if (client) { clientModal(client.dataset.client); return; }
    const draft = e.target.closest("[data-draft]");
    if (draft) { draftModalView(draft.dataset.draft); return; }
    const batch = e.target.closest("[data-batch]");
    if (batch) { batchModal(batch.dataset.batch); return; }
    const art = e.target.closest("[data-artifact]");
    if (art) { const [p, path] = art.dataset.artifact.split("|"); artifactModal(p, path); return; }
    const theme = e.target.closest("[data-theme-set]");
    if (theme) { setTheme(theme.dataset.themeSet); return; }
    const dens = e.target.closest("[data-density-set]");
    if (dens) { setDensity(dens.dataset.densitySet); return; }
    const source = e.target.closest("[data-source-set]");
    if (source) { setSource(source.dataset.sourceSet); return; }
    const act = e.target.closest("[data-act]");
    if (act) { await handleAct(act.dataset.act, act); return; }
  });

  $("#modal").addEventListener("click", async (e) => {
    const copy = e.target.closest("[data-copy]");
    if (copy) { await copyText(decodeURIComponent(copy.dataset.copy), "已复制"); return; }
    const act = e.target.closest("[data-act]");
    if (!act) return;
    if (act.dataset.act === "close-modal") { closeModal(); return; }
    if (act.dataset.act === "import-run") { await showScanResult(); return; }
    if (act.dataset.act === "import-apply") { await applyImportPlan(); return; }
    if (act.dataset.act === "draft-preview") { await showDraftPreview(); return; }
    if (act.dataset.act === "draft-write") { await writeDraftToInbox(); return; }
  });
  $("#modal").addEventListener("submit", (event) => {
    if (event.submitter?.getAttribute("value") !== "close") event.preventDefault();
  });
  $("#modal").addEventListener("input", () => {
    const importResult = $("#importResultBox");
    if (_pendingImportPlan && importResult) {
      _pendingImportPlan = null;
      importResult.textContent = "表单已修改，请重新扫描。";
      $("#modalFoot").innerHTML = importFooter("重新扫描");
    }
    const draftResult = $("#draftResultBox");
    if (_pendingDraft && draftResult) {
      _pendingDraft = null;
      draftResult.textContent = "表单已修改，请重新校验。";
      $("#modalFoot").innerHTML = importFooter("重新校验", "draft-preview");
    }
  });
  $("#modal").addEventListener("close", () => { $("#modalBody").innerHTML = ""; $("#modalFoot").innerHTML = ""; });

  $("#drawer").addEventListener("click", async (e) => {
    const copy = e.target.closest("[data-copy]");
    if (copy) { await copyText(decodeURIComponent(copy.dataset.copy), "已复制"); return; }
    if (e.target.closest('[data-act="close-drawer"]')) closeDrawer();
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { closeModal(); closeDrawer(); closeRail(); return; }
    if (e.altKey && /^[1-8]$/.test(e.key)) { e.preventDefault(); setView(NAV[Number(e.key) - 1]); return; }
    const tag = (e.target && e.target.tagName) || "";
    if (e.key.toLowerCase() === "r" && !["INPUT", "TEXTAREA", "SELECT"].includes(tag)) { e.preventDefault(); load(true); }
  });

  matchMedia("(prefers-color-scheme: light)").addEventListener("change", () => {
    if (state.theme === "system") applyTheme();
  });

  channel?.addEventListener("message", (ev) => {
    if (ev.data && ev.data.type === "model" && state.pane === "secondary") load();
  });
}

function closeRail() {
  $("#rail").classList.remove("open");
  $("#railScrim").hidden = true;
  $("#btnMenu").setAttribute("aria-expanded", "false");
}

async function setSource(source) {
  state.source = source;
  syncUrl();
  await load(true);
}

async function boot() {
  state.sub = readSub(state.view);
  applyTheme();
  applyDensity();
  bind();
  const tickClock = () => {
    const d = new Date();
    const el = $("#clock");
    if (el) el.textContent = d.toTimeString().slice(0, 5);
  };
  tickClock();
  setInterval(tickClock, 1000);
  if (state.pane === "secondary") {
    await load();
    renderSecondary();
    return;
  }
  await load();
  if (state.view === "home" && state.model && state.model.home) {
    // no-op: home renders actionable queue first
  }
}

boot();

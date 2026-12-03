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
  $("#railVersion").textContent = `v${m.version || "?"} · ${m.source === "synthetic" ? "未接入 T01" : m.source === "legacy" ? "L05 兼容回退" : "接口已接入"}`;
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
}

function renderError(err) {
  $("#sourceChip").className = "source-chip unconfigured";
  $("#sourceChipText").textContent = "未接入";
  $("#railSource").textContent = "未接入";
  $("#railSource").className = "rail-mode unconfigured";
  $("#banner").hidden = true;
  $("#view").innerHTML = `<div class="page-head"><div><h1>无法读取界面数据</h1>
    <p class="lede">没有静默切换到合成数据。请修复接口或显式使用 <span class="mono">?source=synthetic</span>。</p></div></div>
    <div class="panel"><div class="dangerbox"><b>${esc(err.code || "READ_FAILED")}</b> · ${esc(err.message)}</div>
      <div class="row mt wrap">
        <button class="btn btn-sm" data-act="refresh">重试</button>
        <button class="btn btn-sm" data-source-set="synthetic">显式加载合成样本</button>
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
      ${approvals.map((a) => `<div class="approval-card mt-s"><div class="spread"><span class="ac-id">${esc(a.id)}</span>${st("PENDING")}</div>
        <div class="ac-title">${esc(a.client ? `预算 · ${a.client} ${a.amount} 次` : a.task_id || "")}</div>
        <div class="ac-meta">${esc(projectName(a.project))} · 到期 ${esc(fmtTime(a.expires_at))}</div>
        <div class="ac-cmd">${esc(a.command || "")}\n确认短语：${esc(a.confirm_phrase || "")}</div>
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
  const body = `<div class="notice">只读扫描：不执行目标自带代码或脚本，不写入目标目录。</div>
    <label class="field mt-s"><span>工程目录</span><input id="importPath" value="D:\\AgentHub\\lab\\demo\\new_project" autocomplete="off"></label>
    <label class="field"><span>导入方式</span><select id="importMode"><option value="attach">attach（原地接入）</option><option value="copy">copy（复制到数据区）</option></select></label>
    <label class="field"><span>显示名称（可选）</span><input id="importName" placeholder="默认取目录名"></label>
    <div class="tiny faint">扫描结果只作建议；构建/测试命令不会被执行。</div>`;
  openModal(mode === "scan" ? "只读扫描" : "导入工程", body,
    `<button class="btn" data-act="close-modal">取消</button><button class="btn btn-primary" data-act="import-run">开始只读扫描</button>`);
}

function showScanResult() {
  const path = $("#importPath")?.value || "";
  const mode = $("#importMode")?.value || "attach";
  const name = $("#importName")?.value || path.split("\\").pop() || "未命名工程";
  openModal("扫描结果（合成预览）", `<div class="row wrap" style="margin-bottom:12px">${truthBadge("synthetic", "合成扫描结果")}${chip("未执行代码", "mint")}${chip("只读", "grey")}</div>
    <div class="kv">
      <span class="k">目录</span><span class="v mono">${esc(path)}</span>
      <span class="k">名称</span><span class="v">${esc(name)}</span>
      <span class="k">类型</span><span class="v">python · 检测到 pyproject.toml / pytest.ini</span>
      <span class="k">Git</span><span class="v">main · dirty=false · remote 未读取</span>
      <span class="k">测试入口</span><span class="v mono">python -m pytest -q（建议，不执行）</span>
      <span class="k">导入计划</span><span class="v">${esc(mode)} · 工程 ID 由路径 + 清单 SHA 派生</span>
    </div>
    <div class="code mt-s">${esc(`agenthub-projects import --path "${path}" --mode ${mode} --name "${name}"\n# 生成计划后需本机 approve 票据，网页不授予权限`)}</div>
    <div class="notice mt-s">真实导入需要 S03 端点；当前为合成预览，复制命令不代表已执行。</div>`,
    `<button class="btn" data-act="close-modal">关闭</button><button class="btn" data-copy="${esc(encodeURIComponent(`agenthub-projects import --path "${path}" --mode ${mode} --name "${name}"`))}">${icon("i-copy")}复制导入命令</button>`);
}

function draftModal() {
  const body = `<div class="grid grid-2">
    <label class="field"><span>模板</span><select id="draftTemplate"><option value="A_quick_fix">A · 快速修复</option><option value="B_parallel_dev">B · 并行开发</option><option value="C_software_testing">C · 软件测试</option><option value="D_release">D · 版本发行</option></select></label>
    <label class="field"><span>优先级</span><select id="draftPriority"><option>P1</option><option>P2</option><option>P3</option></select></label>
  </div>
  <label class="field"><span>目标（一句话）</span><textarea id="draftGoal" placeholder="例如：修复登录页在窄屏下的溢出，并补一条回归用例"></textarea></label>
  <label class="field"><span>工程</span><select id="draftProject">${(state.model.projects || []).map((p) => `<option value="${esc(p.id)}" ${p.id === currentProject() ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>
  <div class="warnbox">草稿只写 inbox；不会复用旧审批，也不会带旧 content_sha256。批准与执行在本机控制台。</div>`;
  openModal("新建任务草稿", body,
    `<button class="btn" data-act="close-modal">取消</button><button class="btn btn-primary" data-act="draft-preview">生成草稿预览</button>`);
}

function showDraftPreview() {
  const goal = ($("#draftGoal")?.value || "").trim();
  if (!goal) { toast("请先填写目标", "err"); return; }
  const template = $("#draftTemplate")?.value || "A_quick_fix";
  const priority = $("#draftPriority")?.value || "P1";
  const project = $("#draftProject")?.value || currentProject();
  const draft = {
    schema: "agenthub.taskcenter.draft/1",
    project_id: project, template, priority, goal,
    mode: "balanced", steps: template.startsWith("A") ? ["L04-W1", "L04-CHK"] : template.startsWith("C") ? ["C-REQ", "C-CASE", "C-RUN"] : ["L04-LEAD", "L04-T1", "L04-VERIFY"],
    approval: "required_local", content_sha256: "computed-at-write",
  };
  openModal("草稿预览（未写入）", `<div class="row wrap" style="margin-bottom:10px">${truthBadge("synthetic", "合成草稿")}${chip("inbox 未写入", "amber")}</div>
    <pre class="code">${esc(JSON.stringify(draft, null, 2))}</pre>
    <div class="notice mt-s">T01 接入后，此按钮调用 /api/v040/action draft-write；当前只生成预览与命令。</div>`,
    `<button class="btn" data-act="close-modal">关闭</button><button class="btn" data-copy="${esc(encodeURIComponent(JSON.stringify(draft, null, 2)))}">${icon("i-copy")}复制草稿 JSON</button>`);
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
    if (tf) { state.filter = tf.dataset.tfilter; window.__AH_FILTER__ = state.filter; render(); return; }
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
    if (act.dataset.act === "import-run") { showScanResult(); return; }
    if (act.dataset.act === "draft-preview") { showDraftPreview(); return; }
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

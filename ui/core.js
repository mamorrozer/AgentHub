/* AgentHub v0.4.0 — core utilities, status vocabulary, state store. */

export const VIEWS = {
  home: { label: "首页", icon: "i-home", purpose: "今天需要你处理什么" },
  projects: { label: "项目", icon: "i-folder", purpose: "工程、权限、记忆与产物" },
  tasks: { label: "任务", icon: "i-tasks", purpose: "草稿、批次、DAG、结果与审批" },
  ai: { label: "AI", icon: "i-ai", purpose: "客户端、模型、额度、路由与成本" },
  workspace: { label: "工作空间", icon: "i-space", purpose: "独立浏览器与独立桌面" },
  testing: { label: "软件测试", icon: "i-test", purpose: "需求、用例、缺陷与证据" },
  dev: { label: "开发协作", icon: "i-dev", purpose: "任务拆分、补丁、合并与发行" },
  settings: { label: "设置", icon: "i-settings", purpose: "版本、数据根、启动器与诊断" },
};

export const SUBVIEWS = {
  projects: [["overview", "概览"], ["files", "文件权限"], ["memory", "项目记忆"], ["artifacts", "产物与报告"], ["timeline", "时间线"]],
  tasks: [["overview", "概览"], ["drafts", "草稿"], ["batches", "批次"], ["dag", "DAG"], ["results", "结果"], ["approvals", "审批"]],
  ai: [["clients", "客户端"], ["models", "模型与额度"], ["routing", "路由决策"], ["cost", "成本"]],
  workspace: [["browser", "独立浏览器"], ["desktop", "独立桌面"], ["sessions", "会话与证据"]],
  testing: [["overview", "总览"], ["requirements", "需求"], ["cases", "用例"], ["matrix", "靶标矩阵"], ["defects", "缺陷"], ["evidence", "证据与报告"]],
  dev: [["overview", "总览"], ["tasks", "任务拆分"], ["patches", "补丁"], ["conflicts", "冲突"], ["merge", "合并与发行"]],
  settings: [["general", "版本与数据根"], ["diagnostics", "诊断与服务"], ["interface", "界面与副屏"], ["security", "安全边界"], ["legend", "状态定义"]],
};

/* Five truth levels are the backbone of this UI. Colour never carries meaning alone. */
export const TRUTH = {
  live: { label: "真实验证", tone: "live", desc: "有真实执行证据：真实进程、真实请求或真实设备结果。" },
  offline: { label: "离线验证", tone: "offline", desc: "本地确定性测试或静态检查通过，没有真实在线调用。" },
  synthetic: { label: "模拟", tone: "synthetic", desc: "合成数据或模拟访客，只用于界面与流程验证。" },
  unconfigured: { label: "未配置", tone: "unconfigured", desc: "没有接入配置或端点，功能不可用。" },
  unavailable: { label: "不可用", tone: "unavailable", desc: "已配置但当前关闭、阻塞或没有会话。" },
  failed: { label: "失败", tone: "failed", desc: "执行失败或证据缺失，需要修复后重跑。" },
  pending: { label: "待处理", tone: "pending", desc: "等待人工操作或在队列中。" },
  running: { label: "运行中", tone: "running", desc: "进程或会话正在执行。" },
  completed: { label: "已完成", tone: "live", desc: "步骤完成并留有产物。" },
  unknown: { label: "未知", tone: "unknown", desc: "没有足够信息，不能当作 0 或正常。" },
  stale: { label: "已过期", tone: "stale", desc: "证据超过有效期，需要重新验证。" },
};

export const TASK_STATUS = {
  COMPLETED: ["完成", "completed"], RUNNING: ["运行中", "running"], PENDING: ["待执行", "pending"],
  READY: ["可执行", "pending"], FAILED: ["失败", "failed"], UNCERTAIN: ["待核对", "pending"],
  BLOCKED_BY_DEP: ["被阻塞", "unavailable"], CANCELLED: ["已取消", "unknown"],
  SUCCEEDED: ["成功", "completed"], RECEIVED: ["已接收", "pending"], REJECTED: ["已拒绝", "failed"],
  DRAFT: ["草稿", "unconfigured"], VALIDATED: ["已校验", "offline"], STAGED: ["已暂存", "pending"],
  APPROVED: ["已批准", "pending"], EXECUTING: ["执行中", "running"], ERROR: ["错误", "failed"],
  TIMEOUT: ["超时", "failed"], COMPLETED_REVIEW_REQUIRED: ["完成·待复核", "pending"],
  ACCEPTED: ["已验收", "completed"], OPEN: ["开放", "running"], CLOSED: ["已关闭", "unknown"],
  OFFLINE_VERIFIED: ["离线验收", "offline"],
};

export const CLIENT_STATE = {
  connected: ["客户端在位", "offline"], connected_unverified: ["在位·未复验", "offline"],
  installed_only: ["仅安装", "unconfigured"], unavailable: ["不可用", "unavailable"],
  blocked: ["已阻塞", "failed"], experimental: ["实验性", "synthetic"],
  paused: ["已暂停", "pending"], stopped: ["已停止", "unavailable"],
  ready_manual: ["待手动", "pending"], ready_mcp: ["MCP·实验性", "synthetic"],
};

export const STATUS_ALIASES = {
  live: ["live", "ok", "connected", "verified"], offline: ["offline", "offline_verified", "verified_offline", "read_only"],
  synthetic: ["synthetic", "fixture", "simulated", "experimental", "simulated_guest"],
  unconfigured: ["unconfigured", "not_configured", "unavailable_config", "installed_only", "disabled"],
  unavailable: ["unavailable", "closed", "stopped", "blocked_by_dep", "offline_worker"],
  failed: ["failed", "error", "rejected", "missing", "timeout"],
  running: ["running", "executing", "open", "active"],
  pending: ["pending", "ready", "queued", "uncertain", "stale_pending"],
  completed: ["completed", "completed_review_required", "accepted", "succeeded", "done", "pass"],
  unknown: ["unknown", "unverified", "no_ledger", "cancelled"],
};

export function statusKey(value) {
  const v = String(value == null ? "unknown" : value).toLowerCase();
  for (const [key, list] of Object.entries(STATUS_ALIASES)) {
    if (list.includes(v)) return key;
  }
  return v;
}

export function statusMeta(value, overrideLabel) {
  const raw = String(value == null ? "UNKNOWN" : value);
  if (TASK_STATUS[raw]) {
    const [label, key] = TASK_STATUS[raw];
    return { key, label: overrideLabel || label, meta: TRUTH[key] || TRUTH.unknown };
  }
  if (CLIENT_STATE[raw]) {
    const [label, key] = CLIENT_STATE[raw];
    return { key, label: overrideLabel || label, meta: TRUTH[key] || TRUTH.unknown };
  }
  const key = statusKey(raw);
  const meta = TRUTH[key] || TRUTH.unknown;
  return { key, label: overrideLabel || raw.toUpperCase(), meta };
}

export function st(value, overrideLabel) {
  const m = statusMeta(value, overrideLabel);
  return `<span class="state ${m.meta.tone}" title="${esc(m.meta.desc)}"><i class="dot"></i>${esc(m.label)}</span>`;
}

export function truthBadge(truth, label) {
  const key = truthKey(truth);
  const meta = TRUTH[key] || TRUTH.unknown;
  return `<span class="state ${meta.tone}" title="${esc(meta.desc)}"><i class="dot"></i>${esc(label || meta.label)}</span>`;
}

export function truthKey(value) {
  const v = String(value || "").toLowerCase();
  if (["live", "real", "verified_live", "real_verified"].includes(v)) return "live";
  if (["offline", "offline_verified", "verified_offline", "static"].includes(v)) return "offline";
  if (["synthetic", "fixture", "simulated", "simulated_guest", "demo"].includes(v)) return "synthetic";
  if (["unconfigured", "not_configured", "missing"].includes(v)) return "unconfigured";
  if (["unavailable", "closed", "blocked", "offline_worker"].includes(v)) return "unavailable";
  if (["failed", "error"].includes(v)) return "failed";
  if (["pending", "queued"].includes(v)) return "pending";
  if (["running"].includes(v)) return "running";
  if (["completed", "accepted", "done", "succeeded"].includes(v)) return "completed";
  if (["stale", "expired"].includes(v)) return "stale";
  if (["unknown", "unverified"].includes(v)) return "unknown";
  return "unknown";
}

export function chip(text, tone = "", title = "") {
  return `<span class="chip ${tone}"${title ? ` title="${esc(title)}"` : ""}>${esc(text)}</span>`;
}

export function toneForTruth(truth) {
  return (TRUTH[truthKey(truth)] || TRUTH.unknown).tone;
}

/* ------------------------- formatting ------------------------- */
export const esc = (v) => String(v == null ? "" : v)
  .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
  .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
export const isNum = (v) => typeof v === "number" && Number.isFinite(v);
export const num = (v) => isNum(v) ? v.toLocaleString("zh-CN") : (v == null || v === "" ? "未知" : esc(v));
export const pct = (v) => isNum(v) ? `${v}%` : "未知";
export const bytes = (v) => {
  if (!isNum(v)) return "未知";
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / 1048576).toFixed(1)} MB`;
};
export const fmtTime = (iso) => {
  if (!iso) return "—";
  const text = String(iso);
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(text)) {
    const date = new Date(text);
    if (Number.isNaN(date.getTime())) return text;
    const pad = (value) => String(value).padStart(2, "0");
    return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }
  return text;
};
export const fmtDate = (iso) => String(iso || "").slice(0, 10);
export const shortSha = (sha) => (sha ? String(sha).slice(0, 12) : "未知");

/* ------------------------- state ------------------------- */
function readParams() {
  return new URLSearchParams(location.search);
}

export const state = {
  params: readParams(),
  view: (() => {
    const v = readParams().get("view");
    return v && VIEWS[v] ? v : "home";
  })(),
  sub: readParams().get("sub") || "",
  project: readParams().get("project") || localStorage.getItem("agenthub.v040.project") || "",
  source: readParams().get("source") || "auto",
  pane: readParams().get("pane") === "secondary" ? "secondary" : "main",
  model: null,
  loading: false,
  error: null,
  theme: localStorage.getItem("agenthub.v040.theme") || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"),
  density: localStorage.getItem("agenthub.v040.density") || "comfortable",
  filter: (() => {
    const filter = readParams().get("task_status");
    return ["running", "failed", "queued", "done"].includes(filter) ? filter : "all";
  })(),
  drawer: null,
  busy: false,
  channel: null,
};

export function currentProject() {
  const m = state.model;
  if (!m) return state.project || "";
  const all = m.projects || [];
  if (state.project && all.some((p) => p.id === state.project)) return state.project;
  return m.current_project || (all[0] && all[0].id) || "";
}

export function projectRow(id) {
  const m = state.model;
  return ((m && m.projects) || []).find((p) => p.id === id) || null;
}

export function projectName(id) {
  const p = projectRow(id);
  return p ? p.name : (id || "未选择工程");
}

/* ------------------------- DOM helpers ------------------------- */
export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

export function icon(name, cls = "") {
  return `<svg${cls ? ` class="${cls}"` : ""} aria-hidden="true"><use href="#${name}"/></svg>`;
}

export function toast(message, kind = "ok") {
  const el = $("#toast");
  if (!el) return;
  el.textContent = message;
  el.className = `toast ${kind}`;
  el.hidden = false;
  requestAnimationFrame(() => el.classList.add("show"));
  clearTimeout(el._t);
  el._t = setTimeout(() => {
    el.classList.remove("show");
    setTimeout(() => { el.hidden = true; }, 220);
  }, 3200);
}

export function announce(message) {
  const el = $("#sr");
  if (el) el.textContent = message;
}

export function openModal(title, body, foot = "") {
  $("#modalTitle").textContent = title;
  $("#modalBody").innerHTML = body;
  $("#modalFoot").innerHTML = foot;
  const dlg = $("#modal");
  if (!dlg.open) dlg.showModal();
}

export function closeModal() {
  const dlg = $("#modal");
  if (dlg && dlg.open) dlg.close();
}

export function openDrawer(title, sub, body) {
  const d = $("#drawer");
  if (!d) return;
  d.innerHTML = `
    <div class="drawer-head">
      <div><h3>${esc(title)}</h3><div class="dh-sub">${esc(sub || "")}</div></div>
      <button class="icon-btn" type="button" data-act="close-drawer" aria-label="关闭">${icon("i-x")}</button>
    </div>
    <div class="drawer-body">${body}</div>`;
  d.hidden = false;
  state.drawer = title;
  d.querySelector(".drawer-body").focus?.();
}

export function closeDrawer() {
  const d = $("#drawer");
  if (d) { d.hidden = true; d.innerHTML = ""; }
  state.drawer = null;
}

/* ------------------------- clipboard ------------------------- */
export function copyMark() {
  if (!state.model) return "";
  if (state.model.source === "synthetic") return "[SIMULATED — v0.4.0 合成数据，请勿当作真实审批依据]\n";
  if (state.model.source === "legacy") return "[FIXTURE — L05 兼容接口合成契约，请勿当作真实审批依据]\n";
  return "";
}

export async function copyText(text, label = "已复制") {
  const payload = copyMark() + String(text || "");
  try {
    await navigator.clipboard.writeText(payload);
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = payload;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (err) { toast("复制失败：" + err.message, "err"); ta.remove(); return; }
    ta.remove();
  }
  toast(/^\[(SIMULATED|FIXTURE)/.test(payload) ? `${label}（含来源标记）` : label);
  announce(label);
}

/* ------------------------- data client ------------------------- */
async function getJSON(path, options = {}, resultStatuses = []) {
  const res = await fetch(path, { credentials: "same-origin", headers: { Accept: "application/json" }, cache: "no-store", ...options });
  let doc;
  try { doc = await res.json(); } catch (e) { throw new Error(`响应不是 JSON（HTTP ${res.status}）`); }
  if (!res.ok || (doc.ok === false && !resultStatuses.includes(doc.status))) {
    const err = new Error(doc.error || doc.message || `HTTP ${res.status}`);
    err.code = doc.code || `HTTP_${res.status}`;
    throw err;
  }
  return doc.data !== undefined ? doc.data : doc;
}

export function stateToken() {
  const meta = document.querySelector('meta[name="l05-state-token"]');
  const val = meta ? (meta.content || "").trim() : "";
  if (val && val !== "__L05_STATE_TOKEN__") return val;
  return (state.model && state.model.security_token) || "";
}

export const api = {
  async getJSON(path) {
    return getJSON(path);
  },
  async postJSON(path, payload = {}, resultStatuses = []) {
    return getJSON(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-L05-Token": stateToken() },
      body: JSON.stringify(payload || {}),
    }, resultStatuses);
  },
  async model(source = state.source) {
    if (source === "legacy") return legacyModel();
    if (source === "synthetic") {
      // F-03：正式包不发行合成样本（ui/data/synthetic-model.json），demo 端点也默认
      // 禁用（V040_DEMO_DISABLED）。这里不再做 404 级联，直接给出明确错误，
      // 避免"两个地址都 404"这种无法诊断的失败。
      throw new Error("合成样本不随正式包发行（V040_DEMO_DISABLED）；请使用 auto 或 L05 兼容路径。");
    }
    // auto: unified first, legacy fallback. Synthetic data is only used when the
    // endpoint itself declares source=synthetic; never silently substituted.
    try {
      const project = currentProject();
      const suffix = project ? `?project=${encodeURIComponent(project)}` : "";
      const doc = await getJSON(`/api/v040/model${suffix}`);
      if (doc && doc.schema) return normalizeModel(doc);
      throw new Error("统一接口返回结构不正确");
    } catch (first) {
      try {
        const legacy = await legacyModel();
        legacy.fallback_reason = first.message;
        return legacy;
      } catch (second) {
        throw new Error(`统一接口不可用（${first.message}）；L05 兼容接口也不可用（${second.message}）`);
      }
    }
  },
  async action(name, payload = {}) {
    return legacyAction(name, payload);
  },
};

export function normalizeModel(doc) {
  const model = { ...doc };
  model.projects = model.projects || [];
  model.source = model.source || "unknown";
  model.generated_at = model.generated_at || new Date().toISOString();
  model.limitations = model.limitations || [];
  model.views = model.views || {};
  model.sections = model.sections || {};
  return model;
}

/* Legacy L05 → unified model. This is the adapter T01 can replace with one
   /api/v040/model endpoint; until then the UI can render the existing contract. */
async function legacyModel() {
  const boot = await getJSON("/api/l05/bootstrap");
  const project = state.project || boot.current || "";
  const names = ["home", "ai", "tasks", "workspace", "cost", "files", "history", "settings"];
  const views = {};
  await Promise.all(names.map(async (n) => {
    try { views[n] = await getJSON(`/api/l05/${n}${project ? `?project=${encodeURIComponent(project)}` : ""}`); }
    catch (e) { views[n] = null; }
  }));
  return normalizeModel(fromLegacy(boot, views, project));
}

function fromLegacy(boot, v, project) {
  const home = v.home || {};
  const hb = home.blocks || {};
  const hs = home.summary || {};
  const files = (v.files || {}).blocks || {};
  const history = (v.history || {}).blocks || {};
  const tasks = v.tasks || {};
  const tb = tasks.blocks || {};
  const ts = tasks.summary || {};
  const ai = v.ai || {};
  const ab = ai.blocks || {};
  const as = ai.summary || {};
  const ws = v.workspace || {};
  const wb = ws.blocks || {};
  const cost = v.cost || {};
  const cb = cost.blocks || {};
  const settings = v.settings || {};
  const sb = settings.blocks || {};

  const projects = (files.projects || hb.projects || []).map((p) => ({
    id: p.project || p.path, name: p.name || p.display_name || p.project || p.path,
    path: p.project || p.path, type: "—", goal: p.goal || "",
    counts: p.counts || {},
    grant: {
      mode: p.authorized ? "files_writable" : "revoked",
      state: p.authorized ? "live" : "unavailable",
      reason: p.auth_reason || (p.authorized ? "已有项目授权" : "授权已撤销"),
    },
    updated_at: p.updated_at || "",
  }));
  const projectRows = (hb.projects || []).map((p) => ({
    id: p.path, name: p.name, path: p.path, type: "—", goal: p.goal || "",
    counts: p.counts || {},
    grant: { mode: "unknown", state: "unknown", reason: "L05 未返回授权模式" },
    updated_at: "",
  }));
  const merged = projectRows.length ? projectRows.map((row) => {
    const f = projects.find((p) => p.id === row.id);
    return f ? { ...row, grant: f.grant, updated_at: f.updated_at || "" } : row;
  }) : projects;

  const clientRows = (ab.clients || []).map((c) => ({
    id: c.agent, name: c.label, installed: c.installed, version: c.version,
    connection: c.connection, state_reason: c.state_reason, roles: c.roles || [],
    models: c.models || [], auth: c.auth || {}, billing: c.billing || {},
    quota: c.quota || {},
    // Fixture 的历史 online 证据不等于本次在线可用；在线 Worker 未启用时一律按未验证处理。
    online_verified: false,
    selectable: !!c.selectable, block_reason: c.block_reason || "",
    truth: "synthetic",
  }));
  const aiSummary = {
    ...as,
    verified_online: 0,
    online_worker: "unavailable",
    selectable: clientRows.filter((c) => c.selectable).length,
    connected: clientRows.filter((c) => c.connection === "connected" || c.connection === "connected_unverified").length,
  };

  const pendingApprovals = ((cb.approvals || {}).pending || []).map((r) => ({
    kind: "budget",
    id: r.id, project: r.project, client: r.client, amount: r.amount,
    requested_by: r.requested_by, expires_at: r.expires_at, confirm_phrase: r.confirm_phrase,
    command: `agenthub-admin.cmd budget-approve ${r.id}`,
  }));

  const actions = [];
  (hb.alerts || []).forEach((a) => actions.push({
    kind: a.status === "FAILED" ? "failure" : "uncertain", title: a.title,
    why: `${a.reason_code} · ${a.reason}`, project: a.project, ref: a.step_id,
    action: "task", tone: a.status === "FAILED" ? "red" : "amber",
    truth: "synthetic",
  }));
  pendingApprovals.forEach((a) => actions.push({
    kind: "approval", title: `预算申请 ${a.id}`, why: `${a.client} ${a.amount} 次，等待本机 owner 批准`,
    project: a.project, ref: a.id, action: "approval", tone: "amber", truth: "synthetic",
  }));
  (clientRows.filter((c) => c.connection === "blocked" || c.connection === "unavailable")).forEach((c) => actions.push({
    kind: "client", title: `${c.name} ${c.connection === "blocked" ? "被阻塞" : "不可用"}`,
    why: c.block_reason || c.state_reason, project: "", ref: c.id, action: "ai", tone: "purple", truth: "synthetic",
  }));

  const pipeline = (hb.pipeline || []).map((p) => {
    if (p.id === "ai") return {
      ...p, state: "partial",
      detail: `${aiSummary.selectable} 个可选，0 个在线已验证；在线 Worker 未启用`,
    };
    if (p.id === "workspace") return {
      ...p, state: "partial",
      detail: `${(ws.summary || {}).connected || 0} 个会话探测 · 在线未复验`,
    };
    return p;
  });

  const model = {
    schema: "agenthub.v040.model/1",
    source: "legacy",
    source_detail: "L05 兼容接口 · Fixture 契约",
    version: boot.version || "0.5.0-l05",
    generated_at: new Date().toISOString(),
    current_project: project || merged[0]?.id || "",
    projects: merged,
    limitations: boot.limitations || [],
    security: boot.security,
    security_token: (boot.security || {}).state_token || "",
    fallback_reason: "",
    home: {
      summary: {
        running: hs.running, failed: hs.failed, percent: hs.percent,
        goal: hs.goal, display_name: hs.display_name,
        ai_selectable: aiSummary.selectable, ai_total: aiSummary.total,
        workspace_state: hs.workspace_state, cost_state: hs.cost_state,
      },
      actions,
      current: { goal: hs.goal, percent: hs.percent, next: hb.next || {}, project },
      pipeline,
      activity: hb.activity || [],
    },
    tasks: {
      summary: { running: ts.running, failed: ts.failed, queued: ts.queued, completed: ts.completed,
        parallel_limit: ts.parallel_limit, process_running: ts.process_running },
      process: (tb.current || {}).process || {},
      rows: [].concat(...["running", "failed", "queued", "done"].map((k) => (tb.groups || {})[k] || [])),
      groups: tb.groups || {},
      drafts: [], batches: [],
      dag: { steps: ((sb.advanced_dag || {}).steps || []), edges: [] },
      approvals: pendingApprovals,
      artifacts: tb.artifacts || [],
      reasons: tb.reasons || {},
      truth: "synthetic",
    },
    ai: {
      summary: aiSummary, clients: clientRows, modes: ab.modes || {},
      catalog: { families: [], services: [] },
      routing: { previews: [], policy: sb.routing || {} },
      quota: {},
      cost: {
        summary: cost.summary || {}, kpis: cb.kpis || [], by_client: cb.by_client || [],
        usage: cb.usage_by_client || [], unknown: cb.unknown || {}, pricing: cb.pricing || {},
        split: cb.split || {},
      },
      truth: "synthetic",
    },
    workspace: {
      summary: ws.summary || {}, environments: wb.environments || [],
      screenshot: wb.screenshot || {}, host: wb.host || {},
      browser: null, desktop: null,
      truth: "synthetic",
      reason: "L05 只返回会话探测；S05/S08 适配需 T01 挂载",
    },
    testing: null,
    dev: null,
    settings: {
      runtime: sb.runtime || boot.runtime || {}, modes: sb.modes || {},
      routing: sb.routing || {}, authorization: sb.authorization || {},
      features: sb.features || [], services: [],
      ui: sb.ui || boot.settings || {},
      security: sb.security || {},
      k_services: sb.k_services || [],
      l_services: sb.l_services || [],
      version: boot.version || "",
      data_root: (boot.runtime || {}).data_root || "",
      core_root: (boot.runtime || {}).core_root || "",
    },
    services: [],
    sections: {
      testing: { available: false, reason: "T01 尚未挂载 /api/testing/*；本页在兼容模式下不伪造测试结果。" },
      dev: { available: false, reason: "T01 尚未挂载 /api/snapshot；本页在兼容模式下不伪造开发协作状态。" },
    },
    truth: "synthetic",
  };
  return model;
}

async function legacyAction(name, payload) {
  const path = name.startsWith("workspace/") ? name : name;
  const res = await getJSON(`/api/l05/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-L05-Token": (state.model && state.model.security_token) || "" },
    body: JSON.stringify({ ...payload, mode: "fixture" }),
  });
  return res;
}

/* ------------------------- handoff / commands ------------------------- */
export function approvalCommand(a) {
  const isTask = a.kind === "task" || Boolean(a.task_id);
  if (isTask && ((!a.command) || (a.availability && a.availability.ok !== true))) {
    return `当前不可审批或执行：${(a.availability || {}).code || "UNKNOWN"}\n${a.note || "请核对任务状态与数据根"}`;
  }
  const cmd = a.command || `agenthub-admin.cmd budget-approve ${a.id}`;
  return `${cmd}\n确认短语：${a.confirm_phrase || "（见审批卡片）"}`;
}

export function handoffText() {
  const m = state.model;
  if (!m) return "";
  const p = currentProject();
  const h = (m.home && m.home.summary) || {};
  const t = (m.tasks && m.tasks.summary) || {};
  const next = (m.home && m.home.current && m.home.current.next) || {};
  const failures = ((m.home && m.home.actions) || []).filter((a) => a.kind === "failure" || a.kind === "uncertain");
  const appr = (m.tasks && m.tasks.approvals) || [];
  const lines = [
    `# AgentHub 交接 · ${projectName(p)}`,
    "",
    `- 生成时间：${new Date().toLocaleString("zh-CN")}`,
    `- 数据来源：${sourceText(m.source)}${m.source === "synthetic" ? "（合成样本，不可作为审批依据）" : m.source === "legacy" ? "（L05 Fixture 契约，不可作为审批依据）" : ""}`,
    `- 工程：${p || "未选择"}`,
    `- 目标：${h.goal || "未设置"}`,
    `- 完成度：${isNum(h.percent) ? h.percent + "%" : "未知"}（运行 ${h.running ?? "?"} / 失败 ${h.failed ?? "?"}）`,
    `- 任务队列：运行 ${t.running ?? "?"} · 失败 ${t.failed ?? "?"} · 排队 ${t.queued ?? "?"} · 完成 ${t.completed ?? "?"}`,
    "",
    "## 下一步",
    next.step_id ? `- ${next.step_id} · ${next.title}（执行者 ${next.agent || "未知"}）` : "- 没有待执行步骤",
    "",
    "## 需要人工处理",
    ...(failures.length ? failures.map((f) => `- [${f.kind === "failure" ? "失败" : "待核对"}] ${f.ref || ""} ${f.title} · ${f.why}`) : ["- 无"]),
    "",
    "## 待审批（只能在本机控制台批准）",
    ...(appr.length ? appr.map((a) => a.client
      ? `- ${a.id} · ${a.client} ${a.amount ?? "?"} 次 · ${a.command || ""}`
      : `- ${a.id} · ${a.command || "需在本机控制台确认"}`) : ["- 无"]),
    "",
  ];
  return lines.join("\n");
}

export function sourceText(source) {
  const s = String(source || "unknown");
  if (s === "synthetic") return "模拟 / 合成";
  if (s === "legacy") return "L05 兼容 / Fixture";
  if (s === "live") return "真实";
  if (s === "offline") return "离线验证";
  if (s === "mixed") return "混合来源";
  if (s === "unconfigured") return "未配置";
  return "未知";
}

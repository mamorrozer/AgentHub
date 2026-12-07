/* S07 testing studio UI.  No framework, no external assets. */
"use strict";

const S = {
  overview: null, runs: [], cases: null, runId: null, run: null,
  matrix: null, defects: null, evidence: null, report: null,
  tab: "overview", csrf: "", filterStatus: "ALL", job: null, busy: false,
};

const API_BASE = ((document.querySelector('meta[name="s07-api-base"]') || {}).content || "/api/testing").replace(/\/$/, "");
const L05_TOKEN_RAW = ((document.querySelector('meta[name="l05-state-token"]') || {}).content || "").trim();
const L05_TOKEN = L05_TOKEN_RAW && L05_TOKEN_RAW !== "__L05_STATE_TOKEN__" ? L05_TOKEN_RAW : "";
const READONLY = API_BASE !== "/api/testing" && !L05_TOKEN;
const apiURL = (path) => path.replace(/^\/api\/testing(?=\/|$)/, API_BASE);
const downloadURL = (runId, path) => API_BASE !== "/api/testing" ? "" :
  `/api/testing/download?run_id=${encodeURIComponent(runId)}&path=${encodeURIComponent(path)}`;

const el = (id) => document.getElementById(id);
const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (v) => (v == null ? "-" : String(v));
const shortHash = (h) => (h ? h.slice(0, 12) + "…" : "-");
const clock = () => { el("clock").textContent = new Date().toLocaleTimeString("zh-CN", { hour12: false }); };

async function api(path, params) {
  const qs = params ? "?" + new URLSearchParams(params).toString() : "";
  const res = await fetch(apiURL(path) + qs, { credentials: "same-origin" });
  const doc = await res.json();
  if (!doc.ok) throw new Error(doc.error || doc.code || "API 失败");
  return doc.data;
}
async function post(path, body) {
  const headers = { "Content-Type": "application/json", "X-S07-Token": S.csrf };
  if (L05_TOKEN) headers["X-L05-Token"] = L05_TOKEN;
  const res = await fetch(apiURL(path), {
    method: "POST", credentials: "same-origin",
    headers,
    body: JSON.stringify(body || {}),
  });
  const doc = await res.json();
  if (!doc.ok) throw new Error(doc.error || doc.code || "请求失败");
  return doc.data;
}
function banner(msg, kind) {
  const b = el("banner");
  if (!msg) { b.hidden = true; b.textContent = ""; return; }
  b.hidden = false; b.textContent = msg;
  b.style.borderColor = kind === "bad" ? "#5a2330" : "#5a4520";
  b.style.background = kind === "bad" ? "#1c0c11" : "#211b0d";
  b.style.color = kind === "bad" ? "#ff9c9c" : "#f7cd7c";
}

function statusChip(status) {
  const map = { PASS: "pass", FAIL: "fail", BLOCKED: "blocked", ERROR: "error",
    SUCCESS: "pass", FAILED: "fail", INCOMPLETE: "warn", TENTATIVE: "warn",
    PENDING_ANALYSIS: "pending", NONE_FOUND: "pending", UNCONFIRMED: "warn",
    UNKNOWN: "pending", NOT_TESTED: "pending", OPEN: "pending", CONFIRMED: "pass" };
  return `<span class="chip ${map[status] || "pending"}">${esc(status || "-")}</span>`;
}
function sevChip(sev) {
  const cls = sev === "blocker" ? "sev-blocker" : sev === "major" ? "sev-major" : "sev-minor";
  return `<span class="${cls}">${esc(sev || "-")}</span>`;
}
function kpi(num, cap) { return `<div class="stat"><div class="num">${esc(num)}</div><div class="cap">${esc(cap)}</div></div>`; }

function verdictClass(v) {
  if (["SUCCESS", "PASS", "NONE_FOUND"].includes(v)) return v === "NONE_FOUND" ? "neutral" : "success";
  if (["FAIL", "FAILED", "INCOMPLETE"].includes(v)) return "fail";
  return "warn";
}
function verdictCard(label, value, note, cls) {
  return `<div class="vcard ${cls}"><div class="label">${esc(label)}</div>
    <div class="value">${esc(value || "-")}</div><div class="note">${esc(note || "")}</div></div>`;
}

async function loadSession() {
  try { S.csrf = (await api("/api/testing/session")).csrf || ""; } catch (e) { S.csrf = ""; }
}

async function refreshOverview() {
  S.overview = await api("/api/testing/overview");
  S.runs = (await api("/api/testing/runs", { limit: 100 })).runs || [];
  fillSelects();
  const wanted = S.runId || (S.overview.latest && S.overview.latest.run_id) ||
    (S.runs[0] && S.runs[0].run_id);
  if (wanted && wanted !== S.runId) await loadRun(wanted);
  else if (wanted && !S.run) await loadRun(wanted);
}

function fillSelects() {
  const ts = el("targetSelect");
  const prevT = ts.value;
  ts.innerHTML = (S.overview.targets || []).map((t) =>
    `<option value="${esc(t.id)}">${esc(t.label || t.id)}</option>`).join("");
  if (prevT) ts.value = prevT;
  const rs = el("runSelect");
  const prevR = S.runId;
  rs.innerHTML = S.runs.map((r) =>
    `<option value="${esc(r.run_id)}">${esc(r.target)} · ${esc((r.run_id || "").slice(0, 22))}</option>`).join("");
  if (prevR) rs.value = prevR;
}

async function loadRun(id) {
  S.runId = id;
  S.run = await api("/api/testing/run", { run_id: id });
  S.matrix = await api("/api/testing/matrix", { run_id: id }).catch(() => null);
  S.defects = await api("/api/testing/defects", { run_id: id }).catch(() => null);
  S.evidence = await api("/api/testing/evidence", { run_id: id }).catch(() => null);
  S.report = null;
  el("runSelect").value = id;
}

function render() {
  const v = el("view");
  banner("");
  if (S.tab === "overview") v.innerHTML = overviewHTML();
  else if (S.tab === "matrix") v.innerHTML = matrixHTML();
  else if (S.tab === "cases") v.innerHTML = casesHTML();
  else if (S.tab === "runs") v.innerHTML = runsHTML();
  else if (S.tab === "defects") v.innerHTML = defectsHTML();
  else if (S.tab === "evidence") v.innerHTML = evidenceHTML();
  else if (S.tab === "report") v.innerHTML = reportHTML();
  bindView();
}

/* ---------------- overview ---------------- */
function overviewHTML() {
  const o = S.overview;
  const run = S.run;
  const tri = (run && run.tri_state) || {};
  const counts = (run && run.counts) || {};
  const protocol = o.protocol || {};
  const verdicts = tri.task_status ? `
    <div class="verdict">
      ${verdictCard("测试任务", tri.task_status,
        `计划 ${(tri.task_detail || {}).planned_cases || 0} · 终态 ${(tri.task_detail || {}).accounted_cases || 0} · 执行器错误 ${(tri.task_detail || {}).executor_errors || 0}`,
        verdictClass(tri.task_status))}
      ${verdictCard("被测程序", tri.dut_status,
        `通过 ${counts.pass || 0} · 失败 ${counts.fail || 0} · 阻断 ${counts.blocked || 0}`,
        verdictClass(tri.dut_status))}
      ${verdictCard("缺陷发现", tri.defect_discovery,
        `确认 ${(tri.defect_detail || {}).confirmed || 0} · 待定 ${(tri.defect_detail || {}).tentative || 0}`,
        verdictClass(tri.defect_discovery))}
    </div>` : `<div class="empty">还没有运行记录。选择一个合成靶标，点击“运行计划”。</div>`;

  const matrixRows = (o.target_matrix || []).map((row) => {
    const latest = row.latest;
    return `<tr>
      <td class="name">${esc(row.target)}</td>
      <td>${esc((row.transports || []).join(" / "))}</td>
      <td>${latest ? statusChip((latest.tri_state || {}).task_status) : statusChip("NOT_TESTED")}</td>
      <td>${latest ? statusChip((latest.tri_state || {}).dut_status) : statusChip("NOT_TESTED")}</td>
      <td>${latest ? statusChip((latest.tri_state || {}).defect_discovery) : statusChip("NOT_TESTED")}</td>
      <td>${latest ? fmt((latest.counts || {}).pass) : "-"}</td>
      <td>${latest ? fmt((latest.counts || {}).fail) : "-"}</td>
      <td>${latest ? `<button class="ghost" data-run="${esc(latest.run_id)}">打开</button>` : "-"}</td>
    </tr>`;
  }).join("");

  const recent = (o.recent_runs || []).map((r) => `<tr>
      <td class="mono">${esc((r.finished_at || "").replace("T", " ").replace("Z", ""))}</td>
      <td class="name">${esc(r.target)}</td>
      <td>${statusChip((r.tri_state || {}).task_status)}</td>
      <td>${statusChip((r.tri_state || {}).dut_status)}</td>
      <td>${fmt((r.counts || {}).pass)} / ${fmt((r.counts || {}).fail)} / ${fmt((r.counts || {}).blocked)}</td>
      <td>${fmt(r.defect_count)}</td>
      <td><button class="ghost" data-run="${esc(r.run_id)}">打开</button></td>
    </tr>`).join("");

  return `
  <div class="hero">
    <div>
      <h1>${esc(protocol.protocol_id || "SNAP-1")} 测试工作台 <span class="tag">合成靶标 · 非真实赛事</span></h1>
      <div class="sub" style="margin-top:8px">${esc(protocol.title || "")} · 需求 ${protocol.requirements || 0} 条 · 消息 ${protocol.messages || 0} 种 · 最大 payload ${protocol.max_payload || "-"} B</div>
      <div class="sub">${esc(protocol.disclaimer || "")}</div>
    </div>
    <div class="hero-right">
      <div class="card" style="padding:12px 16px;min-width:210px">
        <div class="cap">当前运行</div>
        <div class="mono" style="margin-top:4px">${esc((run && run.run_id) || "无")}</div>
        <div class="sub">${esc((run && run.target) || "")} · ${esc((run && run.label) || "")}</div>
      </div>
    </div>
  </div>

  ${verdicts}

  <div class="grid k4">
    <div class="card">${kpi(o.counts.runs, "运行记录")}</div>
    <div class="card">${kpi(o.counts.cases, "设计用例")}</div>
    <div class="card">${kpi(o.counts.targets, "合成靶标")}</div>
    <div class="card">${kpi(o.counts.confirmed_defects, "已确认缺陷")}</div>
  </div>

  <div class="grid k2">
    <div class="card">
      <div class="card-head"><h2>靶标矩阵</h2><span class="sub">每个靶标最近一次运行</span></div>
      <table class="matrix"><thead><tr><th>靶标</th><th>通道</th><th>任务</th><th>被测</th><th>缺陷发现</th><th>PASS</th><th>FAIL</th><th></th></tr></thead>
      <tbody>${matrixRows || `<tr><td colspan="8" class="sub">暂无</td></tr>`}</tbody></table>
    </div>
    <div class="card">
      <div class="card-head"><h2>运行计划</h2><span class="sub">${READONLY ? "只读接入" : "单任务 · 无队列"}</span></div>
      ${READONLY ? `<div class="empty">只读接入视图：不在此处新建调度器。运行、重放和报告生成请在 S07 工作台执行，结果通过同一证据目录读取。</div>
      <div class="notice" style="margin-top:10px">真实 COM 口保持 BLOCKED；本地执行不绕过 OS 隔离。</div>` : `
      <div class="run-panel">
        <label>靶标<select id="planTarget">${(S.overview.targets || []).map((t) => `<option value="${esc(t.id)}">${esc(t.label || t.id)}</option>`).join("")}</select></label>
        <label>标签<input id="planLabel" value="ui" maxlength="24"></label>
        <div class="chks" id="planChannels">
          ${["loopback", "tcp", "udp", "serial", "serial_com"].map((c) => `<label><input type="checkbox" value="${c}" ${c === "serial_com" ? "" : "checked"}>${c}</label>`).join("")}
        </div>
        <button class="primary" id="btnStartRun">开始运行</button>
      </div>
      <div class="chks" style="margin-top:10px"><label><input type="checkbox" id="planTools" checked>同时执行 unittest / pytest / C 探针适配检查</label></div>
      <div class="job" id="jobPanel"></div>
      <div class="notice" style="margin-top:10px">运行在独立进程内完成：协议用例 → 缺陷最小复现 → 覆盖矩阵与报告。真实 COM 口保持 BLOCKED。</div>`}
    </div>
  </div>

  <div class="card">
    <div class="card-head"><h2>最近运行</h2><button class="ghost" id="btnGotoRuns">全部记录</button></div>
    <table><thead><tr><th>完成时间</th><th>靶标</th><th>任务</th><th>被测</th><th>PASS / FAIL / BLOCKED</th><th>缺陷</th><th></th></tr></thead>
    <tbody>${recent || `<tr><td colspan="7" class="sub">暂无运行</td></tr>`}</tbody></table>
  </div>

  <div class="footer-note">策略：${esc(JSON.stringify(o.policy || {}))} · 无第二套生产调度器 · 不读取缺陷答案</div>`;
}

/* ---------------- matrix ---------------- */
function matrixHTML() {
  const m = S.matrix;
  if (!m) return `<div class="empty">当前运行没有覆盖矩阵。先执行一次运行。</div>`;
  const rows = (m.rows || []).map((r) => {
    const pct = r.executed ? Math.round((r.passed / r.designed) * 100) : 0;
    return `<tr>
      <td class="name">${esc(r.requirement_id)}</td>
      <td>${esc(r.title)}</td>
      <td>${r.designed}</td><td>${r.executed}</td><td>${r.passed}</td><td>${r.failed}</td><td>${r.blocked}</td>
      <td style="min-width:110px"><div class="bar ${r.failed ? "bad" : r.status === "PASS" ? "" : "warn"}"><i style="width:${pct}%"></i></div></td>
      <td>${statusChip(r.status)}</td>
      <td class="mono">${esc((r.failed_case_ids || []).join(", "))}</td>
    </tr>`;
  }).join("");
  return `<div class="card">
    <div class="card-head"><h2>需求 → 用例 → 结果 追踪矩阵</h2><span class="sub">${esc(m.run_id)}</span></div>
    <div class="grid k3" style="margin-bottom:14px">
      <div class="card" style="background:#0b1826">${kpi(`${Math.round((m.design_coverage_rate || 0) * 100)}%`, "设计覆盖率")}</div>
      <div class="card" style="background:#0b1826">${kpi(`${Math.round((m.verified_coverage_rate || 0) * 100)}%`, "验证通过率")}</div>
      <div class="card" style="background:#0b1826">${kpi(m.requirement_count, "需求条目")}</div>
    </div>
    <table class="matrix"><thead><tr><th>需求</th><th>标题</th><th>设计</th><th>执行</th><th>通过</th><th>失败</th><th>阻断</th><th>进度</th><th>状态</th><th>失败用例</th></tr></thead>
    <tbody>${rows}</tbody></table>
    <div class="notice" style="margin-top:10px">${esc(m.note || "")}</div>
  </div>`;
}

/* ---------------- cases ---------------- */
function casesHTML() {
  const doc = S.cases;
  if (!doc) return `<div class="empty">用例尚未加载。</div>`;
  const cats = ["ALL", ...Array.from(new Set((doc.cases || []).map((c) => c.category)))];
  return `<div class="card">
    <div class="card-head"><h2>用例库</h2><span class="sub">${doc.case_count} 个用例 · oracle=${esc(doc.oracle)}</span></div>
    <div class="toolbar">
      <div class="tabs" id="caseCats">${cats.map((c) => `<button class="tab ${c === "ALL" ? "on" : ""}" data-cat="${esc(c)}">${esc(c)}</button>`).join("")}</div>
      <input id="caseSearch" placeholder="搜索 case_id / 标题 / 需求">
    </div>
    <div id="caseTable">${caseTableHTML("ALL", "")}</div>
  </div>`;
}
function caseTableHTML(cat, q) {
  const cases = (S.cases.cases || []).filter((c) =>
    (cat === "ALL" || c.category === cat) &&
    (!q || (c.case_id + c.title + (c.requirement_ids || []).join(" ")).toLowerCase().includes(q.toLowerCase())));
  return `<table><thead><tr><th>ID</th><th>标题</th><th>分类</th><th>需求</th><th>通道</th><th>失败严重度</th><th>步骤</th></tr></thead>
    <tbody>${cases.map((c) => `<tr data-case="${esc(c.case_id)}">
      <td class="name">${esc(c.case_id)}</td><td>${esc(c.title)}</td>
      <td><span class="chip">${esc(c.category)}</span></td>
      <td class="mono">${esc((c.requirement_ids || []).join(", "))}</td>
      <td>${esc(c.channel)}</td><td>${sevChip(c.severity_if_fail)}</td><td>${(c.steps || []).length}</td>
    </tr>`).join("") || `<tr><td colspan="7" class="sub">没有匹配用例</td></tr>`}</tbody></table>`;
}

/* ---------------- runs ---------------- */
function runsHTML() {
  const rows = (S.runs || []).map((r) => `<tr data-run="${esc(r.run_id)}">
    <td class="mono">${esc((r.finished_at || "").replace("T", " ").replace("Z", ""))}</td>
    <td class="name">${esc(r.target)}</td><td>${esc(r.label)}</td>
    <td>${statusChip((r.tri_state || {}).task_status)}</td><td>${statusChip((r.tri_state || {}).dut_status)}</td>
    <td>${fmt((r.counts || {}).pass)} / ${fmt((r.counts || {}).fail)} / ${fmt((r.counts || {}).blocked)}</td>
    <td>${fmt(r.defect_count)}</td><td class="mono">${esc((r.run_id || "").slice(-18))}</td>
  </tr>`).join("");
  const detail = S.run ? runDetailHTML() : `<div class="empty">选择一次运行查看用例级证据。</div>`;
  return `<div class="card">
    <div class="card-head"><h2>运行记录</h2><span class="sub">点击一行切换当前运行</span></div>
    <table><thead><tr><th>完成</th><th>靶标</th><th>标签</th><th>任务</th><th>被测</th><th>P / F / B</th><th>缺陷</th><th>run_id</th></tr></thead>
    <tbody>${rows || `<tr><td colspan="8" class="sub">暂无</td></tr>`}</tbody></table>
  </div>${detail}`;
}
function runDetailHTML() {
  const run = S.run;
  const tri = run.tri_state || {};
  const results = (run.results || []).filter((r) => S.filterStatus === "ALL" || r.status === S.filterStatus);
  const tabs = ["ALL", "PASS", "FAIL", "BLOCKED", "ERROR"];
  const rows = results.map((r) => `<tr data-case="${esc(r.case_id)}">
    <td class="name">${esc(r.case_id)}</td><td>${esc(r.title)}</td><td>${esc(r.category)}</td><td>${esc(r.channel)}</td>
    <td>${statusChip(r.status)}</td><td class="mono">${esc((r.requirement_ids || []).join(", "))}</td>
    <td class="mono">${esc((r.failure_signature || "").slice(0, 42))}</td><td>${r.duration_ms} ms</td>
  </tr>`).join("");
  const tools = (run.tool_checks || []).map((t) => `<tr><td class="name">${esc(t.check_id)}</td><td>${esc(t.kind)}</td>
    <td>${statusChip(t.status)}</td><td>${esc(t.reason || t.output_tail && t.output_tail.slice(-80) || "")}</td></tr>`).join("");
  return `<div class="card">
    <div class="card-head"><h2>运行详情 · ${esc(run.run_id)}</h2>
      <span class="sub">${esc(run.target)} · ${run.duration_ms} ms · ${esc(run.started_at)}</span></div>
    <div class="verdict" style="margin-bottom:14px">
      ${verdictCard("测试任务", tri.task_status, JSON.stringify(tri.task_detail || {}), verdictClass(tri.task_status))}
      ${verdictCard("被测程序", tri.dut_status, JSON.stringify(tri.dut_detail || {}), verdictClass(tri.dut_status))}
      ${verdictCard("缺陷发现", tri.defect_discovery, JSON.stringify(tri.defect_detail || {}), verdictClass(tri.defect_discovery))}
    </div>
    <div class="toolbar"><div class="tabs" id="runStatusTabs">${tabs.map((t) => `<button class="tab ${t === S.filterStatus ? "on" : ""}" data-rstatus="${t}">${t}</button>`).join("")}</div>
      <span class="sub">点击用例查看原始收发字节</span></div>
    <table><thead><tr><th>用例</th><th>标题</th><th>分类</th><th>通道</th><th>结果</th><th>需求</th><th>失败签名</th><th>耗时</th></tr></thead>
    <tbody>${rows || `<tr><td colspan="8" class="sub">没有匹配结果</td></tr>`}</tbody></table>
    ${tools ? `<div style="margin-top:16px"><h2 style="margin-bottom:8px">外部工具适配检查</h2>
      <table><thead><tr><th>检查</th><th>类型</th><th>结果</th><th>说明</th></tr></thead><tbody>${tools}</tbody></table></div>` : ""}
  </div>`;
}

/* ---------------- defects ---------------- */
function defectsHTML() {
  const d = S.defects;
  if (!d || !(d.defects || []).length) {
    return `<div class="empty">当前运行没有缺陷记录。若被测程序全部通过，这是正常结果；也可能意味着覆盖不足。</div>`;
  }
  const cards = d.defects.map((x) => {
    const repro = x.minimal_repro || {};
    const steps = (repro.steps || []).map((s, i) => `<div class="step">
      <span class="n">${i + 1}</span><span class="op">${esc(s.op)}</span>
      <span class="detail">seq=${esc(s.seq)} · ${esc(JSON.stringify(s.params || {}))}${s.note ? " · " + esc(s.note) : ""}</span>
    </div>`).join("");
    const hex = (repro.request_hex || []).join("\n");
    return `<div class="defect">
      <div class="defect-head">
        <div><div class="defect-title">${esc(x.defect_id)} · ${esc(x.title)}</div>
          <div class="defect-meta">${sevChip(x.severity)} ${statusChip(x.status)} <span class="chip">${esc(x.area)}</span>
          <span>用例 ${esc((x.case_ids || []).slice(0, 6).join(", "))}${(x.case_ids || []).length > 6 ? ` 等 ${(x.case_ids || []).length} 个` : ""}</span></div></div>
        <div class="mono">${(x.reproducibility || {}).reproduced || 0}/3</div>
      </div>
      <div class="kv">
        <div class="k">期望</div><div class="v">${esc((x.expected || {}).expected)}</div>
        <div class="k">实际</div><div class="v">${esc((x.expected || {}).observed)}</div>
        <div class="k">根因假设</div><div class="v">${esc((x.root_cause || {}).hypothesis)} <span class="chip">置信度 ${esc((x.root_cause || {}).confidence)}</span></div>
        <div class="k">下一步</div><div class="v">${esc((x.root_cause || {}).next_action)}</div>
      </div>
      <div style="margin-top:10px"><div class="sub">最小复现（${repro.step_count || 0} 步，步骤级 ddmin）</div><div class="steps">${steps}</div></div>
      ${hex ? `<div class="code" style="margin-top:8px">${esc(hex)}</div>` : ""}
      <div class="btn-row">
        ${READONLY ? '<button class="ghost" data-copy="' + esc(repro.replay_command || "") + '">复制复现命令</button>' : `<button class="ghost" data-replay="${esc(x.defect_id)}">重放最小复现</button>
        <button class="ghost" data-copy="${esc(repro.replay_command || "")}">复制复现命令</button>`}
        <span class="notice">${esc(repro.replay_command || "")}</span>
      </div>
    </div>`;
  }).join("");
  return `<div class="card">
    <div class="card-head"><h2>缺陷登记</h2><span class="sub">${esc(d.target)} · ${d.defect_count} 个 · 自动最小复现</span></div>
    ${cards}
    <div class="notice">缺陷由失败用例自动聚类；根因是启发式假设，需人工确认。最小复现按 3 次重放验证稳定性。</div>
  </div>`;
}

/* ---------------- evidence ---------------- */
function evidenceHTML() {
  const e = S.evidence;
  if (!e) return `<div class="empty">暂无证据索引。</div>`;
  const rows = (e.entries || []).map((x) => `<tr data-evidence="${esc(x.path)}">
    <td class="mono">${esc(x.path)}</td><td><span class="chip">${esc(x.kind)}</span></td>
    <td>${x.bytes}</td><td class="mono" title="${esc(x.sha256)}">${esc(shortHash(x.sha256))}</td>
    <td><button class="ghost" data-open="${esc(x.path)}">查看</button></td>
  </tr>`).join("");
  return `<div class="card">
    <div class="card-head"><h2>证据索引</h2><span class="sub">${esc(e.run_id)} · ${e.count} 个文件 · 每项 SHA-256</span></div>
    <table><thead><tr><th>路径</th><th>类型</th><th>字节</th><th>SHA-256</th><th></th></tr></thead><tbody>${rows}</tbody></table>
  </div>`;
}

/* ---------------- report ---------------- */
function reportHTML() {
  if (!S.report) return `<div class="card"><div class="card-head"><h2>测试报告</h2>
    ${READONLY ? "" : '<button class="primary" id="btnGenReport">生成 / 刷新报告</button>'}</div>
    <div class="empty">还没有加载报告。</div></div>`;
  return `<div class="card">
    <div class="card-head"><h2>测试报告</h2><span class="sub">${esc(S.report.run_id)} · sha256 ${esc(shortHash(S.report.sha256))}</span></div>
    <div class="btn-row" style="margin-bottom:12px">
      ${READONLY ? "" : `<button class="ghost" id="btnGenReport">重新生成</button>
      <button class="ghost" id="btnExport">导出证据包</button>`}
      ${downloadURL(S.report.run_id, "REPORT.md") ? `<a class="ghost" style="text-decoration:none" href="${downloadURL(S.report.run_id, "REPORT.md")}">下载 Markdown</a>` : ""}
      <button class="ghost" id="btnCopyReport">复制全文</button>
    </div>
    <div class="md">${mdToHTML(S.report.markdown || "")}</div>
  </div>`;
}

function mdToHTML(md) {
  const lines = md.split(/\r?\n/);
  const out = [];
  let table = null, code = false, codeLines = [];
  const flushTable = () => {
    if (!table) return;
    const head = table[0], body = table.slice(2);
    out.push(`<table><thead><tr>${head.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${body.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
    table = null;
  };
  for (const line of lines) {
    if (line.startsWith("```")) {
      if (code) { out.push(`<div class="code">${esc(codeLines.join("\n"))}</div>`); codeLines = []; code = false; }
      else { flushTable(); code = true; }
      continue;
    }
    if (code) { codeLines.push(line); continue; }
    if (line.trim().startsWith("|")) {
      const cells = line.trim().replace(/^\||\|$/g, "").split("|").map((s) => s.trim());
      if (!table) table = [cells]; else table.push(cells);
      continue;
    }
    flushTable();
    if (/^###\s/.test(line)) out.push(`<h3>${esc(line.replace(/^###\s+/, ""))}</h3>`);
    else if (/^##\s/.test(line)) out.push(`<h2>${esc(line.replace(/^##\s+/, ""))}</h2>`);
    else if (/^#\s/.test(line)) out.push(`<h1>${esc(line.replace(/^#\s+/, ""))}</h1>`);
    else if (/^-\s/.test(line)) out.push(`<li>${esc(line.replace(/^-\s+/, ""))}</li>`);
    else if (line.trim() === "") out.push("");
    else out.push(`<p>${esc(line)}</p>`);
  }
  flushTable();
  if (code && codeLines.length) out.push(`<div class="code">${esc(codeLines.join("\n"))}</div>`);
  return out.join("\n");
}

/* ---------------- interactions ---------------- */
function bindView() {
  document.querySelectorAll("[data-run]").forEach((b) => b.addEventListener("click", async (e) => {
    const id = b.getAttribute("data-run");
    if (!id) return;
    try { await loadRun(id); S.tab = "runs"; syncNav(); render(); } catch (err) { banner(err.message, "bad"); }
  }));
  const goto = el("btnGotoRuns");
  if (goto) goto.addEventListener("click", () => switchTab("runs"));
  const start = el("btnStartRun");
  if (start) start.addEventListener("click", startRun);
  const planTarget = el("planTarget");
  if (planTarget) planTarget.addEventListener("change", () => { el("targetSelect").value = planTarget.value; });
  if (el("caseCats")) {
    document.querySelectorAll("#caseCats .tab").forEach((b) => b.addEventListener("click", () => {
      document.querySelectorAll("#caseCats .tab").forEach((x) => x.classList.remove("on"));
      b.classList.add("on");
      el("caseTable").innerHTML = caseTableHTML(b.getAttribute("data-cat"), el("caseSearch").value);
      bindCaseRows();
    }));
    el("caseSearch").addEventListener("input", () => {
      const on = document.querySelector("#caseCats .tab.on");
      el("caseTable").innerHTML = caseTableHTML(on ? on.getAttribute("data-cat") : "ALL", el("caseSearch").value);
      bindCaseRows();
    });
  }
  document.querySelectorAll("[data-rstatus]").forEach((b) => b.addEventListener("click", () => {
    S.filterStatus = b.getAttribute("data-rstatus");
    render();
  }));
  document.querySelectorAll("[data-case]").forEach((row) => row.addEventListener("click", () => openCase(row.getAttribute("data-case"))));
  document.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", (e) => {
    e.stopPropagation();
    openEvidence(b.getAttribute("data-open"));
  }));
  document.querySelectorAll("[data-evidence]").forEach((row) => row.addEventListener("click", () => openEvidence(row.getAttribute("data-evidence"))));
  document.querySelectorAll("[data-replay]").forEach((b) => b.addEventListener("click", () => replayDefect(b.getAttribute("data-replay"))));
  document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.getAttribute("data-copy")); banner("已复制复现命令"); }
    catch (e) { banner("复制失败，请手动选择命令", "bad"); }
  }));
  const gen = el("btnGenReport");
  if (gen) gen.addEventListener("click", generateReport);
  const exp = el("btnExport");
  if (exp) exp.addEventListener("click", exportBundle);
  const copyReport = el("btnCopyReport");
  if (copyReport) copyReport.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText((S.report || {}).markdown || ""); banner("报告已复制"); }
    catch (e) { banner("复制失败", "bad"); }
  });
}
function bindCaseRows() {
  document.querySelectorAll("#caseTable tr[data-case]").forEach((row) =>
    row.addEventListener("click", () => openCase(row.getAttribute("data-case"))));
}

async function openCase(caseId) {
  let record = null;
  if (S.run) {
    const item = (S.run.results || []).find((r) => r.case_id === caseId);
    if (item && item.evidence && item.evidence.transcript) {
      try {
        record = JSON.parse((await api("/api/testing/file", { run_id: S.runId, path: item.evidence.transcript })).text);
      } catch (e) { record = item; }
    } else if (item) record = item;
  }
  if (!record && S.cases) record = (S.cases.cases || []).find((c) => c.case_id === caseId);
  if (!record) { banner("找不到用例记录", "bad"); return; }
  const steps = (record.steps || []).map((s, i) => {
    const failures = (s.failures || []).map((f) => `${f.kind}: ${f.detail}`).join("；");
    return `<div class="step"><span class="n">${i + 1}</span><span class="op">${esc(s.op)}</span>
      <span class="detail">seq=${esc(s.seq)} · timeout=${esc(s.timeout_ms)}${s.note ? " · " + esc(s.note) : ""}<br>
      ${s.expected !== undefined ? "expect=" + esc(JSON.stringify(s.expect || s.expected)) + "<br>" : ""}
      ${s.sent_hex ? "TX " + esc(s.sent_hex) + "<br>" : ""}${s.received_hex ? "RX " + esc(s.received_hex) : ""}
      ${failures ? `<br><span class="sev-blocker">${esc(failures)}</span>` : ""}</span></div>`;
  }).join("");
  showModal(`${record.case_id} · ${record.title || ""}`,
    `<div class="defect-meta" style="margin-bottom:10px">${statusChip(record.status)}
      <span class="chip">${esc(record.category || "")}</span><span class="chip">${esc(record.channel || "")}</span>
      <span class="mono">${esc((record.requirement_ids || []).join(", "))}</span></div>
      <div class="steps">${steps || `<div class="sub">该用例没有步骤记录</div>`}</div>
      ${record.failure_signature ? `<div class="code" style="margin-top:10px">${esc(record.failure_signature)}</div>` : ""}`,
    `<button class="ghost" id="modalClose2">关闭</button>`);
  const c = el("modalClose2");
  if (c) c.addEventListener("click", closeModal);
}

async function openEvidence(path) {
  try {
    const doc = await api("/api/testing/file", { run_id: S.runId, path });
    let text = doc.text;
    if (path.endsWith(".json") || path.endsWith(".jsonl")) {
      try {
        if (path.endsWith(".json")) text = JSON.stringify(JSON.parse(text), null, 2);
      } catch (e) { /* keep raw */ }
    }
    showModal(path, `<div class="code">${esc(text)}</div>`,
      `${downloadURL(S.runId, path) ? `<a class="ghost" style="text-decoration:none" href="${downloadURL(S.runId, path)}">下载</a>` : ""}
       <button class="ghost" id="modalClose2">关闭</button>`);
    const c = el("modalClose2"); if (c) c.addEventListener("click", closeModal);
  } catch (err) { banner("读取证据失败: " + err.message, "bad"); }
}

async function replayDefect(defectId) {
  if (!S.runId) return;
  try {
    banner("正在重放最小复现…");
    const out = await post("/api/testing/replay", { run_id: S.runId, defect_id: defectId });
    banner("");
    showModal(`重放 ${defectId}`,
      `<div class="kv"><div class="k">结果</div><div class="v">${statusChip(out.status)}</div>
        <div class="k">匹配缺陷区域</div><div class="v">${esc(out.matches_area)}</div>
        <div class="k">失败签名</div><div class="v mono">${esc(out.signature)}</div></div>
        <div class="code" style="margin-top:10px">${esc(JSON.stringify(out.failures, null, 2))}</div>`,
      `<button class="ghost" id="modalClose2">关闭</button>`);
    const c = el("modalClose2"); if (c) c.addEventListener("click", closeModal);
  } catch (err) { banner("重放失败: " + err.message, "bad"); }
}

async function generateReport() {
  if (!S.runId) return;
  try {
    banner("正在生成报告与证据包…");
    const out = await post("/api/testing/report", { run_id: S.runId });
    S.report = (await api("/api/testing/report", { run_id: S.runId }));
    S.evidence = (await api("/api/testing/evidence", { run_id: S.runId }));
    banner("");
    render();
    showModal("报告已生成", `<div class="kv"><div class="k">报告</div><div class="v">${esc(out.report)}</div>
      <div class="k">覆盖矩阵</div><div class="v">${esc(out.coverage)}</div>
      <div class="k">证据</div><div class="v">${esc(out.evidence)} 个文件</div></div>`,
      `<button class="ghost" id="modalClose2">关闭</button>`);
    const c = el("modalClose2"); if (c) c.addEventListener("click", closeModal);
  } catch (err) { banner("生成失败: " + err.message, "bad"); }
}
async function exportBundle() {
  if (!S.runId) return;
  try {
    const out = await post("/api/testing/export", { run_id: S.runId });
    banner(`证据包: ${out.bundle} · ${out.files} 个文件 · ${out.bytes} 字节`);
  } catch (err) { banner("导出失败: " + err.message, "bad"); }
}

function showModal(title, body, foot) {
  el("modalTitle").textContent = title;
  el("modalBody").innerHTML = body;
  el("modalFoot").innerHTML = foot || "";
  el("modal").showModal();
}
function closeModal() { el("modal").close(); }

/* ---------------- run ---------------- */
async function startRun() {
  if (S.busy) return;
  const target = el("planTarget").value;
  const channels = Array.from(document.querySelectorAll("#planChannels input:checked")).map((x) => x.value);
  if (!channels.length) { banner("至少选择一个通道", "bad"); return; }
  const label = el("planLabel").value || "ui";
  const tools = el("planTools").checked;
  try {
    S.busy = true;
    el("btnStartRun").disabled = true;
    banner("已提交运行…");
    const out = await post("/api/testing/run", { target, channels, label, tools });
    S.job = out.job;
    pollJob();
  } catch (err) {
    S.busy = false; el("btnStartRun").disabled = false;
    banner("提交失败: " + err.message, "bad");
  }
}
async function pollJob() {
  const tick = async () => {
    if (!S.job) return;
    try { S.job = await api("/api/testing/job", { id: S.job.id }); } catch (e) { /* keep */ }
    const panel = el("jobPanel");
    if (panel) {
      panel.classList.add("show");
      const done0 = ["done", "failed"].includes(S.job.status);
      panel.innerHTML = `<div>${done0 ? "" : '<span class="spinner"></span>'}<span class="phase">${esc(S.job.phase)}</span>
        · ${esc(S.job.message || "")}</div>
        <div class="sub">${esc(S.job.target)} · ${esc((S.job.channels || []).join(", "))} ${S.job.run_id ? "· " + esc(S.job.run_id) : ""}</div>
        ${S.job.error ? `<div class="err">${esc(S.job.error)}</div>` : ""}`;
    }
    const done = ["done", "failed"].includes(S.job.status);
    if (!done) { setTimeout(tick, 1200); return; }
    S.busy = false;
    const startButton = el("btnStartRun");
    if (startButton) startButton.disabled = false;
    if (S.job.status === "failed") { banner("运行失败: " + (S.job.error || ""), "bad"); return; }
    banner("");
    await refreshOverview();
    if (S.job.run_id) { await loadRun(S.job.run_id); }
    S.tab = "runs"; syncNav(); await ensureTab("runs"); render();
  };
  tick();
}

/* ---------------- tabs ---------------- */
const TITLES = { overview: "总览", matrix: "需求覆盖", cases: "用例库", runs: "运行记录",
  defects: "缺陷", evidence: "证据", report: "报告" };
function syncNav() {
  document.querySelectorAll("#nav .nav-item").forEach((b) =>
    b.classList.toggle("active", b.getAttribute("data-tab") === S.tab));
  el("crumb").textContent = TITLES[S.tab] || S.tab;
}
async function ensureTab(tab) {
  if (tab === "cases" && !S.cases) S.cases = await api("/api/testing/cases");
  if (tab === "matrix" && !S.matrix && S.runId) S.matrix = await api("/api/testing/matrix", { run_id: S.runId });
  if (tab === "defects" && !S.defects && S.runId) S.defects = await api("/api/testing/defects", { run_id: S.runId });
  if (tab === "evidence" && !S.evidence && S.runId) S.evidence = await api("/api/testing/evidence", { run_id: S.runId });
  if (tab === "report" && !S.report && S.runId) {
    try { S.report = await api("/api/testing/report", { run_id: S.runId }); }
    catch (e) { S.report = null; }
  }
}
async function switchTab(tab) {
  S.tab = tab; syncNav(); await ensureTab(tab); render();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* ---------------- boot ---------------- */
async function boot() {
  clock(); setInterval(clock, 1000);
  const params = new URLSearchParams(location.search);
  if (params.get("run")) S.runId = params.get("run");
  if (params.get("tab") && TITLES[params.get("tab")]) S.tab = params.get("tab");
  await loadSession();
  try {
    await refreshOverview();
    syncNav();
    if (S.tab !== "overview") await ensureTab(S.tab);
    render();
  } catch (err) {
    banner("初始化失败: " + err.message, "bad");
    el("view").innerHTML = `<div class="empty">无法加载工作台数据。请确认服务已启动，且已运行过 design。</div>`;
  }
  el("btnRefresh").addEventListener("click", async () => {
    try { S.cases = null; await refreshOverview(); await ensureTab(S.tab); render(); banner(""); }
    catch (e) { banner("刷新失败: " + e.message, "bad"); }
  });
  const quick = el("btnQuickRun");
  if (quick) {
    quick.hidden = READONLY;
    quick.addEventListener("click", () => {
      switchTab("overview").then(() => {
        if (el("planTarget")) el("planTarget").value = el("targetSelect").value;
      });
    });
  }
  el("runSelect").addEventListener("change", async (e) => {
    try { await loadRun(e.target.value); await ensureTab(S.tab); render(); }
    catch (err) { banner("加载运行失败: " + err.message, "bad"); }
  });
  el("targetSelect").addEventListener("change", (e) => {
    const row = (S.overview.target_matrix || []).find((x) => x.target === e.target.value);
    if (row && row.latest) { loadRun(row.latest.run_id).then(() => { ensureTab(S.tab); render(); }).catch(() => {}); }
    if (el("planTarget")) el("planTarget").value = e.target.value;
  });
  document.querySelectorAll("#nav .nav-item").forEach((b) =>
    b.addEventListener("click", () => switchTab(b.getAttribute("data-tab"))));
  el("modalClose").addEventListener("click", closeModal);
  el("modal").addEventListener("click", (e) => { if (e.target === el("modal")) closeModal(); });
}
boot();

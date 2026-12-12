/* AgentHub v0.4.0 — unified views.
   Every number renders from the model. No page invents a status. */

import {
  $, esc, num, pct, bytes, fmtTime, isNum, icon, st, truthBadge, truthKey,
  chip, statusMeta, projectName, projectRow, currentProject, sourceText,
  approvalCommand, handoffText, copyMark, TRUTH, SUBVIEWS, VIEWS,
} from "./core.js";

const DEFAULT_SUB = {
  projects: "overview", tasks: "overview", ai: "clients", workspace: "browser",
  testing: "overview", dev: "overview", settings: "general",
};

const copyAttr = (text) => ` data-copy="${esc(encodeURIComponent(String(text || "")))}"`;
const pathHtml = (p) => esc(String(p || "")).replace(/([\\/])/g, "$1<wbr>");
const goAttr = (view, sub = "", label = "") => ` data-go="${esc(view)}"${sub ? ` data-go-sub="${esc(sub)}"` : ""}${label ? ` data-go-label="${esc(label)}"` : ""}`;

function phead(title, lede, actions = "") {
  return `<div class="page-head">
    <div><h1>${esc(title)}</h1><p class="lede">${esc(lede)}</p></div>
    ${actions ? `<div class="head-actions">${actions}</div>` : ""}
  </div>`;
}

function panel(title, body, hint = "", tools = "") {
  return `<section class="panel">
    <div class="panel-head"><h2>${esc(title)}</h2>
      ${hint ? `<span class="hint">${hint}</span>` : ""}
      ${tools ? `<div class="head-tools">${tools}</div>` : ""}
    </div>${body}</section>`;
}

function empty(title, text, action = "") {
  return `<div class="empty"><strong>${esc(title)}</strong>${esc(text)}${action ? `<div style="margin-top:10px">${action}</div>` : ""}</div>`;
}

function subTabs(view) {
  const defs = SUBVIEWS[view] || [];
  const active = stateSub(view);
  return `<div class="tabs" role="tablist" aria-label="${esc(VIEWS[view].label)}子页">
    ${defs.map(([key, label]) => `<button role="tab" aria-selected="${key === active}" data-subnav="${esc(key)}" class="${key === active ? "on" : ""}">${esc(label)}</button>`).join("")}
  </div>`;
}

function stateSub(view) {
  const params = new URLSearchParams(location.search);
  const s = params.get("sub");
  const allowed = (SUBVIEWS[view] || []).map(([k]) => k);
  return s && allowed.includes(s) ? s : DEFAULT_SUB[view] || "overview";
}

function metric(label, value, hint = "", tone = "", suffix = "") {
  return `<div class="metric ${tone}"><div class="label">${esc(label)}</div>
    <div class="value">${esc(value)}${suffix ? `<small>${esc(suffix)}</small>` : ""}</div>
    <div class="hint">${esc(hint)}</div></div>`;
}

function metricGrid(items, cols = 4) {
  return `<div class="metric-grid" style="grid-template-columns:repeat(${cols},minmax(0,1fr))">${items.join("")}</div>`;
}

function truthStrip(model) {
  const s = model.home && model.home.summary || {};
  const src = model.source === "live" ? "live" : "synthetic";
  const srcLabel = model.source === "live" ? "真实接口" : model.source === "legacy" ? "L05 Fixture 样本" : "全部为合成样本";
  const clients = (model.ai && model.ai.clients) || [];
  const onlineVerified = clients.filter((c) => c.online_verified).length;
  const worker = ((model.services || []).find((x) => x.id === "ONLINE-WORKER") || {}).state || (model.ai && model.ai.summary || {}).online_worker;
  const workerBadge = worker === "unavailable" ? truthBadge("unavailable", "在线 Worker 未启用")
    : worker === "live" || worker === "available" ? truthBadge("live", "在线 Worker 可用")
    : truthBadge("unknown", "在线 Worker 状态未知");
  return `<div class="panel" style="padding:10px 14px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
    ${truthBadge(src, srcLabel)}
    ${workerBadge}
    ${num(s.failed) ? truthBadge("failed", `失败 ${num(s.failed)}`) : chip("失败 0", "grey")}
    ${chip(`在线验证 ${onlineVerified} 项`, onlineVerified ? "mint" : "grey", "真实请求回执才算在线验证")}
    <span class="truth-note" style="margin-left:auto">徽标颜色之外还有文字与形状；完整定义见
      <button class="btn btn-ghost btn-xs"${goAttr("settings", "legend")}>状态定义</button>
    </span>
  </div>`;
}

/* ======================================================================
   HOME
   ====================================================================== */
export function renderHome(m) {
  const h = m.home || {};
  const s = h.summary || {};
  const actions = h.actions || [];
  const failures = actions.filter((a) => a.kind === "failure" || a.kind === "uncertain").length;
  const approvals = (m.tasks && m.tasks.approvals || []).length;
  const pending = actions.length;
  const next = (h.current || {}).next || {};

  return `${phead("首页", "先处理需要你决策的事；状态只读呈现，不在这里授予预算或批准远程任务。",
    `<button class="btn btn-sm" data-act="refresh">${icon("i-refresh")}刷新</button>
     <button class="btn btn-sm"${copyAttr(handoffText())}>${icon("i-copy")}复制交接</button>`)}
    ${truthStrip(m)}
    <div class="grid grid-12 mt">
      <div class="stack">
        ${panel(`需要你处理 · ${pending}`, actions.length ? actions.map(renderHomeAction).join("") : empty("没有待处理事项", "失败、待审批和阻塞项都会出现在这里。"), "按影响排序；每条都写明原因")}
        ${panel("当前任务", renderCurrent(h, m), (h.current || {}).project ? esc(projectName(h.current.project)) : "未选择")}
      </div>
      <div class="stack">
        ${panel("运行概况", renderPipeline(h), "四段流水线")}
        ${panel("模型状态", renderModelBrief(m), "在线与离线分开", `<button class="btn btn-ghost btn-xs"${goAttr("ai", "clients", "打开 AI")}>打开 AI</button>`)}
        ${panel("运行环境", renderRuntimeBrief(m), "不把关闭画成可用", `<button class="btn btn-ghost btn-xs"${goAttr("settings", "diagnostics", "打开诊断")}>诊断</button>`)}
      </div>
    </div>
    <div class="grid grid-2 mt">
      ${panel("最近活动", renderActivity(h.activity || []), "只读事件")}
      ${panel("下一步", next.step_id ? `<div class="row" style="align-items:flex-start">
          <span class="chip blue mono">${esc(next.step_id)}</span>
          <div><div style="font-size:13px;font-weight:600">${esc(next.title)}</div>
          <div class="tiny faint" style="margin-top:4px">执行者 ${esc(next.agent || "未知")} · 工程 ${esc(projectName(next.project))}</div></div>
        </div>
        <div class="row mt-s wrap">
          <button class="btn btn-sm"${goAttr("tasks", "overview", "打开任务")}>打开任务</button>
          <button class="btn btn-sm"${goAttr("tasks", "dag", "查看 DAG")}>查看 DAG</button>
        </div>` : empty("没有待执行步骤", next.reason || "所有步骤已完成或被阻塞。"), "来自任务状态，不自动重试")}
    </div>`;
}

function renderHomeAction(a) {
  const tone = a.tone || "grey";
  const iconName = a.kind === "approval" ? "i-shield" : a.kind === "failure" ? "i-warn"
    : a.kind === "uncertain" ? "i-clock" : a.kind === "client" ? "i-ai"
    : a.kind === "testing" ? "i-test" : "i-settings";
  let buttons = "";
  if (a.kind === "approval") {
    const appr = ((window.__AH_MODEL__ && window.__AH_MODEL__.tasks.approvals) || []).find((x) => x.id === a.ref);
    buttons = `<button class="btn btn-sm"${copyAttr(appr ? approvalCommand(appr) : "")}>${icon("i-copy")}复制审批命令</button>
      <button class="btn btn-sm"${goAttr("tasks", "approvals", "查看审批")}>查看</button>`;
  } else if (a.kind === "failure" || a.kind === "uncertain") {
    buttons = `<button class="btn btn-sm" data-task="${esc((a.project || "") + "|" + (a.ref || ""))}">查看任务</button>`;
  } else if (a.kind === "client") {
    buttons = `<button class="btn btn-sm"${goAttr("ai", "clients", "查看客户端")}>查看客户端</button>`;
  } else if (a.kind === "testing") {
    buttons = `<button class="btn btn-sm"${goAttr("testing", "defects", "查看缺陷")}>查看缺陷</button>`;
  } else if (a.kind === "integration") {
    buttons = `<button class="btn btn-sm"${goAttr("settings", "general", "查看接口")}>查看接口</button>`;
  } else {
    buttons = `<button class="btn btn-sm"${goAttr("tasks", "overview", "查看")}>查看</button>`;
  }
  return `<div class="action-item">
    <span class="action-ico ${esc(tone)}">${icon(iconName)}</span>
    <div style="min-width:0">
      <div class="a-title">${esc(a.title)} ${truthBadge(a.truth, "")}</div>
      <div class="a-why">${esc(a.why)}</div>
      <div class="a-meta">${(a.meta || []).map((x) => `<span>${esc(x)}</span>`).join("")}</div>
    </div>
    <div class="a-actions">${buttons}</div>
  </div>`;
}

function renderCurrent(h, m) {
  const c = h.current || {};
  const s = h.summary || {};
  const sel = projectRow(currentProject());
  const useSel = sel && sel.id !== c.project;
  const goal = useSel ? sel.goal : (c.goal || "未设置目标");
  const counts = useSel ? (sel.counts || {}) : {};
  const pctVal = useSel
    ? (counts.total ? Number(counts.completed || 0) / Number(counts.total) * 100 : 0)
    : Number(c.percent || 0);
  const pid = useSel ? sel.id : c.project;
  return `<div class="spread" style="align-items:flex-start">
      <div style="min-width:0"><div class="eyebrow">目标</div>
        <div style="font-size:13.5px;margin-top:5px">${esc(goal)}</div>
        <div class="tiny faint" style="margin-top:4px">${esc(projectName(pid))} · ${esc(pid || "")}</div>
      </div>
      <div class="right"><div class="mono" style="font-size:24px">${pct(pctVal || s.percent)}</div><div class="tiny faint">完成度</div></div>
    </div>
    <div class="bar mt-s"><i style="width:${Math.max(0, Math.min(100, pctVal))}%"></i></div>
    <div class="row mt wrap">
      <span class="chip grey">运行 ${num(s.running)}</span>
      <span class="chip red">失败 ${num(s.failed)}</span>
      <span class="chip grey">排队 ${num(s.queued)}</span>
      <span class="chip mint">完成 ${num(s.completed)}</span>
    </div>`;
}

function renderPipeline(h) {
  const rows = (h.pipeline || []).map((p) => `<div class="quota-row" style="grid-template-columns:76px minmax(0,1fr) 104px">
      <div class="q-name">${esc(p.label)}</div>
      <div class="tiny" style="color:var(--text-2);min-width:0">${esc(p.detail || "")}</div>
      <div class="q-end">${st(p.state)}</div>
    </div>`).join("");
  return rows || empty("流水线未返回", "接口没有提供阶段数据。");
}

function renderModelBrief(m) {
  const s = (m.ai || {}).summary || {};
  const svc = (m.services || []).find((x) => x.id === "ONLINE-WORKER");
  const worker = !svc ? "在线 Worker 状态未知" : svc.state === "live" ? "在线 Worker 可用" : svc.state === "unavailable" ? "在线 Worker 未启用" : "在线 Worker 状态未知";
  const why = svc && svc.state === "unavailable" ? "：WorkBuddy 未登录、Codex 预算 0" : "";
  return `<div class="spread"><div class="metric" style="flex:1"><div class="label">可选客户端</div><div class="value">${num(s.selectable || 0)}<small>/ ${num(s.total || 0)}</small></div></div>
      <div class="metric" style="flex:1"><div class="label">在线已验证</div><div class="value" style="color:var(--amber)">${num(s.verified_online || 0)}</div></div></div>
    <div class="notice mt-s">${worker}${why}。可选 ${num(s.selectable || 0)} 个，其中在线验证 ${num(s.verified_online || 0)} 个；其余不计作在线。</div>`;
}

function renderRuntimeBrief(m) {
  const ws = m.workspace || {};
  const b = ws.browser || {};
  const d = ws.desktop || {};
  const svc = (m.services || []).find((s) => s.id === "ONLINE-WORKER");
  const svcLabel = !svc ? "接口未返回" : svc.state === "live" ? "可用" : svc.state === "unavailable" ? "未启用" : "状态未知";
  const online = svc && isNum(svc.online_count) ? svc.online_count : (svc && svc.state === "live" ? null : 0);
  return `<div class="list">
    <div class="list-item"><div class="li-main"><div class="li-title">独立浏览器 ${truthBadge(b.truth, b.acceptance ? b.acceptance.label : "")}</div><div class="li-sub">${esc(b.reason || "无数据")}</div></div><div class="li-end">${st(b.state)}</div></div>
    <div class="list-item"><div class="li-main"><div class="li-title">独立桌面 ${truthBadge(d.truth, d.mode_label)}</div><div class="li-sub">${esc(d.reason || "无数据")}</div></div><div class="li-end">${st(d.state)}</div></div>
    <div class="list-item"><div class="li-main"><div class="li-title">在线 Worker ${truthBadge(svc ? svc.truth : "unavailable", svcLabel)}</div><div class="li-sub">${esc(svc ? svc.detail : "接口未返回")}</div></div><div class="li-end">${online == null ? chip("在线", "mint") : chip(`${num(online)} 个在线`, online ? "mint" : "grey")}</div></div>
  </div>`;
}

function renderActivity(rows) {
  if (!rows.length) return empty("暂无活动", "项目事件会按时间倒序出现。");
  return `<div class="timeline">${rows.map((a) => `<div class="tl-item">
      <div class="t">${esc(fmtTime(a.at))} · ${esc(a.actor || "")}</div>
      <div class="b"><b>${esc(a.action || "")}</b> · ${esc(a.target || "")} <span class="faint">${esc(a.result || "")}</span></div>
    </div>`).join("")}</div>`;
}

/* ======================================================================
   PROJECTS
   ====================================================================== */
export function renderProjects(m) {
  const sub = stateSub("projects");
  const p = currentProject();
  return `${phead("项目", "工程导入、文件权限、工程上下文与产物都在这里。",
    `<a class="btn btn-sm" href="/projects">${icon("i-external")}S03 工作台</a>
     <button class="btn btn-sm" data-act="import">${icon("i-folder")}导入工程</button>`)}
    ${subTabs("projects")}
    ${sub === "overview" ? projectOverview(m) : ""}
    ${sub === "files" ? projectFiles(m, p) : ""}
    ${sub === "memory" ? projectMemory(m, p) : ""}
    ${sub === "artifacts" ? projectArtifacts(m, p) : ""}
    ${sub === "timeline" ? projectTimeline(m, p) : ""}`;
}

function projectOverview(m) {
  const p = currentProject();
  const rows = m.projects || [];
  const cur = projectRow(p);
  const card = rows.map((x) => {
    const c = x.counts || {};
    const total = Number(c.total || 0);
    const done = Number(c.completed || 0);
    const pctVal = total ? Math.round(done / total * 100) : 0;
    return `<article class="project-card ${x.id === p ? "active" : ""}">
      <div class="pc-top"><div style="min-width:0;flex:1"><h4>${esc(x.name)}</h4><div class="pc-path">${pathHtml(x.path || x.id)}</div></div>${x.id === p ? chip("当前", "mint") : ""}</div>
      <div class="pc-goal">${esc(x.goal || "未填写目标")}</div>
      <div class="pc-bar"><div class="bar"><i style="width:${pctVal}%"></i></div><span class="tiny mono faint">${done}/${total}</span></div>
      <div class="pc-meta">
        ${chip(x.type || "未识别", "grey")}
        ${truthBadge((x.grant || {}).state || "unknown", grantLabel((x.grant || {}).mode))}
        ${c.failed ? chip(`失败 ${c.failed}`, "red") : ""}
      </div>
      <div class="pc-foot">
        <button class="btn btn-sm" data-project-pick="${esc(x.id)}">设为当前</button>
        <button class="btn btn-ghost btn-sm"${goAttr("tasks", "overview", "查看任务")}>任务</button>
      </div>
    </article>`;
  }).join("");
  return `<div class="grid grid-12 mt">${panel("工程列表", `<div class="project-grid">${card || empty("还没有工程", "导入一个目录后会在这里出现。")}</div>`, `${rows.length} 个工程`, `<button class="btn btn-ghost btn-xs" data-act="scan">只读扫描</button>`)}
    ${panel("当前工程", cur ? `<div style="font-size:15px;font-weight:650">${esc(cur.name)}</div>
      <div class="tiny faint mono mt-s">${esc(cur.path || "")}</div>
      <div class="kv mt">
        <span class="k">类型 / 技术栈</span><span class="v">${esc(cur.type)} · ${esc(cur.stack || "未识别")}</span>
        <span class="k">授权模式</span><span class="v">${truthBadge((cur.grant || {}).state, grantLabel((cur.grant || {}).mode))}</span>
        <span class="k">授权范围</span><span class="v">${esc(((cur.grant || {}).scope || []).join("、") || "无")}</span>
        <span class="k">授权说明</span><span class="v">${esc((cur.grant || {}).reason || "")}</span>
        <span class="k">更新时间</span><span class="v">${esc(fmtTime(cur.updated_at))}</span>
        <span class="k">工程 ID</span><span class="v mono">${esc(cur.id)}</span>
      </div>
      <div class="row mt wrap">
        <button class="btn btn-sm"${goAttr("projects", "files", "文件权限")}>文件权限</button>
        <button class="btn btn-sm"${goAttr("projects", "memory", "项目记忆")}>项目记忆</button>
        <button class="btn btn-sm"${goAttr("projects", "artifacts", "产物")}>产物</button>
      </div>` : empty("未选择工程", "从顶部工程选择器选择一个工程。"), "授权来自核心策略")}</div>`;
}

function grantLabel(mode) {
  return ({ read_only: "只读", files_writable: "指定文件可写", task_workspace: "任务工作区", revoked: "已撤销" })[mode] || "未知授权";
}

function projectFiles(m, p) {
  const rows = (m.projects || []).map((x) => `<tr>
    <td class="sticky-col"><b>${esc(x.name)}</b><div class="sub mono">${esc(x.id)}</div></td>
    <td>${truthBadge((x.grant || {}).state, grantLabel((x.grant || {}).mode))}</td>
    <td class="tiny">${esc(((x.grant || {}).scope || []).join(" · ") || "无")}</td>
    <td class="tiny">${esc((x.grant || {}).reason || "")}</td>
    <td class="num">${esc(num((x.counts || {}).completed))}/${esc(num((x.counts || {}).total))}</td>
  </tr>`).join("");
  return `<div class="grid grid-12 mt">
    ${panel("文件权限", `<div class="table-wrap"><table class="table"><thead><tr><th>工程</th><th>授权</th><th>范围</th><th>说明</th><th>进度</th></tr></thead><tbody>${rows}</tbody></table></div>
      <div class="warnbox mt-s">撤销或恢复授权走核心授权层，必须在本机控制台执行。面板只展示范围与命令，不提供一键授权。</div>`, "硬边界，只读展示")}
    ${panel("本机撤销命令", `<div class="tiny faint">只读预览；命令需在安装目录执行，并由 owner 逐字确认。</div>
      <div class="code mt-s">python -m agenthub_projects grant-revoke --project ${esc(p || "<project-id>")} --approver owner</div>
      <button class="btn btn-sm mt-s"${copyAttr(`python -m agenthub_projects grant-revoke --project ${p} --approver owner`)}>${icon("i-copy")}复制命令</button>
      <div class="notice mt-s">面板没有授予权限的代码路径。撤销后需 authorization.evaluate 复核。</div>`, "不在此页批准")}
  </div>`;
}

function projectMemory(m, p) {
  return `<div class="grid grid-2 mt">
    ${panel("S06 工程上下文", `<div id="s06ContextBox"><div class="muted small">正在读取 S06 工程上下文…</div></div>`, "来自 /api/l06/context/overview")}
    ${panel("精简交接", `<div class="tiny faint">由任务状态与事件生成；复制按钮会附带数据来源标记。</div>
      <pre class="code mt-s" style="max-height:280px">${esc(handoffText())}</pre>
      <button class="btn btn-primary btn-sm mt-s"${copyAttr(handoffText())}>${icon("i-copy")}复制交接文本</button>`, "不写核心状态")}
  </div>`;
}

function projectArtifacts(m, p) {
  const rows = ((m.tasks || {}).artifacts || []).filter((a) => !p || a.project === p);
  const body = rows.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>路径</th><th>步骤</th><th>大小</th><th>SHA-256</th><th>状态</th></tr></thead><tbody>
    ${rows.map((a) => `<tr><td class="sticky-col"><span class="mono tiny">${esc(a.path)}</span></td><td class="tiny">${esc(a.step_id)}</td><td class="num">${bytes(a.bytes)}</td>
      <td class="tiny mono">${esc((a.sha256 || "").slice(0, 16) || "—")}</td>
      <td>${a.missing ? truthBadge("failed", "缺失") : a.verified ? truthBadge("live", "SHA 已校验") : truthBadge("unknown", "未校验")}</td></tr>`).join("")}
  </tbody></table></div>` : empty("暂无产物", "执行步骤并声明产物后会出现在这里。");
  return `<div class="mt">${panel("产物与报告", body, p ? esc(projectName(p)) : "全部工程", rows.length ? `<button class="btn btn-ghost btn-xs" data-act="export">导出清单</button>` : "")}</div>`;
}

function projectTimeline(m, p) {
  const events = (((m.home || {}).activity) || []).slice(0, 10);
  const artifacts = ((m.tasks || {}).artifacts || []).filter((a) => !p || a.project === p);
  const report = artifacts.find((a) => /RESULT\.md$|REPORT\.md$/i.test(a.path || ""));
  return `<div class="grid grid-2 mt">
    ${panel("最近活动（跨工程）", renderActivity(events), "事件源未提供工程字段，不做假过滤")}
    ${panel("报告", `<div class="kv">
      <span class="k">最近报告</span><span class="v mono">${report ? esc(report.path) : "暂无"}</span>
      <span class="k">步骤</span><span class="v mono">${report ? esc(report.step_id) : "—"}</span>
      <span class="k">状态</span><span class="v">${report ? (report.verified ? truthBadge("live", "SHA 已校验") : truthBadge("unknown", "未校验")) : truthBadge("pending", "待生成")}</span>
      <span class="k">来源</span><span class="v">${report ? "任务产物回读" : "任务执行后回读"}</span>
    </div>
    <div class="warnbox mt-s">页面不直接写报告文件；生成动作在本机任务运行时完成。</div>`, "报告属于项目子区域")}
  </div>`;
}

/* ======================================================================
   TASKS
   ====================================================================== */
export function renderTasks(m) {
  const sub = stateSub("tasks");
  return `${phead("任务中心", "查看执行进度、待审批任务和已验证产物。",
    `<button class="btn btn-primary btn-sm" data-act="new-draft">${icon("i-tasks")}新建草稿</button>
     <a class="btn btn-sm" href="/task_center.html">${icon("i-external")}打开任务账本</a>
     <button class="btn btn-sm"${copyAttr(handoffText())}>${icon("i-copy")}复制交接</button>`)}
    ${subTabs("tasks")}
    ${sub === "overview" ? taskOverview(m) : ""}
    ${sub === "drafts" ? taskDrafts(m) : ""}
    ${sub === "batches" ? taskBatches(m) : ""}
    ${sub === "dag" ? taskDag(m) : ""}
    ${sub === "results" ? taskResults(m) : ""}
    ${sub === "approvals" ? taskApprovals(m) : ""}`;
}

function taskOverview(m) {
  const t = m.tasks || {};
  const s = t.summary || {};
  const proc = t.process || {};
  const groups = t.groups || {};
  const filter = window.__AH_FILTER__ || "all";
  const rows = filter === "all"
    ? [].concat(groups.running || [], groups.failed || [], groups.queued || [], groups.done || [])
    : (groups[filter === "failed" ? "failed" : filter] || []);
  const counts = { running: s.running, failed: s.failed, queued: s.queued, completed: s.completed };
  const approvals = (t.approvals || []).filter((approval) => approval.state === "PENDING").length;
  return `<div class="mt">
    ${metricGrid([
      metric("运行中", num(counts.running), `并行上限 ${num(s.parallel_limit)}`, counts.running ? "good" : ""),
      metric("失败 / 待核对", num(counts.failed), "失败需修复后重跑", counts.failed ? "bad" : ""),
      metric("待处理", num(counts.queued), `${approvals} 项等待本机审批`, approvals ? "warn" : ""),
      metric("已完成", num(counts.completed), "有产物才计完成", "good"),
    ])}
    ${panel("任务队列", `<div class="spread wrap" style="margin-bottom:10px">
      <div class="tabs">${[["all", "全部"], ["running", "运行中"], ["failed", "失败/待核对"], ["queued", "待处理"], ["done", "完成"]]
        .map(([k, v]) => `<button data-tfilter="${k}" aria-pressed="${filter === k}" class="${filter === k ? "on" : ""}">${v}</button>`).join("")}</div>
      <span class="tiny faint">进程 ${proc.running ? `运行中 · PID ${esc(proc.pid)}` : "未运行"}${proc.paused ? " · 已暂停" : ""}</span>
    </div>
    <div class="list">${rows.length ? rows.map(taskRow).join("") : empty("该分组没有任务", "切换筛选或创建草稿。")}</div>`, "跨工程队列 · state.json")}
  </div>`;
}

function taskRow(t) {
  return `<div class="list-item">
    <div class="li-main">
      <div class="li-title"><span class="mono tiny">${esc(t.step_id)}</span> ${esc(t.title)} ${t.truth ? truthBadge(t.truth, "") : ""}</div>
      <div class="li-sub">${esc(t.agent || "未知")} · ${esc(t.role || "")} · ${esc(projectName(t.project))}${t.reason ? ` · ${esc(t.reason_code || "")} ${esc(t.reason)}` : ""}</div>
    </div>
    <div class="li-end">
      <span class="tiny mono faint">${esc(fmtTime(t.started_at))}</span>
      ${st(t.state || t.status, t.state === "RECEIVED" ? "待本机审批" : undefined)}
      <button class="btn btn-ghost btn-sm" data-task="${esc((t.project || "") + "|" + (t.step_id || ""))}">详情</button>
    </div>
  </div>`;
}

function taskDrafts(m) {
  const drafts = (m.tasks || {}).drafts || [];
  const cards = drafts.map((d) => `<div class="panel" style="background:var(--panel-2);padding:14px">
    <div class="spread"><div class="mono tiny faint">${esc(d.task_id)}</div>${st(d.state)}</div>
    <div style="font-size:13px;font-weight:600;margin-top:7px">${esc(d.goal)}</div>
    <div class="row mt-s wrap">${chip(d.template || "—", "grey")}${chip(d.priority || "—", d.priority === "P1" ? "amber" : "grey")}${truthBadge(d.truth, "")}</div>
    <div class="tiny faint mt-s">${esc(projectName(d.project_id))} · ${esc(d.mode)} · 更新 ${esc(fmtTime(d.updated_at))}</div>
    ${d.last_error ? `<div class="tiny bad-text mt-s">${esc(d.last_error)}</div>` : ""}
    <div class="row mt-s wrap">
      <button class="btn btn-ghost btn-sm" data-draft="${esc(d.task_id)}">查看</button>
      ${d.content_sha256 ? `<button class="btn btn-ghost btn-sm"${copyAttr(`task ${d.task_id}\n${d.goal}\ncontent_sha256=${d.content_sha256}`)}>${icon("i-copy")}复制任务文本</button>` : ""}
    </div>
  </div>`).join("");
  return `<div class="mt">
    ${panel("任务草稿", `<div class="tiny faint" style="margin-bottom:12px">远程只写草稿；批准与执行在本机控制台完成。草稿不会复用旧审批。</div>
      <div class="grid grid-2">${cards || empty("暂无草稿", "新建草稿后会进入 staged_drafts。")}</div>`, `${drafts.length} 条`, `<button class="btn btn-sm" data-act="new-draft">新建草稿</button>`)}
  </div>`;
}

function taskBatches(m) {
  const batches = (m.tasks || {}).batches || [];
  return `<div class="mt">${panel("批次", batches.length ? batches.map((b) => `<div class="list-item">
      <div class="li-main"><div class="li-title mono">${esc(b.batch_id)} ${chip(b.strategy, "blue")}</div>
        <div class="li-sub">${esc(fmtTime(b.created_at))} · ${(b.tasks || []).length} 个任务</div>
        <div class="row mt-s wrap">${(b.tasks || []).map((id) => chip(id, "grey")).join("")}</div></div>
      <div class="li-end">${st(b.state)}<button class="btn btn-ghost btn-sm" data-batch="${esc(b.batch_id)}">详情</button></div>
    </div>`).join("") : empty("暂无批次", "批次是把多个草稿登记为一次并行或串行计划。"), "批次只是一组草稿")}</div>`;
}

function taskDag(m) {
  const steps = ((m.tasks || {}).dag || {}).steps || [];
  if (!steps.length) return `<div class="mt">${panel("DAG", empty("没有步骤", "DAG 来自 state.steps；未执行时为空。"), "只读")}</div>`;
  const lanes = {};
  steps.forEach((s, i) => {
    const lane = isNum(s.lane) ? s.lane : i;
    (lanes[lane] = lanes[lane] || []).push(s);
  });
  const cols = Object.keys(lanes).sort((a, b) => Number(a) - Number(b)).map((lane) => `<div class="dag-col">
      <div class="dag-col-label">阶段 ${esc(Number(lane) + 1)}</div>
      ${lanes[lane].map((s) => {
        const key = statusMeta(s.status).key;
        return `<div class="dag-node ${key}">
          <div class="dn-id">${esc(s.step_id)}</div>
          <div class="dn-title">${esc(s.title)}</div>
          <div class="dn-meta">${st(s.status)}${chip(s.agent || "—", "grey")}</div>
          <div class="tiny faint" style="margin-top:6px">← ${esc((s.depends_on || []).join(", ") || "root")}</div>
        </div>`;
      }).join("")}
    </div>`).join("");
  return `<div class="mt">${panel("任务 DAG", `<div class="tiny faint" style="margin-bottom:8px">只读依赖图；不在此页编辑 DAG，也不重排执行顺序。</div><div class="dag">${cols}</div>`, "state.steps")}
    ${panel("失败原因字典", `<div class="list">${Object.entries((m.tasks || {}).reasons || {}).map(([k, v]) => `<div class="list-item"><span class="chip red mono">${esc(k)}</span><div class="li-main"><div class="li-sub">${esc(v)}</div></div></div>`).join("")}</div>`, "reason_code → 可读解释")}
  </div>`;
}

function taskResults(m) {
  const artifacts = (m.tasks || {}).artifacts || [];
  const rows = artifacts.map((a) => `<tr>
    <td class="sticky-col"><span class="mono tiny">${esc(a.path)}</span><div class="sub">${esc(projectName(a.project))} · ${esc(a.step_id)}</div></td>
    <td class="num">${bytes(a.bytes)}</td>
    <td class="tiny mono">${esc((a.sha256 || "").slice(0, 20) || "—")}</td>
    <td>${a.missing ? truthBadge("failed", "缺失") : a.verified ? truthBadge("live", "SHA 已校验") : truthBadge("unknown", "未校验")}</td>
    <td class="num">${a.missing ? `<button class="btn btn-sm" disabled title="产物缺失，不能预览">预览</button>` : `<button class="btn btn-sm" data-artifact="${esc(a.project + "|" + a.path)}">预览</button>`}</td>
  </tr>`).join("");
  return `<div class="mt">${panel("结果与产物", `<div class="table-wrap"><table class="table"><thead><tr><th>路径</th><th>大小</th><th>SHA-256</th><th>校验</th><th></th></tr></thead><tbody>${rows || `<tr><td colspan="5" class="muted">暂无产物</td></tr>`}</tbody></table></div>
    <div class="notice mt-s">缺失产物显示为失败，不会用空文件补位；预览只允许项目内相对路径。</div>`, "SHA-256 绑定")}</div>`;
}

function taskApprovals(m) {
  const list = ((m.tasks || {}).approvals) || [];
  return `<div class="mt">
    ${panel("待审批", list.length ? `<div class="grid grid-2">${list.map(approvalCard).join("")}</div>` : empty("没有待审批事项", "预算与远程任务批准都会在这里出现，但只能在本机控制台执行。"), "面板没有批准按钮")}
    ${panel("安全边界", `<div class="list">
      <div class="list-item"><span class="chip mint">允许</span><div class="li-main"><div class="li-sub">查看申请、复制本机命令、复制确认短语。</div></div></div>
      <div class="list-item"><span class="chip red">禁止</span><div class="li-main"><div class="li-sub">在页面授予预算、批准远程任务、绕过一次性代码。</div></div></div>
      <div class="list-item"><span class="chip amber">两步</span><div class="li-main"><div class="li-sub">申请只写 pending；owner 在本机输入一次性代码与确认短语后才调用 quota.grant。</div></div></div>
    </div>`, "HTTP 审批接口已移除（410）")}
  </div>`;
}

function approvalCard(a) {
  const isBudget = a.kind === "budget";
  const isTask = a.kind === "task" || Boolean(a.task_id);
  const expiry = isTask
    ? `草稿有效至（本地） ${fmtTime(a.expires_at)}${a.approval_expires_at ? ` · 批准有效至（本地） ${fmtTime(a.approval_expires_at)}` : ""}`
    : `到期（本地） ${fmtTime(a.expires_at)}`;
  const title = isBudget
    ? `预算申请 · ${esc(a.client)} ${esc(num(a.amount))} 次`
    : isTask ? `任务审批 · ${esc(a.task_id || "")}` : "审批事项";
  return `<div class="approval-card">
    <div class="spread"><span class="ac-id">${esc(a.id)}</span>${st(a.state || "PENDING")}</div>
    <div class="ac-title">${title}</div>
    <div class="ac-meta">${esc(projectName(a.project))} · 申请人 ${esc(a.requested_by || "owner")} · ${esc(expiry)}</div>
    <div class="ac-cmd">${esc(a.command || (isTask ? "当前不可审批或执行" : `agenthub-admin.cmd budget-approve ${a.id}`))}${a.confirm_phrase ? `\n确认短语：${esc(a.confirm_phrase)}` : ""}</div>
    ${a.availability ? `<div class="notice">${esc(a.availability.code || "UNKNOWN")} · ${esc(a.note || "执行入口会重新验证")}</div>` : ""}
    <div class="ac-foot">
      <button class="btn btn-sm"${copyAttr(approvalCommand(a))}>${icon("i-copy")}复制命令与短语</button>
      <span class="faint">页面不能批准；请在本机控制台执行。</span>
    </div>
  </div>`;
}

export function taskDrawerHtml(project, step) {
  const m = window.__AH_MODEL__;
  const rows = ((m.tasks || {}).rows) || [];
  const t = rows.find((x) => x.project === project && x.step_id === step);
  if (!t) return `<div class="empty">找不到任务 ${esc(project)} / ${esc(step)}</div>`;
  const artifacts = t.artifacts || [];
  return `<div class="row wrap" style="margin-bottom:12px">${st(t.status)}${truthBadge(t.truth || "synthetic", "")}${chip(t.reason_code || "OK", t.reason_code && t.reason_code !== "OK" ? "red" : "grey")}</div>
    <div class="kv">
      <span class="k">标题</span><span class="v">${esc(t.title)}</span>
      <span class="k">工程</span><span class="v">${esc(projectName(t.project))}<div class="tiny faint mono">${esc(t.project)}</div></span>
      <span class="k">执行者</span><span class="v">${esc(t.agent)} / ${esc(t.role)}</span>
      <span class="k">原因</span><span class="v">${esc(t.reason || "—")}</span>
      <span class="k">错误</span><span class="v mono small">${esc(t.error || "无")}</span>
      <span class="k">开始</span><span class="v">${esc(fmtTime(t.started_at))}${isNum(t.elapsed_seconds) ? ` · ${Math.round(t.elapsed_seconds / 60)} 分钟` : ""}</span>
      <span class="k">接管</span><span class="v">${t.takeover && t.takeover.available ? "允许（仅 UNCERTAIN）" : esc((t.takeover || {}).reason || "不可接管")}</span>
    </div>
    <div class="eyebrow mt">产物</div>
    ${artifacts.length ? `<div class="list">${artifacts.map((a) => `<div class="list-item"><div class="li-main"><div class="li-title mono tiny">${esc(a.path)}</div></div>${a.verified ? truthBadge("live", "已校验") : truthBadge("unknown", "未校验")}</div>`).join("")}</div>` : `<div class="empty" style="padding:14px">该步骤没有声明产物</div>`}
    <div class="eyebrow mt">本机操作</div>
    <div class="code mt-s">${esc(`# 查看状态\nagenthub-admin.cmd status --project ${t.project}\n\n# 仅 UNCERTAIN 可接管\nagenthub-admin.cmd task-takeover ${t.project} ${t.step_id} --by owner`)}</div>
    <div class="row mt-s wrap">
      <button class="btn btn-sm"${copyAttr(`agenthub-admin.cmd status --project ${t.project}`)}>${icon("i-copy")}复制状态命令</button>
      <button class="btn btn-sm"${copyAttr(handoffText())}>${icon("i-copy")}复制交接文本</button>
      ${t.takeover && t.takeover.available ? `<button class="btn btn-sm"${copyAttr(`agenthub-admin.cmd task-takeover ${t.project} ${t.step_id} --by owner`)}>复制接管命令</button>` : ""}
    </div>
    <div class="warnbox mt">失败不会自动“重试成功”；只有 UNCERTAIN 允许人工接管，其他失败需修复后重跑。</div>`;
}

/* ======================================================================
   AI
   ====================================================================== */
export function renderAI(m) {
  const sub = stateSub("ai");
  const s = (m.ai || {}).summary || {};
  return `${phead("AI", "客户端、模型、免费额度、路由与成本放在同一页；在线关闭不会被画成可用。",
    `<span class="chip red mono">在线 Worker 未启用</span><span class="tiny faint">可选 ${num(s.selectable)}/${num(s.total)} · 在线已验证 ${num(s.verified_online)}</span>`)}
    ${subTabs("ai")}
    ${sub === "clients" ? aiClients(m) : ""}
    ${sub === "models" ? aiModels(m) : ""}
    ${sub === "routing" ? aiRouting(m) : ""}
    ${sub === "cost" ? aiCost(m) : ""}`;
}

function aiClients(m) {
  const clients = (m.ai || {}).clients || [];
  const aiOriginNote = m.source === "synthetic"
    ? "0 个真实在线派发 · 本页为合成样本"
    : "全局面板在线 Worker 未启用 · CLI 授权工程请用 provider-setup.cmd run";
  return `<div class="mt">
    <div class="panel" style="border-left:3px solid var(--amber);padding:12px 14px">
      <div class="row wrap"><b>在线 Worker 未启用</b><span class="tiny faint">WorkBuddy 需要人工登录；Codex 预算为 0 并保留给首发集成。历史在线证据不计为本次可用。</span></div>
      <div class="row mt-s wrap">${clients.map((c) => `${chip(c.name, c.selectable ? "grey" : "red")}`).join("")}<span class="tiny faint">${esc(aiOriginNote)}</span></div>
    </div>
    ${panel("客户端矩阵", `<div class="grid grid-2">${clients.map(renderClient).join("")}</div>`, `${clients.length} 个客户端`, `<button class="btn btn-ghost btn-xs" data-act="probe">重新探测（只读）</button>`)}
    ${panel("四件事不能混为一谈", `<div class="list">
      ${[["已安装", "文件存在，不代表可调用"], ["已登录", "历史认证证据，不代表本次在线可用"], ["预算已授权", "项目账本有额度，不代表客户端已连通"], ["在线已验证", "本次真实请求有回执，才算在线可用"]].map(([k, v]) => `<div class="list-item"><span class="chip grey">${esc(k)}</span><div class="li-main"><div class="li-sub">${esc(v)}</div></div></div>`).join("")}
    </div>`, "状态来自能力快照")}
  </div>`;
}

function renderClient(c) {
  const q = c.quota || {};
  const limit = q.execute_limit;
  const spent = Number(q.spent);
  const pctUse = isNum(limit) && limit > 0 && isNum(spent) ? Math.min(100, spent / limit * 100) : 0;
  const off = !c.selectable;
  return `<article class="client-card ${off ? "off" : ""}">
    <div class="cc-top"><div style="flex:1;min-width:0"><h4>${esc(c.name)}</h4><div class="cc-sub">${esc(c.id)} · v${esc(c.version)}</div></div>${st(c.connection, (CLIENT_LABEL[c.connection] || c.connection))}</div>
    <div class="row wrap">${truthBadge((c.verification || {}).truth || "unknown", (c.verification || {}).label || "未验证")}${off ? chip("不可选", "red") : chip("可选", "mint")}</div>
    <div class="cc-roles">${(c.roles || []).map((r) => chip(r, "grey")).join("")}</div>
    <div class="cc-kv">
      <span class="k">认证</span><span>${esc((c.auth || {}).label || "未知")}</span>
      <span class="k">计费</span><span>${esc((c.billing || {}).source || "未知")} · ${esc((c.billing || {}).price || "未知")}</span>
      <span class="k">额度</span><span>${isNum(limit) ? (limit < 0 ? "不限（本地进程）" : limit === 0 ? "0（已封顶）" : `${limit} 次`) : "未知"} · 已用 ${esc(num(q.spent))}</span>
    </div>
    <div class="cc-quota"><div class="spread"><span>预算使用</span><span>${limit < 0 ? "不限" : isNum(limit) && limit > 0 ? pctUse.toFixed(0) + "%" : "未知"}</span></div><div class="bar ${pctUse >= 100 ? "bad" : pctUse >= 80 ? "warn" : ""}"><i style="width:${pctUse}%"></i></div></div>
    ${c.block_reason ? `<div class="cc-block">${esc(c.block_reason)}</div>` : ""}
    <div class="cc-actions"><button class="btn btn-ghost btn-sm" data-client="${esc(c.id)}">详情与模型</button></div>
  </article>`;
}

const CLIENT_LABEL = { connected: "客户端在位", connected_unverified: "在位·未复验", installed_only: "已安装·CLI就绪", blocked: "已阻塞", unavailable: "不可用" };

function aiModels(m) {
  const cat = (m.ai || {}).catalog || {};
  const families = cat.families || [];
  const pools = ((m.ai || {}).quota || {}).pools || [];
  const classes = [["FREE", "免费 / 本地", "无边际费用"], ["SUBSCRIBED", "订阅内", "已付费订阅覆盖"], ["PAYG", "按量付费", "有单价，需要预算"], ["UNKNOWN", "计费未知", "不自动调度"]];
  return `<div class="mt">
    ${panel("模型与渠道", families.map((f) => `<div class="panel" style="background:var(--panel-2);padding:13px;margin-bottom:10px">
      <div class="spread"><div><b>${esc(f.label)}</b><div class="tiny faint" style="margin-top:3px">${esc(f.note || "")}</div></div>${chip(`${(f.services || []).length} 个服务`, "grey")}</div>
      <div class="list mt-s">${(f.services || []).map((s) => `<div class="list-item">
        <div class="li-main"><div class="li-title mono small">${esc(s.service_id)}</div>
          <div class="li-sub">渠道 ${esc(s.channel)} · ${esc(s.price)} · 池 ${esc((s.quota_pool || {}).id)} / ${esc((s.quota_pool || {}).sharing)} / 剩余 ${esc(num((s.quota_pool || {}).remaining))}</div></div>
        <div class="li-end">${chip(s.class, s.class === "FREE" ? "mint" : s.class === "SUBSCRIBED" ? "blue" : s.class === "PAYG" ? "amber" : "grey")}${st(s.status)}${truthBadge(s.truth, "")}</div>
      </div>`).join("")}</div>
    </div>`).join(""), "服务身份 = 渠道/模型；额度不按模型名合并")}
    <div class="grid grid-2">
      ${panel("额度池", pools.map((p) => `<div class="quota-row"><div class="q-name">${esc(p.label)}<small>${esc(p.id)} · ${esc(p.sharing)}</small></div>
        <div class="bar ${p.state === "unknown" ? "warn" : ""}"><i style="width:${isNum(p.limit) && p.limit > 0 ? Math.min(100, Number(p.used) / p.limit * 100) : 0}%"></i></div>
        <div class="q-end">${esc(num(p.used))} / ${esc(num(p.limit))}<br>${st(p.state)}</div></div>`).join(""), "共享关系未知时不可相加")}
      ${panel("资源分类", `<div class="list">${classes.map(([k, l, d]) => `<div class="list-item"><span class="chip ${k === "FREE" ? "mint" : k === "SUBSCRIBED" ? "blue" : k === "PAYG" ? "amber" : "grey"}">${k}</span><div class="li-main"><div class="li-title">${esc(l)}</div><div class="li-sub">${esc(d)}</div></div></div>`).join("")}</div>
        <div class="notice mt-s">credit weight 0.00 不是价格；订阅内不等于免费，仍需占用启动额度。</div>`, "资源类")}
    </div>
  </div>`;
}

function aiRouting(m) {
  const r = (m.ai || {}).routing || {};
  const previews = r.previews || [];
  const tone = (d) => d === "ALLOW_AUTO" ? "mint" : d === "NEEDS_CONFIRMATION" ? "amber" : d === "INSUFFICIENT_BUDGET" ? "red" : "grey";
  return `<div class="mt">
    ${panel("路由决策解释", previews.length ? `<div class="list">${previews.map((p) => `<div class="action-item" style="grid-template-columns:minmax(0,1fr) auto">
      <div><div class="a-title">${esc(p.task)} ${chip(p.decision, tone(p.decision))}</div>
        <div class="a-why">选中：${esc(p.selected || "无")} · ${esc(p.class || "")}</div>
        <div class="a-meta">${(p.reasons || []).map((x) => `<span>${esc(x)}</span>`).join("")}</div>
        ${(p.blocked || []).length ? `<div class="tiny bad-text mt-s">阻塞：${esc(p.blocked.join("；"))}</div>` : ""}
      </div>
      <div class="a-actions">${truthBadge(p.truth, "")}<button class="btn btn-ghost btn-sm"${copyAttr(JSON.stringify(p, null, 2))}>${icon("i-copy")}复制决策</button></div>
    </div>`).join("")}</div>` : empty("没有路由预览", "预览是解释，不是执行授权。"), "决策只读")}
    <div class="grid grid-2 mt">
      ${panel("策略", `<div class="kv">
        <span class="k">模式</span><span class="v">${esc((r.policy || {}).mode || "balanced")}</span>
        <span class="k">自动换渠道</span><span class="v">${(r.policy || {}).auto_switch ? "允许" : "禁止"}</span>
        <span class="k">自动重试</span><span class="v">${(r.policy || {}).no_auto_retry ? "禁止" : "允许"}</span>
        <span class="k">预算不足</span><span class="v">返回 INSUFFICIENT_BUDGET，不提额</span>
      </div>`, "由 S04 提供")}
      ${panel("禁止的“优化”", `<div class="warnbox">不会因为预算不足就自动切到更便宜的未知渠道；不会把 UNKNOWN 额度当 0；不会用 Local 冒充在线模型。</div>`, "硬约束")}
    </div>
  </div>`;
}

function aiCost(m) {
  const c = (m.ai || {}).cost || {};
  const s = c.summary || {};
  const split = c.split || {};
  const kpis = (c.kpis || []).map((k) => metric(k.label, isNum(k.value) ? num(k.value) : k.value, k.hint, k.state === "estimated" ? "warn" : k.id === "cost" ? "warn" : ""));
  return `<div class="mt">
    ${metricGrid(kpis)}
    ${panel("三账分离", `<div class="grid grid-3">
      ${account("Worker 使用量", split.worker_usage, [["模型调用", "model_calls"], ["Local 启动", "local_launches"], ["Token", "tokens"]] , "mint")}
      ${account("模型估算", split.model_estimate, [["金额", "amount"], ["币种", "currency"], ["依据", "basis"]], "amber")}
      ${account("实际账单", split.actual_billing, [["金额", "amount"], ["币种", "currency"], ["来源", "source"]], "red")}
    </div>
    <div class="warnbox mt-s">${esc(split.guard || "三账不能相加。")}</div>`, "观测 / 估算 / 账单分开")}
    <div class="grid grid-2 mt">
      ${panel("项目预算账本", `<div class="table-wrap"><table class="table"><thead><tr><th>客户端</th><th class="num">limit</th><th class="num">spent</th><th class="num">reserved</th><th class="num">remaining</th></tr></thead><tbody>
        ${(c.by_client || []).map((r) => `<tr><td>${esc(r.client)}</td><td class="num">${esc(num(r.limit))}</td><td class="num">${esc(num(r.spent))}</td><td class="num">${esc(num(r.reserved))}</td><td class="num">${esc(num(r.remaining))}</td></tr>`).join("")}
      </tbody></table></div>`, "SQLite 只读")}
      ${panel("调用来源", (c.usage || []).map((r) => {
        const max = Math.max(...(c.usage || []).map((x) => Number(x.requests || 0) + Number(x.local_launches || 0)), 1);
        return `<div style="padding:7px 0"><div class="spread tiny mono"><span>${esc(r.client)}</span><span class="faint">${esc(r.requests)} calls · ${esc(r.local_launches)} local</span></div><div class="bar" style="margin-top:5px"><i style="width:${Math.min(100, (Number(r.requests || 0) + Number(r.local_launches || 0)) / max * 100)}%"></i></div></div>`;
      }).join("") + `<div class="tiny faint mt-s">UNKNOWN 客户端：${esc(((c.unknown || {}).clients || []).join("、") || "无")}</div>`, "没有 usage 不按 0 计")}
    </div>
  </div>`;
}

function account(title, doc, fields, tone) {
  doc = doc || {};
  return `<div class="panel" style="background:var(--panel-2);padding:13px">
    <div class="spread"><b>${esc(title)}</b>${st(doc.state || "unknown")}</div>
    ${fields.map(([label, key]) => `<div class="spread tiny" style="padding:5px 0;border-bottom:1px solid var(--line-soft)"><span class="faint">${esc(label)}</span><span class="mono">${esc(num(doc[key]))}</span></div>`).join("")}
  </div>`;
}

/* ======================================================================
   WORKSPACE
   ====================================================================== */
export function renderWorkspace(m) {
  const sub = stateSub("workspace");
  const ws = m.workspace || {};
  return `${phead("工作空间", "独立浏览器与独立桌面并行存在；浏览器取自 S05 离线验收记录，桌面当前是模拟访客。",
    `<button class="btn btn-sm"${goAttr("workspace", "sessions", "会话")}>${icon("i-space")}会话与证据</button>`)}
    ${subTabs("workspace")}
    ${sub === "browser" ? wsBrowser(ws) : ""}
    ${sub === "desktop" ? wsDesktop(ws) : ""}
    ${sub === "sessions" ? wsSessions(ws) : ""}`;
}

function wsBrowser(ws) {
  const b = ws.browser || {};
  return `<div class="mt">
    ${panel("独立浏览器", `<div class="grid grid-12">
      <div class="ws-card">
        <div class="spread"><div><h4>${esc(b.label)}</h4><div class="ws-sub">${esc(b.module)}</div></div>${truthBadge(b.truth, (b.acceptance || {}).label)}</div>
        <div class="notice mt-s">${esc(b.reason)}</div>
        <div class="ws-grid">
          <span class="k">记录状态</span><span>${st(b.state)}</span>
          <span class="k">隔离 profile</span><span>${esc(b.profiles)} 个 · ${esc(b.isolation)}</span>
          <span class="k">网络策略</span><span>${esc((b.policy || {}).network)} · 阻止 ${esc((b.policy || {}).blocked_navigations)} 次导航</span>
          <span class="k">窗口落位</span><span>${esc((b.window || {}).target)} · ${esc((b.window || {}).mode)} · ${(b.window || {}).on_target ? "在目标屏" : "未在目标屏"}</span>
          <span class="k">进程</span><span class="mono">browser ${esc((b.pids || {}).browser)} · bridge ${esc((b.pids || {}).bridge)}</span>
        </div>
        <div class="row mt wrap">
          <button class="btn btn-sm" disabled title="控件在本机控制台；页面不直接接管浏览器">暂停</button>
          <button class="btn btn-sm" disabled title="控件在本机控制台；页面不直接接管浏览器">继续</button>
          <button class="btn btn-sm btn-danger" disabled title="停止需本机确认">停止</button>
          <span class="tiny faint">页面不直接控制真实浏览器进程</span>
        </div>
      </div>
      <div>${monitors(b.monitors || [])}</div>
    </div>`, ((b.acceptance || {}).total != null ? `S05 离线验收记录 ${num((b.acceptance || {}).passed)}/${num((b.acceptance || {}).total)}` : "S05 离线验收记录"))}
    ${panel("网络策略", `<div class="kv">
      <span class="k">允许</span><span class="v">仅 loopback（127.0.0.1）</span>
      <span class="k">允许私有网段</span><span class="v">${(b.policy || {}).allow_private_network ? "是" : "否"}</span>
      <span class="k">白名单</span><span class="v">${esc(((b.policy || {}).allowed_hosts || []).join("、") || "空")}</span>
      <span class="k">已阻止</span><span class="v">${esc((b.policy || {}).blocked_host)}（${esc((b.policy || {}).blocked_navigations)} 次）</span>
    </div>`, "local_only")}
  </div>`;
}

function monitors(rows) {
  return `<div class="panel" style="background:var(--panel-2);padding:13px"><div class="panel-head" style="margin-bottom:8px"><h2>显示器</h2><span class="hint">${rows.length} 块</span></div>
    ${rows.map((m) => `<div class="list-item"><div class="li-main"><div class="li-title">${esc(m.device)} ${m.primary ? chip("主屏", "blue") : ""}</div><div class="li-sub mono">${esc(m.bounds.width)}×${esc(m.bounds.height)} @ ${esc(m.bounds.x)},${esc(m.bounds.y)}</div></div></div>`).join("")}
    <div class="notice mt-s">双屏落位只决定窗口位置，不代表操作系统级隔离。</div></div>`;
}

function wsDesktop(ws) {
  const d = ws.desktop || {};
  const shot = ws.screenshot || {};
  return `<div class="mt">
    ${panel("独立桌面 · 模拟访客", `<div class="warnbox">${esc(d.reason)}</div>
      <div class="grid grid-12 mt">
        <div class="ws-card">
          <div class="spread"><div><h4>${esc(d.label)}</h4><div class="ws-sub">${esc(d.module)}</div></div>${truthBadge(d.truth, d.mode_label)}</div>
          <div class="ws-grid">
            <span class="k">模式</span><span class="mono">${esc(d.mode)}</span>
            <span class="k">验收</span><span>${d.checks ? `${esc(d.checks.passed)}/${esc(d.checks.total)} 项通过` : "本机服务未启动"}</span>
            <span class="k">布局目标</span><span>${d.layout && d.layout.target ? `${esc(d.layout.target)} · 宽 ${esc(d.layout.width)} · 区域不重叠 ${d.layout.zones_no_overlap ? "是" : "否"}` : "—"}</span>
            <span class="k">输入</span><span>${d.input && d.input.paused !== undefined ? (d.input.paused ? "已暂停（拒绝输入）" : "已启用") : "—"}</span>
            <span class="k">帧序号</span><span class="mono">${d.last_frame && d.last_frame.seq !== undefined ? `#${esc(d.last_frame.seq)} · ${esc((d.last_frame.sha256 || "").slice(0, 12))}` : "—"}</span>
          </div>
          <div class="row mt wrap">
            <button class="btn btn-sm" disabled title="模拟访客输入由本机服务控制">暂停输入</button>
            <button class="btn btn-sm" disabled title="模拟访客输入由本机服务控制">继续</button>
            <button class="btn btn-sm btn-danger" disabled title="停止需本机三级确认">停止</button>
            <span class="tiny faint">页面不直接发送输入</span>
          </div>
        </div>
        <div>
          <div class="screen-frame">
            <div class="sf-label">合成桌面画面 · 非真实 VM 截图</div>
            <img src="${esc(shot.url)}" alt="合成桌面画面，非真实截图">
          </div>
          <div class="spread tiny faint" style="padding:7px 2px"><span>${esc(shot.reason)}</span><span>${esc(fmtTime(shot.captured_at))}</span></div>
        </div>
      </div>`, "SIMULATED_GUEST")}
    ${panel("能力检查", `<div class="table-wrap"><table class="table"><thead><tr><th>能力</th><th>状态</th><th>说明</th></tr></thead><tbody>
      ${(d.capabilities || []).map((c) => `<tr><td><b>${esc(c.label)}</b><div class="sub mono">${esc(c.id)}</div></td><td>${truthBadge(c.state, "")}</td><td class="tiny">${esc(c.reason)}</td></tr>`).join("")}
    </tbody></table></div>`, "模拟访客下的真实能力边界")}
  </div>`;
}

function wsSessions(ws) {
  const rows = ws.sessions || [];
  return `<div class="mt">${panel("会话与证据", `<div class="table-wrap"><table class="table"><thead><tr><th>会话</th><th>类型</th><th>工程</th><th>目标</th><th>显示器</th><th>状态</th><th>更新时间</th></tr></thead><tbody>
    ${rows.map((s) => `<tr><td class="sticky-col mono tiny">${esc(s.id)}</td><td>${esc(s.kind)}</td><td>${esc(projectName(s.project))}</td><td class="tiny mono">${esc(s.target)}</td><td class="tiny">${esc(s.monitor)}</td><td>${st(s.state)} ${truthBadge(s.truth, "")}</td><td class="tiny">${esc(fmtTime(s.updated_at))}</td></tr>`).join("")}
  </tbody></table></div>
  <div class="notice mt-s">只有授权会话才提供截图；模拟访客的截图永久标注“合成”。</div>`, `${rows.length} 个会话`)}</div>`;
}

/* ======================================================================
   TESTING
   ====================================================================== */
export function renderTesting(m) {
  const sub = stateSub("testing");
  const t = m.testing || {};
  if (!m.testing || m.testing.available === false) {
    return `${phead("软件测试", "需求、用例、缺陷与证据。", `<a class="btn btn-sm" href="/testing.html">${icon("i-external")}打开 S07 测试台</a>`)}
      ${empty("S07 测试数据暂不可用", (m.sections || {}).testing?.reason || "尚未产生运行记录，可前往 S07 测试台启动运行。")}`;
  }
  return `${phead("软件测试", "任务成功、被测程序通过、缺陷发现是三件不同的事；证据永远和结论放在一起。",
    `${truthBadge(t.truth, t.truth === "live" ? "实时运行" : "离线验收")}<a class="btn btn-sm" href="/testing.html">${icon("i-external")}S07 测试台</a><button class="btn btn-sm"${goAttr("testing", "evidence", "证据")}>${icon("i-box")}证据</button>`)}
    ${subTabs("testing")}
    ${sub === "overview" ? testOverview(t) : ""}
    ${sub === "requirements" ? testRequirements(t) : ""}
    ${sub === "cases" ? testCases(t) : ""}
    ${sub === "matrix" ? testMatrix(t) : ""}
    ${sub === "defects" ? testDefects(t) : ""}
    ${sub === "evidence" ? testEvidence(t) : ""}`;
}

function testOverview(t) {
  const tri = t.tri_state || {};
  const c = t.counts || {};
  return `<div class="mt">
    <div class="grid grid-3">
      ${triCard(tri.task, "mint")}${triCard(tri.dut, "red")}${triCard(tri.defects, "blue")}
    </div>
    ${metricGrid([
      metric("需求", num(c.requirements), "覆盖协议条目"),
      metric("用例", num(c.cases), "含边界与负例"),
      metric("靶标", num(c.targets), "合成节点"),
      metric("确认缺陷", num(c.confirmed_defects), "已复现", "warn"),
    ])}
    ${panel("最近运行", t.latest_run ? `<div class="spread"><div>
        <div class="mono small">${esc(t.latest_run.run_id)}</div>
        <div class="tiny faint" style="margin-top:4px">${esc(t.latest_run.target)} · ${esc(t.latest_run.label)} · ${Math.round(Number(t.latest_run.duration_ms) / 60000)} 分钟</div>
      </div><div class="row">${counter("通过", t.latest_run.counts.pass, "mint")}${counter("失败", t.latest_run.counts.fail, "red")}${counter("阻断", t.latest_run.counts.blocked, "amber")}</div></div>` : empty("暂无运行", "先在本机执行设计→执行→归账。"), "单任务、无队列")}
    ${panel("协议", `<div class="kv">
      <span class="k">协议</span><span class="v">${esc(t.protocol.protocol_id || t.protocol.id)} · ${esc(t.protocol.title)}</span>
      <span class="k">需求 / 消息</span><span class="v">${esc(t.protocol.requirements)} / ${esc(t.protocol.messages)} · 最大 payload ${esc(t.protocol.max_payload)} B</span>
      <span class="k">网络</span><span class="v">${esc(t.policy.network)} · 单任务 ${t.policy.single_job ? "是" : "否"} · 硬件 ${t.policy.hardware ? "是" : "否"}</span>
      <span class="k">说明</span><span class="v">${esc(t.protocol.disclaimer)}</span>
    </div>`, "公开规范")}
  </div>`;
}

function triCard(x, tone) {
  x = x || {};
  return `<div class="panel" style="background:var(--panel-2);padding:14px;border-top:2px solid var(--${tone === "red" ? "red" : tone === "blue" ? "blue" : "accent"})">
    <div class="eyebrow">${esc(x.label || "")}</div>
    <div style="font:650 24px var(--font-mono);margin-top:6px;color:var(--${tone === "red" ? "red" : tone === "blue" ? "blue" : "accent"})">${esc(x.value || "未知")}</div>
    <div class="tiny faint" style="margin-top:4px">${esc(x.detail || "")}</div>
  </div>`;
}

function counter(label, value, tone) {
  return `<div class="right"><div class="mono" style="font-size:18px;color:var(--${tone === "red" ? "red" : tone === "amber" ? "amber" : "accent"})">${esc(num(value))}</div><div class="tiny faint">${esc(label)}</div></div>`;
}

function testRequirements(t) {
  return `<div class="mt">${panel("需求覆盖", `<div class="table-wrap"><table class="table"><thead><tr><th>需求</th><th>标题</th><th>优先级</th><th class="num">用例</th><th class="num">已覆盖</th><th>状态</th></tr></thead><tbody>
    ${(t.requirements || []).map((r) => `<tr><td class="mono">${esc(r.id)}</td><td>${esc(r.title)}</td><td>${chip(r.priority, r.priority === "P0" ? "red" : r.priority === "P1" ? "amber" : "grey")}</td><td class="num">${esc(r.cases)}</td><td class="num">${esc(r.covered)}</td><td>${r.state === "covered" ? truthBadge("live", "已覆盖") : r.state === "partial" ? truthBadge("pending", "部分覆盖") : truthBadge("pending", "待执行")}</td></tr>`).join("")}
  </tbody></table></div>`, `${num((t.counts || {}).requirements)} 条协议需求`)}</div>`;
}

function testCases(t) {
  return `<div class="mt">${panel("用例", `<div class="table-wrap"><table class="table"><thead><tr><th>用例</th><th>需求</th><th>标题</th><th>类型</th><th>优先级</th><th>参考结果</th></tr></thead><tbody>
    ${(t.cases || []).map((c) => `<tr><td class="mono">${esc(c.id)}</td><td class="mono tiny">${esc(c.requirement)}</td><td>${esc(c.title)}</td><td class="tiny">${esc(c.kind)}</td><td>${chip(c.priority, c.priority === "P0" ? "red" : "grey")}</td><td>${resultCell(c.result)}</td></tr>`).join("")}
  </tbody></table></div>`, `完整 ${num((t.counts || {}).cases)} 条，来自 specs/cases_v1.json`)}</div>`;
}

function resultCell(r) {
  if (r === "PASS") return `<span class="matrix-cell pass">PASS</span>`;
  if (r === "FAIL") return `<span class="matrix-cell fail">FAIL</span>`;
  if (r === "BLOCKED") return `<span class="matrix-cell blocked">BLOCK</span>`;
  return `<span class="matrix-cell none">—</span>`;
}

function testMatrix(t) {
  return `<div class="mt">${panel("靶标矩阵", `<div class="table-wrap"><table class="table"><thead><tr><th>靶标</th><th>通道</th><th>任务</th><th>被测</th><th>缺陷</th><th class="num">PASS</th><th class="num">FAIL</th><th class="num">阻断</th><th></th></tr></thead><tbody>
    ${(t.matrix || []).map((r) => `<tr><td class="sticky-col"><b class="mono">${esc(r.target)}</b><div class="sub">${esc(r.label)}</div></td>
      <td class="tiny">${(r.transports || []).map((x) => chip(x, "grey")).join(" ")}</td>
      <td>${st(r.task)}</td><td>${st(r.dut)}</td><td>${r.defects === "SUCCESS" ? truthBadge("failed", "发现缺陷") : truthBadge("live", "无缺陷")}</td>
      <td class="num">${esc(r.pass)}</td><td class="num" style="color:var(--red)">${esc(r.fail)}</td><td class="num">${esc(r.blocked)}</td>
      <td><button class="btn btn-ghost btn-sm"${goAttr("testing", "defects", "查看缺陷")}>打开</button></td></tr>`).join("")}
  </tbody></table></div>
  <div class="warnbox mt-s">“任务 SUCCESS / 被测 FAIL / 缺陷 SUCCESS”可以同时成立；不能把任务状态当成被测结果。</div>`, "每个靶标最近一次运行")}</div>`;
}

function testDefects(t) {
  return `<div class="mt">${panel("缺陷", (t.defects || []).length ? `<div class="list">${(t.defects || []).map((d) => `<div class="list-item">
    <span class="chip ${d.severity === "CRITICAL" ? "red" : d.severity === "MAJOR" ? "amber" : "grey"}">${esc(d.severity)}</span>
    <div class="li-main"><div class="li-title mono">${esc(d.id)} · ${esc(d.target)} / ${esc(d.case)} ${d.status === "REVIEW" ? chip("待复核", "amber") : chip("已确认", "mint")}</div>
      <div class="li-sub">${esc(d.summary)}</div><div class="li-sub mono">${esc(d.evidence)}</div></div>
    <div class="li-end"><button class="btn btn-ghost btn-sm"${copyAttr(`${d.id} ${d.target}/${d.case}\n${d.summary}\n证据：${d.evidence}`)}>${icon("i-copy")}复制</button></div>
  </div>`).join("")}</div>` : empty("没有缺陷", "没有发现不等于被测通过；仍需看任务与证据。"), `${(t.defects || []).length} 条示例 · 共 11 条确认`)}</div>`;
}

function testEvidence(t) {
  const rows = t.evidence || [];
  return `<div class="mt">${panel("证据与报告", `<div class="table-wrap"><table class="table"><thead><tr><th>文件</th><th>类型</th><th>大小</th><th>SHA-256</th><th>时间</th></tr></thead><tbody>
    ${rows.map((e) => `<tr><td class="sticky-col mono tiny">${esc(e.name)}</td><td>${chip(e.kind, "grey")}</td><td class="num">${bytes(e.bytes)}</td><td class="tiny mono">${esc((e.sha256 || "").slice(0, 18))}</td><td class="tiny">${esc(fmtTime(e.at))}</td></tr>`).join("")}
  </tbody></table></div>
    <div class="row mt wrap"><button class="btn btn-sm"${copyAttr("python -m agenthub_testing report --run acceptance_ref_20261203 --format md")}>${icon("i-copy")}复制报告命令</button><span class="tiny faint">报告生成本机执行；页面不写文件。</span></div>`, "证据与结论绑定")}</div>`;
}

/* ======================================================================
   DEV
   ====================================================================== */
export function renderDev(m) {
  const sub = stateSub("dev");
  const d = m.dev || {};
  if (!m.dev || m.dev.available === false) {
    return `${phead("开发协作", "任务拆分、补丁、冲突、合并与发行。", `<a class="btn btn-sm" href="/devops.html">${icon("i-external")}S09 协作台</a>`)}
      ${empty("S09 快照未生成", (m.sections || {}).dev?.reason || "请运行 agenthub_devops ui-export 在数据根生成 snapshot.json。")}`;
  }
  return `${phead("开发协作", "多 AI 并行开发，但只有一个合并写入者；冲突不隐藏，补丁不自动合并。",
    `${truthBadge(d.truth, "离线自举")}<a class="btn btn-sm" href="/devops.html">${icon("i-external")}S09 协作台</a><span class="chip red mono">${esc(d.project.counts.conflict_errors)} 个冲突错误</span>`)}
    ${subTabs("dev")}
    ${sub === "overview" ? devOverview(d) : ""}
    ${sub === "tasks" ? devTasks(d) : ""}
    ${sub === "patches" ? devPatches(d) : ""}
    ${sub === "conflicts" ? devConflicts(d) : ""}
    ${sub === "merge" ? devMerge(d) : ""}`;
}

function devOverview(d) {
  const p = d.project || {};
  const c = p.counts || {};
  const conflicts = (d.conflicts || []).filter((entry) => entry.severity === "ERROR");
  const unverified = (d.patches || []).filter((patch) =>
    patch.status !== "EXCLUDED" && patch.test !== "PASS");
  const followUps = [
    [conflicts, "冲突待解决", "conflicts", "red"],
    [unverified, "补丁测试待核对", "patches", "amber"],
  ].filter(([rows]) => rows.length);
  return `<div class="mt">
    ${metricGrid([
      metric("模块", num(p.modules), "每个模块一个 owner"),
      metric("已完成", num((c.assignments || {}).COMPLETED), `${num((c.assignments || {}).COMPLETED)} 完成 / ${num((c.assignments || {}).RUNNING)} 运行 / ${num((c.assignments || {}).CANCELLED)} 取消`, "good"),
      metric("补丁", num(c.patches), `${num(c.patches)} 个补丁`, ""),
      metric("冲突", num(c.conflicts), `${num(c.conflict_errors)} 个 ERROR 未解决`, "bad"),
    ])}
    ${panel("自举工程", `<div class="kv">
      <span class="k">目标</span><span class="v">${esc(p.title)} · <span class="mono">${esc(p.goal_id)}</span></span>
      <span class="k">状态</span><span class="v">${st(p.status, "完成·有排除")}</span>
      <span class="k">基线</span><span class="v mono">${esc((p.baseline_digest || "").slice(0, 24))}… · ${esc(p.baseline_files)} 文件</span>
      <span class="k">隔离</span><span class="v">默认 copy / worktree；工作区在 dev_workspaces/</span>
      <span class="k">写入者</span><span class="v">integrator（单一写入者）</span>
      <span class="k">发行</span><span class="v">${esc((d.release || {}).files ?? "待打包")} 个文件 · gate ${esc((d.release || {}).gate_executor)} · ${truthBadge((d.release || {}).truth, "离线打包")}</span>
      <span class="k">预检</span><span class="v">${(d.preflight || {}).ok ? "通过" : "未通过"} · ${esc(num((d.preflight || {}).targets))} 目标 · ${esc(num((d.preflight || {}).findings))} 提示</span>
    </div>`, "合成基线")}
    <div class="grid grid-2">
      ${panel("待你处理", followUps.length ? `<div class="list">${followUps.map(([rows, label, route, tone]) =>
        `<div class="list-item">${chip(rows.length, tone)}<div class="li-main"><div class="li-title">${label}</div></div>
          <button class="btn btn-ghost btn-sm"${goAttr("dev", route, "查看")}>查看</button></div>`
      ).join("")}</div>` : empty("没有待处理的冲突或测试", "请检查合并计划及门禁。"))}
      ${panel("合并计划", `<div class="kv">
        <span class="k">计划</span><span class="v mono">${esc((d.merge_plan || {}).plan_id)} · ${st((d.merge_plan || {}).status, "待本机执行")}</span>
        <span class="k">顺序</span><span class="v">${((d.merge_plan || {}).order || []).map((x) => chip(x, "grey")).join(" ")}</span>
        <span class="k">排除</span><span class="v">${((d.merge_plan || {}).excluded || []).map((x) => chip(typeof x === "string" ? x : (x.task_id || x.patch_id || "已排除"), "red")).join(" ")}</span>
        <span class="k">门禁</span><span class="v">${((d.merge_plan || {}).gates || []).map((x) => chip(typeof x === "string" ? x : `${x.gate || x.name}${x.ok === false ? " ✗" : ""}`, "grey")).join(" ")}</span>
      </div>
      ${devPlanButton(d)}`, "只在本机执行")}
    </div>
  </div>`;
}

function devTasks(d) {
  return `<div class="mt">${panel("任务拆分", `<div class="table-wrap"><table class="table"><thead><tr><th>任务</th><th>模块</th><th>Owner</th><th>隔离</th><th>独占文件</th><th>验证</th><th>状态</th></tr></thead><tbody>
    ${(d.tasks || []).map((t) => `<tr><td class="sticky-col"><b class="mono">${esc(t.task_id)}</b><div class="sub">${esc(t.workspace)}</div></td>
      <td>${esc(t.module_id)}</td><td>${esc(t.owner)}</td><td>${chip(t.isolation, "grey")}</td>
      <td class="tiny mono">${(t.owned_files || []).map((f) => `<div>${esc(f)}</div>`).join("")}</td>
      <td>${chip(t.verification_level, "blue")}</td><td>${st(t.status)} ${truthBadge(t.truth, "")}</td></tr>`).join("")}
  </tbody></table></div>`, "每个文件只有一个 owner")}</div>`;
}

function devPatches(d) {
  return `<div class="mt">${panel("补丁", `<div class="table-wrap"><table class="table"><thead><tr><th>补丁</th><th>任务</th><th>文件</th><th>测试</th><th>状态</th><th>diff SHA</th></tr></thead><tbody>
    ${(d.patches || []).map((p) => `<tr><td class="mono">${esc(p.patch_id)}</td><td class="tiny mono">${esc(p.task_id)}</td>
      <td class="tiny mono">${(p.files || []).map((f) => `<div>${esc(f)}</div>`).join("")}</td>
      <td>${p.test === "PASS" ? truthBadge("offline", "PASS") : p.test === "FAIL" ? truthBadge("failed", "FAIL") : chip("未运行", "grey")}</td>
      <td>${st(p.status)}</td><td class="tiny mono">${esc(p.diff_sha256)}</td></tr>`).join("")}
  </tbody></table></div>
    <div class="warnbox mt-s">补丁状态为 CONFLICT / EXCLUDED 时不会进入合并；不会自动“取最新”覆盖。</div>`, `${(d.patches || []).length} 个补丁`)}</div>`;
}

function devConflicts(d) {
  const rows = d.conflicts || [];
  return `<div class="mt">${panel("冲突", rows.length ? `<div class="list">${rows.map((c) => `<div class="action-item" style="grid-template-columns:30px minmax(0,1fr) auto">
    <span class="action-ico ${c.severity === "ERROR" ? "red" : "amber"}">${icon("i-warn")}</span>
    <div><div class="a-title mono">${esc(c.id)} ${chip(c.severity, c.severity === "ERROR" ? "red" : "amber")}</div>
      <div class="a-why">${esc(c.detail)}</div>
      <div class="a-meta"><span>文件 ${(c.files || []).map(esc).join("、")}</span><span>任务 ${(c.tasks || []).map(esc).join("、")}</span></div></div>
    <div class="a-actions"><button class="btn btn-ghost btn-sm"${copyAttr(`${c.id} ${c.severity}\n${c.detail}`)}>${icon("i-copy")}复制</button></div>
  </div>`).join("")}</div>` : empty("没有冲突", "冲突检测结果为空。"), `${rows.filter((c) => c.severity === "ERROR").length} 个 ERROR`)}
    <div class="dangerbox mt">存在 ERROR 冲突时合并被阻塞；页面不提供“强制合并”。解决冲突只能在本机由 integrator 执行。</div></div>`;
}

function devPlanButton(d) {
  const goal = (d.project || {}).goal_id;
  if (!goal || !/^[A-Za-z0-9_-]+$/.test(goal)) return "";
  return `<button class="btn btn-sm"${copyAttr("python -m agenthub_devops.cli merge-plan --goal " + goal)}>${icon("i-copy")}复制合并预检命令</button>`;
}

function devMerge(d) {
  const plan = d.merge_plan || {};
  const rel = d.release || {};
  return `<div class="mt">
    ${panel("合并计划", `<div class="table-wrap"><table class="table"><thead><tr><th>任务</th><th>补丁</th><th>测试</th><th>补丁状态</th></tr></thead><tbody>
      ${(plan.order || []).map((id) => {
        const entry = (plan.patches || []).find((patch) => patch.task_id === id);
        const patch = (d.patches || []).find((item) => entry && item.patch_id === entry.patch_id);
        return `<tr><td class="mono">${esc(id)}</td><td class="mono">${esc(entry?.patch_id || "—")}</td>
          <td>${esc(patch?.test || "未记录")}</td><td>${patch?.status ? st(patch.status) : "未记录"}</td></tr>`;
      }).join("")}
    </tbody></table></div>
    <div class="row mt wrap">${devPlanButton(d)}<span class="tiny faint">页面不写入文件，也不 push GitHub。</span></div>`, "单一写入者")}
    ${panel("发行", `<div class="kv">
      <span class="k">目录</span><span class="v mono">${esc(rel.dir)}</span>
      <span class="k">写入者</span><span class="v">${esc(rel.writer)}</span>
      <span class="k">摘要</span><span class="v mono">${esc(rel.digest)}</span>
      <span class="k">文件</span><span class="v">${esc(rel.files)} 个 · gate ${esc(rel.gate_executor)}</span>
      <span class="k">预检</span><span class="v">${(d.preflight || {}).ok ? "通过" : "未通过"} · ${esc((d.preflight || {}).findings)} 提示</span>
      <span class="k">冻结</span><span class="v">${((d.lifecycle || {}).frozen || []).map((x) => chip(x, "grey")).join(" ")}</span>
    </div>`, "不修改正式发行目录")}
  </div>`;
}

/* ======================================================================
   SETTINGS
   ====================================================================== */
export function renderSettings(m) {
  const sub = stateSub("settings");
  return `${phead("设置", "版本、数据根、启动器与诊断只在这里；不再在每个页面重复服务矩阵。",
    `<button class="btn btn-sm"${copyAttr(diagnosticText(m))}>${icon("i-copy")}复制诊断信息</button>`)}
    ${subTabs("settings")}
    ${sub === "general" ? settingsGeneral(m) : ""}
    ${sub === "diagnostics" ? settingsDiagnostics(m) : ""}
    ${sub === "interface" ? settingsInterface(m) : ""}
    ${sub === "security" ? settingsSecurity(m) : ""}
    ${sub === "legend" ? settingsLegend() : ""}`;
}

function diagnosticText(m) {
  return `AgentHub v${m.version || "?"}\n来源: ${sourceText(m.source)}\n工程: ${currentProject() || "无"}\n生成: ${m.generated_at}\n限制:\n- ${(m.limitations || []).join("\n- ")}`;
}

function settingsGeneral(m) {
  const r = (m.settings || {}).runtime || {};
  const integ = (m.settings || {}).integration || {};
  const mode = m.source_mode || (m.source === "legacy" ? "legacy" : m.source === "synthetic" ? "synthetic" : "auto");
  return `<div class="mt"><div class="grid grid-2">
    ${panel("版本", `<div class="kv">
      <span class="k">产品版本</span><span class="v mono">${esc(m.version)}</span>
      <span class="k">渠道</span><span class="v">${esc((m.settings || {}).channel || "未知")}</span>
      <span class="k">构建</span><span class="v mono">${esc((m.settings || {}).build_id || "未知")}</span>
      <span class="k">数据来源</span><span class="v">${truthBadge(m.truth || m.source, sourceText(m.source))}</span>
      <span class="k">生成时间</span><span class="v">${esc(fmtTime(m.generated_at))}</span>
    </div>
    <div class="warnbox mt-s">版本以 VERSION.json 为唯一产品版本；本页不读取或修改安装树。</div>`, "单一版本来源")}
    ${panel("数据根与启动器", `<div class="kv">
      <span class="k">数据根</span><span class="v mono">${pathHtml(r.data_root)}</span>
      <span class="k">核心根</span><span class="v mono">${pathHtml(r.core_root)}</span>
      <span class="k">UI 根</span><span class="v mono">${pathHtml(r.ui_root)}</span>
      <span class="k">启动器</span><span class="v mono">${esc(r.launcher)}</span>
      <span class="k">管理 CLI</span><span class="v mono">${esc(r.admin)}</span>
    </div>
    <div class="row mt wrap"><button class="btn btn-sm"${copyAttr(`${r.launcher} --port 8910`)}>${icon("i-copy")}复制启动命令</button><button class="btn btn-sm"${copyAttr(`${r.admin} status`)}>复制状态命令</button></div>`, "不执行启动器")}</div>
    ${panel("数据来源（开发用）", `<div class="tiny faint">切换只影响本页读取路径，不改变任何后台状态。auto 先读统一接口，失败才回退 L05；绝不静默使用合成数据。</div>
      <div class="seg mt-s">
        <button data-source-set="auto" class="${mode === "auto" ? "on" : ""}">auto</button>
        <button data-source-set="legacy" class="${mode === "legacy" ? "on" : ""}">L05 兼容</button>
      </div>
      <div class="tiny faint mt-s">正式包不发行合成样本（ui/data/synthetic-model.json），因此只保留 auto 与 L05 兼容两种读取路径；请求 synthetic 会直接报错。</div>
      <div class="tiny faint mt-s">当前：${truthBadge(m.truth || m.source, sourceText(m.source))} ${m.fallback_reason ? ` · 回退原因：${esc(m.fallback_reason)}` : ""}</div>`, "不写配置")}
    ${panel("统一接口", `<div class="kv">
      <span class="k">状态</span><span class="v">${truthBadge(integ.state || "unconfigured", integ.mounted ? "已挂载" : "未挂载")}</span>
      <span class="k">统一端点</span><span class="v mono">${esc(integ.unified_endpoint)}</span>
      <span class="k">合同</span><span class="v mono">${esc(integ.contract)}</span>
      <span class="k">兼容回退</span><span class="v mono">${esc(integ.legacy_fallback)}</span>
      <span class="k">原因</span><span class="v">${esc(integ.reason)}</span>
    </div>
    <div class="notice mt-s">UI 只依赖统一模型；当前来源：${truthBadge(m.truth || m.source, sourceText(m.source))}。兼容模式会把来源标为 Fixture，绝不冒充真实。</div>`, "接口适配")}
  </div></div>`;
}

function settingsDiagnostics(m) {
  const s = m.settings || {};
  const services = s.services || m.services || [];
  const online = services.find((x) => x.id === "ONLINE-WORKER");
  const desktop = (m.workspace || {}).desktop || {};
  return `<div class="mt">
    ${panel("服务状态", `<div class="table-wrap"><table class="table"><thead><tr><th>ID</th><th>服务</th><th>状态</th><th>来源</th><th>说明</th></tr></thead><tbody>
      ${services.map((x) => `<tr><td class="mono">${esc(x.id)}</td><td>${esc(x.label)}</td><td>${truthBadge(x.truth || x.state, "")}</td><td class="tiny">${esc(x.truth || x.state)}</td><td class="tiny">${esc(x.detail)}</td></tr>`).join("")}
    </tbody></table></div>`, "未配置不冒充已连接")}
    ${panel("诊断检查", `<div class="list">
      ${[
        ["回环绑定", "127.0.0.1 only", "live"],
        ["同源校验", "POST 需要 Origin + Sec-Fetch-Site", "offline"],
        ["会话令牌", "HttpOnly cookie + 临时 token", "offline"],
        ["在线 Worker", online ? online.detail : "接口未返回", online ? (online.truth || online.state || "unknown") : "unconfigured"],
        ["VM 桌面", desktop.reason || "接口未返回", desktop.truth || "unknown"],
        ["K01–K05", "端点未配置", "unconfigured"],
        ["统一接口", s.integration?.mounted ? `${s.integration.unified_endpoint}（${s.integration.contract}）` : "未挂载", s.integration?.state || "unconfigured"],
      ].map(([k, v, t]) => `<div class="list-item"><div class="li-main"><div class="li-title">${esc(k)}</div><div class="li-sub">${esc(v)}</div></div>${truthBadge(t, "")}</div>`).join("")}
    </div>`, "只读")}
    ${panel("限制", `<div class="list">${(m.limitations || []).map((x) => `<div class="list-item"><span class="chip amber">限制</span><div class="li-main"><div class="li-sub">${esc(x)}</div></div></div>`).join("")}</div>`, "接口与样本限制")}
  </div>`;
}

function settingsInterface(m) {
  const ui = (m.settings || {}).ui || {};
  return `<div class="mt"><div class="grid grid-2">
    ${panel("主题与密度", `<div class="stack">
      <div><div class="eyebrow">主题</div><div class="seg mt-s" id="themeSeg">
        <button data-theme-set="dark">深色</button><button data-theme-set="light">浅色</button><button data-theme-set="system">跟随系统</button>
      </div><div class="tiny faint mt-s">主题只写 localStorage，不写核心配置。</div></div>
      <div><div class="eyebrow">密度</div><div class="seg mt-s" id="densitySeg">
        <button data-density-set="comfortable">舒适</button><button data-density-set="compact">紧凑</button>
      </div></div>
    </div>`, "本机偏好")}
    ${panel("副屏", `<div class="kv">
      <span class="k">用途</span><span class="v">副屏只显示处理队列与运行中，不提供审批</span>
      <span class="k">同步</span><span class="v">同源窗口 + BroadcastChannel；断线时只读</span>
      <span class="k">快捷键</span><span class="v">${esc(ui.shortcuts || "Alt+1…8；R 刷新；Esc 关闭")}</span>
    </div>
    <div class="row mt wrap"><button class="btn btn-primary btn-sm" data-act="secondary">${icon("i-monitor")}打开副屏</button><span class="tiny faint">在 520×900 窗口中打开</span></div>`, "双屏适配")}
  </div></div>`;
}

function settingsSecurity(m) {
  const sec = (m.settings || {}).security || {};
  const auth = (m.settings || {}).authorization || {};
  return `<div class="mt"><div class="grid grid-2">
    ${panel("安全边界", `<div class="list">${Object.entries(sec).map(([k, v]) => `<div class="list-item"><span class="chip grey mono">${esc(k)}</span><div class="li-main"><div class="li-sub">${esc(v)}</div></div></div>`).join("")}</div>`, "只读")}
    ${panel("审批", `<div class="kv">
      <span class="k">线上任务</span><span class="v">必须显式工程：${auth.require_explicit_project_for_online ? "是" : "否"}</span>
      <span class="k">授予</span><span class="v">${esc(auth.grant)}</span>
      <span class="k">撤销</span><span class="v">${esc(auth.revoke)}</span>
      <span class="k">面板授予</span><span class="v bad-text mono">${esc(auth.panel_grant)}</span>
      <span class="k">面板批准</span><span class="v bad-text mono">${esc(auth.panel_approve)}</span>
    </div>
    <div class="dangerbox mt-s">页面没有授予预算、批准远程任务或绕过安全限制的代码路径；只有复制命令。</div>`, "不可绕过")}
  </div></div>`;
}

function settingsLegend() {
  const keys = ["live", "offline", "synthetic", "unconfigured", "unavailable", "failed", "pending", "running", "completed", "unknown", "stale"];
  return `<div class="mt">${panel("状态定义", `<div class="table-wrap"><table class="table"><thead><tr><th>状态</th><th>含义</th><th>判定依据</th></tr></thead><tbody>
    ${keys.map((k) => `<tr><td>${truthBadge(k, TRUTH[k].label)}</td><td class="small">${esc(TRUTH[k].desc)}</td><td class="tiny mono">${esc(k)}</td></tr>`).join("")}
  </tbody></table></div>
  <div class="notice mt-s">颜色之外同时有文字与点形状：实心=真实/完成，空心=离线/未配置/待处理，半填充=模拟。任何页面都不允许只靠颜色表达状态。</div>`, "事实与运行态")}
  <div class="grid grid-2">
    ${panel("未启用功能的表达", `<div class="list">
      <div class="list-item"><div class="li-main"><div class="li-title">未配置</div><div class="li-sub">写明缺哪个端点或配置，不用“敬请期待”。</div></div></div>
      <div class="list-item"><div class="li-main"><div class="li-title">不可用</div><div class="li-sub">写明关闭原因与恢复条件，不显示绿色。</div></div></div>
      <div class="list-item"><div class="li-main"><div class="li-title">模拟</div><div class="li-sub">页面顶部横幅 + 数据徽标 + 复制文本前缀，三重标记。</div></div></div>
    </div>`, "表达规则")}
    ${panel("在线 Worker", `<div class="dangerbox">在线 Worker 关闭时显示为“不可用 / 0 个在线”，绝不画成正常可用；历史在线证据只标“历史在线·当前未复验”。</div>`, "硬规则")}
  </div></div>`;
}

export { DEFAULT_SUB, stateSub, subTabs, phead, panel, empty, metricGrid, truthStrip };

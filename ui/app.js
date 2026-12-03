/* AgentHub L05 — unified workspace UI.
   Renders only from the L05 JSON contract; never invents a status. */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const LS_MODE = "agenthub.l05.mode";
  const LS_PROJECT = "agenthub.l05.project";
  const VIEW_LABELS = {
    home: "首页", ai: "AI 管理", tasks: "任务中心", workspace: "工作空间",
    cost: "成本中心", files: "文件权限", history: "历史与记忆", settings: "设置",
  };
  const STATUS_LABEL = {
    COMPLETED: "完成", RUNNING: "运行中", PENDING: "待执行", READY: "可执行",
    FAILED: "失败", UNCERTAIN: "待核对", BLOCKED_BY_DEP: "被阻塞",
    CANCELLED: "已取消", OK: "正常", UNKNOWN: "UNKNOWN",
    connected: "已连接", connected_unverified: "已连接·未验证", installed_only: "仅安装",
    unavailable: "不可用", blocked: "已阻塞", experimental: "实验性",
    paused: "已暂停", stopped: "已停止", live: "实时", partial: "部分可用",
    fixture: "Fixture", observed: "已观测", estimated: "估算", known_zero_local: "本地 0 成本",
    unconfigured: "未接入", unreachable: "不可达", error: "错误", rejected: "拒绝",
    ready_manual: "已捆绑·待手动", ready_mcp: "已捆绑·实验性",
  };

  const app = {
    mode: (() => {
      const urlMode = new URLSearchParams(location.search).get("mode");
      return urlMode === "fixture" || urlMode === "live" ? urlMode : (localStorage.getItem(LS_MODE) || "live");
    })(),
    view: "home",
    project: "",
    boot: null,
    data: null,
    plan: null,
    taskFilter: "all",
    busy: false,
  };

  const esc = (value) => String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const isNum = (v) => typeof v === "number" && Number.isFinite(v);
  const num = (v) => isNum(v) ? v.toLocaleString("zh-CN") : (v == null || v === "" ? "UNKNOWN" : esc(v));
  const pct = (v) => isNum(v) ? v + "%" : "UNKNOWN";
  const label = (v) => STATUS_LABEL[v] || v || "UNKNOWN";
  const cls = (v) => String(v || "unknown").toLowerCase().replace(/_/g, "-");

  function status(v, text) {
    return `<span class="status ${cls(v)}"><i class="dot"></i>${esc(text || label(v))}</span>`;
  }
  function chip(text, tone = "", title = "") {
    return `<span class="chip ${tone}"${title ? ` title="${esc(title)}"` : ""}>${esc(text)}</span>`;
  }
  function stateDot(v) { return `<i class="state-dot ${cls(v)}"></i>`; }

  async function api(path, options = {}) {
    const params = new URLSearchParams();
    if (app.mode === "fixture") params.set("mode", "fixture");
    if (options.project) params.set("project", options.project);
    const qs = params.toString();
    const url = path + (qs ? (path.includes("?") ? "&" : "?") + qs : "");
    const init = { method: options.method || "GET", headers: {}, credentials: "same-origin" };
    if (app.boot && app.boot.security && app.boot.security.state_token) {
      init.headers["X-L05-Token"] = app.boot.security.state_token;
    }
    if (options.body) {
      init.method = "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.body);
    }
    const res = await fetch(url, init);
    let doc = null;
    try { doc = await res.json(); } catch (e) { doc = { ok: false, error: "响应不是 JSON" }; }
    if (!res.ok || !doc.ok) {
      const err = new Error(doc.error || ("HTTP " + res.status));
      err.code = doc.code || "HTTP_" + res.status;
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

  function openModal(title, body, foot = "") {
    $("#modalTitle").textContent = title;
    $("#modalBody").innerHTML = body;
    $("#modalFoot").innerHTML = foot;
    const dlg = $("#modal");
    if (!dlg.open) dlg.showModal();
  }

  function setBanner(data) {
    const el = $("#banner");
    if (app.mode === "fixture") {
      el.className = "banner fixture";
      el.innerHTML = "<b>FIXTURE 演示模式</b> — 本页全部为合成数据，仅用于验证界面与契约；真实状态请切到 LIVE。";
      el.hidden = false;
      return;
    }
    if (!data) { el.hidden = true; return; }
    if (data.data_state === "unavailable") {
      el.className = "banner unavailable";
      el.textContent = "当前没有可用数据：" + ((data.limitations || [])[0] || "核心未返回内容");
      el.hidden = false;
      return;
    }
    if (data.data_state === "partial") {
      el.className = "banner partial";
      el.innerHTML = "LIVE · 部分能力只读或未接入 — " + esc((data.limitations || [])[0] || "见页面标注");
      el.hidden = false;
      return;
    }
    el.hidden = true;
  }

  // ------------------------------------------------------------------
  // shell
  // ------------------------------------------------------------------
  function applyShell() {
    $("#railMode").textContent = app.mode === "fixture" ? "FIXTURE" : "LIVE";
    $("#railMode").className = "rail-mode " + (app.mode === "fixture" ? "fixture" : "");
    $$(".mode-switch button").forEach((b) => b.classList.toggle("on", b.dataset.mode === app.mode));
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === app.view));
    $("#crumbView").textContent = VIEW_LABELS[app.view] || app.view;
    document.title = "AgentHub L05 · " + (VIEW_LABELS[app.view] || app.view);
  }

  function fillProjects() {
    const sel = $("#projectSelect");
    const projects = (app.boot && app.boot.projects) || [];
    sel.innerHTML = projects.length
      ? projects.map((p) => {
          const name = p.display_name || p.name || p.path;
          const c = p.counts || {};
          const tail = c.total ? ` · ${c.completed || 0}/${c.total}` : "";
          return `<option value="${esc(p.path)}">${esc(name)}${esc(tail)}</option>`;
        }).join("")
      : `<option value="">（无项目）</option>`;
    if (app.project && projects.some((p) => p.path === app.project)) sel.value = app.project;
    else if (projects[0]) app.project = projects[0].path;
  }

  function syncClock() {
    const d = new Date();
    $("#clock").textContent = d.toTimeString().slice(0, 8);
  }

  // ------------------------------------------------------------------
  // home
  // ------------------------------------------------------------------
  function renderHome(d) {
    const s = d.summary || {};
    const b = d.blocks || {};
    const stats = (b.stats || []).map((x) => {
      const tone = x.id === "failed" && isNum(x.value) && x.value > 0 ? "bad"
        : (x.id === "running" && isNum(x.value) && x.value > 0 ? "good" : "");
      return `<div class="stat ${tone}">
        <div class="label">${esc(x.label)}</div>
        <div class="value">${esc(num(x.value))}${x.suffix ? `<span class="suffix">${esc(x.suffix)}</span>` : ""}</div>
        <div class="hint">${esc(x.hint || "")}</div>
      </div>`;
    }).join("");

    const pipes = (b.pipeline || []).map((p) => {
      const detail = p.detail && typeof p.detail === "object"
        ? Object.entries(p.detail).map(([k, v]) => `${k} ${v}`).join(" · ")
        : (p.detail || "");
      return `<div class="pipe">
        <div class="k">${esc(p.label)}</div>
        <div class="v">${stateDot(p.state)}${esc(label(p.state))}</div>
        <div class="d">${esc(detail)}</div>
      </div>`;
    }).join("");

    const alerts = (b.alerts || []).length
      ? b.alerts.map((a) => `
        <div class="task-row" style="grid-template-columns:78px minmax(0,1fr) 88px">
          <div class="sid">${esc(a.step_id)}</div>
          <div><div class="title">${esc(a.title)}</div><div class="reason bad">${esc(a.reason_code)} · ${esc(a.reason)}</div></div>
          <div class="right"><button class="btn btn-sm" data-act="go-tasks" data-project="${esc(a.project || s.project)}">处理</button></div>
        </div>`).join("")
      : `<div class="empty">没有待处理失败或 UNCERTAIN。</div>`;

    const artifacts = (b.artifacts || []).length
      ? b.artifacts.map((a) => `
        <div class="spread" style="padding:8px 0;border-bottom:1px solid var(--line-soft)">
          <div style="min-width:0">
            <div class="code">${esc(a.path)}</div>
            <div class="tiny faint">${esc(a.step_id || "")} · ${isNum(a.bytes) ? num(a.bytes) + " B" : "UNKNOWN"} · ${esc((a.sha256 || "UNKNOWN").slice(0, 16))}</div>
          </div>
          ${chip(a.verified ? "SHA 已校验" : (a.missing ? "缺失" : "未校验"), a.verified ? "mint" : "red")}
        </div>`).join("")
      : `<div class="empty">当前项目暂无产物。${app.mode === "live" ? "先执行一个 Local 计划即可生成。" : ""}</div>`;

    const projects = (b.projects || []).map((p) => {
      const c = p.counts || {};
      const active = p.path === s.project;
      return `<div class="spread" style="padding:10px 0;border-bottom:1px solid var(--line-soft)">
        <div style="min-width:0">
          <div class="row" style="gap:8px"><b style="font-size:12.5px">${esc(p.name || p.path)}</b>${active ? chip("当前", "mint") : ""}</div>
          <div class="tiny muted" style="margin-top:2px">${esc((p.goal || "").slice(0, 60))}</div>
        </div>
        <div class="right tiny mono faint">${esc(c.completed || 0)}/${esc(c.total || 0)} · 失败 ${esc(c.failed || 0)}</div>
      </div>`;
    }).join("");

    const next = b.next || {};
    const nextHtml = next.step_id
      ? `<div class="row"><span class="chip blue">${esc(next.step_id)}</span><b style="font-size:13px">${esc(next.title)}</b></div>
         <div class="tiny muted" style="margin-top:6px">执行者 ${esc(next.agent)} · 项目 ${esc(next.project)}</div>`
      : `<div class="empty">${esc(next.reason || "没有待执行步骤。")}</div>`;

    return `
      <section class="hero">
        <div class="hero-inner">
          <div class="hero-label">
            <div>
              <div class="eyebrow">一句话目标 · ONE-SENTENCE GOAL</div>
              <h2 style="margin:6px 0 0;font-size:20px;letter-spacing:-.2px">今天要交付什么？</h2>
            </div>
            <div class="row">${chip(app.mode === "fixture" ? "FIXTURE 合成" : "LIVE 真实数据", app.mode === "fixture" ? "amber" : "mint")}
              ${chip("127.0.0.1", "grey")}</div>
          </div>
          <textarea class="goal-input" id="goalText" placeholder="例如：实现计算器 calc.py（add/sub/mul/div/clamp），只用标准库，不联网">${esc(app.mode === "fixture" ? "三个客户端协作完成支付对账工具，要求可复现、可审查、成本可见" : "")}</textarea>
          <div class="hero-actions">
            <div class="seg" id="execMode">
              <button type="button" data-emode="fast">快速</button>
              <button type="button" data-emode="balanced" class="on">平衡</button>
              <button type="button" data-emode="deep">深度</button>
            </div>
            <button class="btn btn-primary" data-act="plan">生成计划 →</button>
            <button class="btn" data-act="plan-local">本地试跑</button>
            <button class="btn" data-act="execute" data-project="${esc(s.project || "")}" ${s.project ? "" : "disabled title=\"先选择或创建项目\""}>执行当前项目</button>
            <div class="grow"></div>
            <span class="tiny faint">Local 模板仅内置 calc 示例；在线执行需授权与验证</span>
          </div>
          ${app.plan ? renderPlanPreview(app.plan) : ""}
        </div>
      </section>

      <div class="stat-strip">${stats}</div>
      <div class="pipe-grid" style="margin-top:16px">${pipes}</div>

      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>当前任务</h3><span class="hint">权威来源 state.json</span></div>
          <div class="spread" style="align-items:flex-start">
            <div style="min-width:0">
              <div class="eyebrow">GOAL</div>
              <div style="font-size:14px;margin-top:5px">${esc(s.goal || "未设置目标")}</div>
              <div class="tiny faint" style="margin-top:4px">${esc(s.display_name || "未选择项目")} · ${esc(s.project || "")}</div>
            </div>
            <div class="right"><div class="mono" style="font-size:24px">${pct(s.percent)}</div><div class="tiny faint">完成度</div></div>
          </div>
          <div class="bar" style="margin:13px 0 15px"><i style="width:${Math.max(0, Math.min(100, Number(s.percent) || 0))}%"></i></div>
          <div class="eyebrow" style="margin-bottom:8px">NEXT STEP</div>
          ${nextHtml}
          <div class="row" style="margin-top:14px;flex-wrap:wrap">
            <button class="btn btn-sm" data-act="control" data-control="pause" data-project="${esc(s.project)}" ${Number(s.running) > 0 ? "" : "disabled"}>暂停</button>
            <button class="btn btn-sm" data-act="control" data-control="resume" data-project="${esc(s.project)}" ${Number(s.running) > 0 ? "" : "disabled"}>继续</button>
            <button class="btn btn-sm btn-danger" data-act="control" data-control="stop" data-project="${esc(s.project)}" ${Number(s.running) > 0 ? "" : "disabled"}>停止</button>
            <button class="btn btn-sm" data-act="go-tasks" data-project="${esc(s.project)}">打开任务中心</button>
          </div>
        </div>

        <div class="panel">
          <div class="panel-head"><h3>需要关注</h3><span class="hint">失败原因与人工接管</span></div>
          <div>${alerts}</div>
          <div class="notice" style="margin-top:12px">失败步骤不会自动“重试成功”。人工接管只对 UNCERTAIN 开放，其他失败需要修复后重跑。</div>
        </div>
      </div>

      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>最近产物</h3><span class="hint">存在性与 SHA-256 绑定</span></div>
          ${artifacts}
        </div>
        <div class="panel">
          <div class="panel-head"><h3>项目</h3><span class="hint">${esc((b.projects || []).length)} 个</span></div>
          ${projects || `<div class="empty">还没有项目</div>`}
        </div>
      </div>
    `;
  }

  function renderPlanPreview(plan) {
    const steps = (plan.steps || []).map((s) => `
      <div class="task-row" style="grid-template-columns:78px minmax(0,1fr) 120px 84px">
        <div class="sid">${esc(s.step_id)}</div>
        <div><div class="title">${esc(s.title)}</div></div>
        <div>${chip(s.agent || "UNKNOWN", s.agent === "local" ? "mint" : "blue")}</div>
        <div>${status(s.status || "PENDING")}</div>
      </div>`).join("");
    return `<div class="panel" style="margin-top:15px;border-color:rgba(79,227,176,.28)">
      <div class="panel-head"><h3>计划草案</h3><span class="hint">${esc(plan.route_label || plan.route || "")}</span></div>
      <div class="row" style="margin-bottom:8px">${chip(plan.project || "", "grey")}${plan.local ? chip("纯 Local", "mint") : chip("需要在线客户端", "amber")}</div>
      ${steps}
      ${plan.warning ? `<div class="warnbox" style="margin-top:10px">${esc(plan.warning)}</div>` : ""}
      ${plan.note ? `<div class="tiny faint" style="margin-top:8px">${esc(plan.note)}</div>` : ""}
      <div class="row" style="margin-top:12px">
        <button class="btn btn-primary" data-act="execute" data-project="${esc(plan.project)}">确认并执行</button>
        <button class="btn" data-act="clear-plan">收起</button>
      </div>
    </div>`;
  }

  // ------------------------------------------------------------------
  // AI
  // ------------------------------------------------------------------
  function renderAI(d) {
    const b = d.blocks || {};
    const s = d.summary || {};
    const tiles = [
      ["客户端", s.total, ""], ["已连接", s.connected, "mint"],
      ["在线已验证", s.verified_online, "blue"], ["阻塞/不可用", s.blocked, s.blocked ? "amber" : ""],
    ].map(([k, v, tone]) => `<div class="stat ${tone}"><div class="label">${k}</div><div class="value">${esc(num(v))}</div></div>`).join("");
    const clients = (b.clients || []).map((c) => {
      const q = c.quota || {};
      const limit = q.execute_limit;
      const pctUsed = isNum(limit) && limit > 0 && isNum(q.spent) ? Math.min(100, q.spent / limit * 100) : 0;
      return `<article class="client-card" data-act="client" data-agent="${esc(c.agent)}">
        <div class="top">
          <div><h4>${esc(c.label)}</h4><div class="sub">${esc(c.agent)} · v${esc(c.version)}</div></div>
          ${status(c.connection, label(c.connection))}
        </div>
        <div class="roles">${(c.roles || []).map((r) => chip(r, "")).join("")}</div>
        <div class="kv">
          <span class="k">认证</span><span class="v">${esc(c.auth.label || c.auth.state)}</span>
          <span class="k">计费</span><span class="v">${esc((c.billing || {}).source || "UNKNOWN")}</span>
          <span class="k">额 度</span><span class="v">${isNum(limit) ? (limit < 0 ? "不限（本地进程）" : limit === 0 ? "0（已封顶）" : `${esc(limit)} 次`) : "UNKNOWN"} · 已用 ${esc(num(q.spent))}</span>
        </div>
        <div class="quota-line">
          <div class="spread"><span>预算使用</span><span>${isNum(limit) && limit < 0 ? "不限" : isNum(q.spent) && isNum(limit) && limit > 0 ? pctUsed.toFixed(0) + "%" : "UNKNOWN"}</span></div>
          <div class="bar"><i style="width:${pctUsed}%"></i></div>
        </div>
        ${c.block_reason ? `<div class="tiny" style="color:var(--amber);margin-top:9px">${esc(c.block_reason)}</div>` : ""}
      </article>`;
    }).join("");
    const modes = (b.modes || {}).modes || [];
    return `
      <div class="panel">
        <div class="panel-head"><h3>AI 客户端矩阵</h3><span class="hint">状态来自能力快照；不代表此刻可调用</span></div>
        <div class="stat-strip" style="grid-template-columns:repeat(4,1fr);margin-top:0">${tiles}</div>
        <div class="client-grid" style="margin-top:14px">${clients || `<div class="empty">没有客户端数据</div>`}</div>
      </div>
      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>执行模式</h3><span class="hint">预算 / 并行 / 审查策略</span></div>
          ${modes.map((m) => `<div class="spread" style="padding:10px 0;border-bottom:1px solid var(--line-soft)">
            <div><b>${esc(m.label)}</b> ${chip(m.mode, "")}<div class="tiny muted" style="margin-top:3px">${esc(m.review_policy_label || "")}</div></div>
            <div class="right tiny mono">预算 ${esc(m.budget)} · 并行 ${esc(m.max_parallel)}</div>
          </div>`).join("")}
        </div>
        <div class="panel">
          <div class="panel-head"><h3>状态说明</h3><span class="hint">四件事不能混为一谈</span></div>
          <div class="dotlist">${(b.notes || []).map((n) => `<div>${stateDot("unknown")}<span>${esc(n)}</span></div>`).join("")}</div>
          <div class="warnbox" style="margin-top:12px">“已登录”不等于“在线可用”。没有真实派发证据的客户端仍标注“未在线验证”。</div>
        </div>
      </div>`;
  }

  function clientModal(agent) {
    const c = ((app.data && app.data.blocks && app.data.blocks.clients) || []).find((x) => x.agent === agent);
    if (!c) return;
    const models = (c.models || []).map((m) => `<div class="row" style="padding:6px 0;border-bottom:1px solid var(--line-soft)"><span class="mono small">${esc(m.id || "client-default")}</span><span class="muted small">${esc(m.label || "")}</span>${m.allowed ? chip("allowed", "mint") : chip("denied", "red")}</div>`).join("") || `<div class="muted small">没有模型目录</div>`;
    openModal(c.label + " · 客户端详情", `
      <div class="row" style="margin-bottom:12px">${status(c.connection, label(c.connection))}${chip("online_verified=" + c.online_verified, c.online_verified ? "mint" : "amber")}</div>
      <div class="kv" style="display:grid;grid-template-columns:90px 1fr;gap:7px 12px;font-size:12px">
        <span class="faint">状态原因</span><span>${esc(c.state_reason)}</span>
        <span class="faint">认证</span><span>${esc(c.auth.label)} · ${esc(c.auth.evidence || "")}</span>
        <span class="faint">计费来源</span><span>${esc(c.billing.source || "UNKNOWN")}</span>
        <span class="faint">单价</span><span>${esc(c.billing.price || "UNKNOWN")}</span>
        <span class="faint">预算</span><span>${isNum(c.quota.execute_limit) ? (c.quota.execute_limit < 0 ? "不限（本地进程）" : c.quota.execute_limit + " 次") : "UNKNOWN"} · spent ${esc(num(c.quota.spent))} · reserved ${esc(num(c.quota.reserved))}</span>
        <span class="faint">入口</span><span>${esc(c.executable)}</span>
      </div>
      <div class="eyebrow" style="margin:16px 0 8px">MODELS</div>${models}
      <div class="notice" style="margin-top:14px">${esc(c.block_reason || "无阻塞原因")}</div>
    `, `<button class="btn" data-act="close-modal">关闭</button>`);
  }

  // ------------------------------------------------------------------
  // tasks
  // ------------------------------------------------------------------
  function taskRow(t) {
    const reason = t.reason ? `<div class="reason ${["FAILED", "UNCERTAIN"].includes(t.status) ? "bad" : ""}">${esc(t.reason_code || "")} · ${esc(t.reason)}</div>` : "";
    const action = t.takeover && t.takeover.available
      ? `<button class="btn btn-sm" data-act="takeover" data-project="${esc(t.project)}" data-step="${esc(t.step_id)}">接管</button>`
      : `<button class="btn btn-sm btn-ghost" data-act="task-detail" data-step="${esc(t.step_id)}">详情</button>`;
    return `<div class="task-row">
      <div class="sid">${esc(t.step_id)}</div>
      <div><div class="title">${esc(t.title)}</div><div class="meta">${esc(t.agent)} · ${esc(t.role)} · ${esc(t.project.split("/").pop())}</div>${reason}</div>
      <div>${status(t.status, label(t.status))}</div>
      <div class="tiny mono faint">${esc(t.started_at || "")}<br>${isNum(t.elapsed_seconds) ? esc(t.elapsed_seconds) + "s" : ""}</div>
      <div class="right">${action}</div>
    </div>`;
  }

  function renderTasks(d) {
    const b = d.blocks || {};
    const s = d.summary || {};
    const c = (b.current || {}).counts || {};
    const groups = b.groups || {};
    const filters = [["all", "全部"], ["running", "运行中"], ["failed", "失败/待核对"], ["queued", "排队"], ["done", "完成"]];
    let rows = [];
    if (app.taskFilter === "all") rows = [].concat(groups.running || [], groups.failed || [], groups.queued || [], groups.done || []);
    else rows = groups[app.taskFilter] || [];
    const counts = {
      running: s.running || 0, failed: s.failed || 0, queued: s.queued || 0, completed: s.completed || 0,
    };
    const parallel = (b.parallel || []).map((p) => `<div class="spread" style="padding:9px 0;border-bottom:1px solid var(--line-soft)">
      <div><div style="font-size:12px">${esc(p.name || p.project)}</div><div class="tiny faint">${esc(p.project)}</div></div>
      <div class="right tiny mono">${p.active ? chip("active", "blue") : chip("idle", "grey")}<div class="faint">${esc((p.counts || {}).running || 0)} 运行 / ${esc((p.counts || {}).pending || 0)} 待</div></div>
    </div>`).join("");
    const artifacts = (b.artifacts || []).map((a) => `<div class="spread" style="padding:8px 0;border-bottom:1px solid var(--line-soft)">
      <div style="min-width:0"><div class="code">${esc(a.path)}</div><div class="tiny faint">${esc(a.step_id)} · ${esc((a.sha256 || "").slice(0, 16))}</div></div>
      <div class="row">${chip(a.verified ? "verified" : "unverified", a.verified ? "mint" : "red")}
      <button class="btn btn-sm" data-act="artifact" data-project="${esc(a.project)}" data-path="${esc(a.path)}">预览</button></div>
    </div>`).join("");
    const proc = (b.current || {}).process || {};
    const ctl = Number(s.running) > 0 || proc.running;
    return `
      <div class="panel">
        <div class="panel-head"><h3>任务概览</h3><span class="hint">进程：${esc(proc.running ? "运行中 PID " + proc.pid : "未运行")}</span></div>
        <div class="stat-strip" style="grid-template-columns:repeat(4,1fr);margin-top:0">
          ${["running", "failed", "queued", "completed"].map((k) => `<div class="stat ${k === "failed" && counts[k] ? "bad" : (k === "running" && counts[k] ? "good" : "")}">
            <div class="label">${k === "running" ? "运行中" : k === "failed" ? "失败/待核对" : k === "queued" ? "排队" : "已完成"}</div>
            <div class="value">${esc(counts[k])}</div>
            <div class="hint">并行上限 ${esc(s.parallel_limit || "UNKNOWN")}</div></div>`).join("")}
        </div>
        <div class="spread" style="margin-top:14px">
          <div class="tabs">${filters.map(([k, v]) => `<button data-tfilter="${k}" class="${app.taskFilter === k ? "on" : ""}">${v}</button>`).join("")}</div>
          <div class="row"><button class="btn btn-sm" data-act="control" data-control="pause" data-project="${esc(s.project)}" ${ctl ? "" : "disabled"}>暂停</button>
            <button class="btn btn-sm" data-act="control" data-control="resume" data-project="${esc(s.project)}" ${ctl ? "" : "disabled"}>继续</button>
            <button class="btn btn-sm btn-danger" data-act="control" data-control="stop" data-project="${esc(s.project)}" ${ctl ? "" : "disabled"}>停止</button></div>
        </div>
        <div style="margin-top:8px">${rows.length ? rows.map(taskRow).join("") : `<div class="empty">该分组没有任务。</div>`}</div>
      </div>
      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>并行项目</h3><span class="hint">跨项目 counts 汇总</span></div>
          ${parallel || `<div class="empty">没有项目</div>`}
        </div>
        <div class="panel">
          <div class="panel-head"><h3>产物</h3><span class="hint">只允许项目内相对路径</span></div>
          ${artifacts || `<div class="empty">暂无产物</div>`}
        </div>
      </div>
      <div class="panel" style="margin-top:16px">
        <div class="panel-head"><h3>失败原因字典</h3><span class="hint">reason_code → 可读解释；未收录原因按原值显示</span></div>
        <div class="dotlist">${Object.entries(b.reasons || {}).map(([k, v]) => `<div><span class="chip grey mono">${esc(k)}</span><span>${esc(v)}</span></div>`).join("")}</div>
      </div>`;
  }

  // ------------------------------------------------------------------
  // workspace
  // ------------------------------------------------------------------
  function renderWorkspace(d) {
    const b = d.blocks || {};
    const s = d.summary || {};
    const envs = (b.environments || []).map((e) => `
      <article class="env-card">
        <div class="top"><h4>${esc(e.label)}</h4>${status(e.state, label(e.state))}</div>
        <div class="reason">${esc(e.reason)}</div>
        <div class="ev">${esc(JSON.stringify(e.evidence || {}))}</div>
        <div class="controls">
          <button class="btn btn-sm" data-act="ws-control" data-env="${esc(e.id)}" data-waction="pause" ${(e.controls || {}).pause ? "" : "disabled"}>暂停</button>
          <button class="btn btn-sm" data-act="ws-control" data-env="${esc(e.id)}" data-waction="resume" ${(e.controls || {}).resume ? "" : "disabled"}>继续</button>
          <button class="btn btn-sm btn-danger" data-act="ws-control" data-env="${esc(e.id)}" data-waction="stop" ${(e.controls || {}).stop ? "" : "disabled"}>停止</button>
        </div>
        ${!(e.controls || {}).pause && !(e.controls || {}).stop ? `<div class="tiny faint">${esc((e.controls || {}).reason || "该环境没有可用的会话控制")}</div>` : ""}
      </article>`).join("");
    const shot = b.screenshot || {};
    const shotHtml = shot.state === "fixture" || shot.state === "live"
      ? `<img class="shot-img" src="${esc(shot.url)}" alt="工作区截图">
         <div class="spread" style="padding:9px 14px"><span class="tiny amber" style="color:var(--amber)">${esc(shot.reason || "")}</span><span class="tiny faint">${esc(shot.captured_at || "")}</span></div>`
      : `<div class="shot-empty"><div><div class="big">NO MANAGED DESKTOP</div><p>${esc(shot.reason || "没有可截图会话")}</p></div></div>`;
    const ks = (b.l_services || b.k_services || []).map((k) => `<tr title="contract: ${esc(k.contract)}"><td><b>${esc(k.id)}</b></td><td>${esc(k.label)}</td><td class="nowrap">${status(k.state, label(k.state))}</td><td class="muted tiny">${esc(k.detail)}</td></tr>`).join("");
    return `
      <div class="panel">
        <div class="panel-head"><h3>工作空间</h3><span class="hint">只读探测；无托管会话时不提供控制</span></div>
        <div class="row" style="margin-bottom:12px">${chip("overall=" + s.overall, s.overall === "connected" ? "mint" : "amber")}${chip("已连接 " + (s.connected || 0), "blue")}${chip("实验性 " + (s.experimental || 0), "amber")}${chip("不可用 " + (s.unavailable || 0), "red")}</div>
        <div class="env-grid">${envs}</div>
      </div>
      <div class="grid-2" style="margin-top:16px">
        <div class="shot-panel">
          <div class="shot-head"><div><div class="eyebrow">SESSION VIEW</div><b style="font-size:13px">实时截图</b></div>${status(shot.state || "unavailable", label(shot.state || "unavailable"))}</div>
          ${shotHtml}
        </div>
        <div class="panel">
          <div class="panel-head"><h3>宿主</h3><span class="hint">只读</span></div>
          <div class="kv" style="display:grid;grid-template-columns:90px 1fr;gap:6px 10px;font-size:11.5px">
            <span class="faint">平台</span><span>${esc((b.host || {}).platform)}</span>
            <span class="faint">Python</span><span>${esc((b.host || {}).python)}</span>
            <span class="faint">进程数</span><span>${esc((b.host || {}).process_count)}</span>
          </div>
          <div class="warnbox" style="margin-top:12px">L05 不会截取用户本机桌面，也不会在没有批准时启动 Worker 或虚拟机。</div>
          <div class="eyebrow" style="margin:16px 0 8px">L01–L04 INTERFACE</div>
          <table class="table ktable"><thead><tr><th>ID</th><th>服务</th><th>状态</th><th>说明</th></tr></thead><tbody>${ks || `<tr><td colspan="4" class="muted">未配置</td></tr>`}</tbody></table>
        </div>
      </div>`;
  }

  // ------------------------------------------------------------------
  // cost
  // ------------------------------------------------------------------
  function renderCost(d) {
    const b = d.blocks || {};
    const kpis = (b.kpis || []).map((k) => {
      const tone = k.state === "UNKNOWN" ? "unknown" : (k.id === "cost" ? "amber" : (k.id === "tokens" && k.state === "observed" ? "mint" : ""));
      const value = k.value === "UNKNOWN" ? "UNKNOWN" : (isNum(k.value) ? num(k.value) : esc(k.value));
      return `<div class="kpi ${tone}"><div class="label">${esc(k.label)}</div><div class="value">${value}${isNum(k.value) && k.id === "cost" ? "<small>CNY</small>" : ""}</div><div class="hint">${esc(k.hint)}</div></div>`;
    }).join("");
    const budget = (b.by_client || []).map((r) => `<tr><td>${esc(r.client)}</td><td>${esc(r.role)}</td><td class="num">${esc(num(r.limit))}</td><td class="num">${esc(num(r.spent))}</td><td class="num">${esc(num(r.reserved))}</td><td class="num ${r.remaining === "UNKNOWN" ? "un" : ""}">${esc(num(r.remaining))}</td></tr>`).join("");
    const usage = (b.usage_by_client || []).map((r) => {
      const max = Math.max(...(b.usage_by_client || []).map((x) => Number(x.requests || 0) + Number(x.local_launches || 0)), 1);
      const width = Math.min(100, ((Number(r.requests || 0) + Number(r.local_launches || 0)) / max) * 100);
      return `<div style="padding:7px 0"><div class="spread tiny mono"><span>${esc(r.client)}</span><span class="faint">${esc(r.requests)} calls · ${esc(r.local_launches)} local</span></div><div class="bar" style="margin-top:5px"><i style="width:${width}%"></i></div></div>`;
    }).join("");
    return `
      <div class="panel">
        <div class="panel-head"><h3>成本中心</h3><span class="hint">观测值 / 估算值 / UNKNOWN 明确分开</span></div>
        <div class="kpi-grid">${kpis}</div>
        <div class="notice" style="margin-top:14px">Token 只统计 run-result / client-report 中真实出现的 usage；缺失就显示 UNKNOWN，绝不把 UNKNOWN 当作 0 或“免费”。</div>
      </div>
      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>项目预算账本</h3><span class="hint">SQLite limit / spent / reserved</span></div>
          <table class="table"><thead><tr><th>客户端</th><th>角色</th><th>limit</th><th>spent</th><th>reserved</th><th>remaining</th></tr></thead><tbody>${budget || `<tr><td colspan="6" class="muted">没有账本数据</td></tr>`}</tbody></table>
          <div class="tiny faint" style="margin-top:10px">${esc((b.unknown || {}).note || "")}</div>
        </div>
        <div class="panel">
          <div class="panel-head"><h3>调用来源</h3><span class="hint">模型调用 vs Local 启动</span></div>
          ${usage || `<div class="empty">没有调用记录</div>`}
          <div class="eyebrow" style="margin-top:16px">UNKNOWN 客户端</div>
          <div class="row" style="flex-wrap:wrap;margin-top:6px">${((b.unknown || {}).clients || []).map((c) => chip(c, "purple")).join("") || chip("无", "grey")}</div>
        </div>
      </div>
      <div class="panel" style="margin-top:16px">
        <div class="panel-head"><h3>账本与价格假设</h3><span class="hint">估算不是账单</span></div>
        <div class="spread"><div class="tiny muted">ledger records ${esc((b.ledger || {}).records)} · duplicates ${esc((b.ledger || {}).duplicates)} · coverage ${esc((b.ledger || {}).coverage)}</div>
          <div class="tiny faint">${esc(((b.pricing || {}).config || {}).currency || "")} · ${esc(((b.pricing || {}).config || {}).default_per_1k_tokens || "UNKNOWN")} / 1K</div></div>
        <div class="warnbox" style="margin-top:10px">${esc((b.pricing || {}).note || "")}</div>
      </div>
      ${renderSplit(b.split)}`;
  }

  function renderSplit(split) {
    if (!split) return "";
    const w = split.worker_usage || {};
    const e = split.model_estimate || {};
    const a = split.actual_billing || {};
    const card = (title, state, rows, tone) => `<div class="split-card ${tone}">
      <div class="spread"><b>${esc(title)}</b>${status(state, label(state))}</div>
      ${rows.map(([k, v]) => `<div class="spread tiny" style="padding:4px 0"><span class="faint">${esc(k)}</span><span class="mono">${esc(num(v))}</span></div>`).join("")}
    </div>`;
    return `<div class="panel" style="margin-top:16px">
      <div class="panel-head"><h3>三账分离</h3><span class="hint">Worker 使用量 / 模型估算 / 实际账单</span></div>
      <div class="split-grid">
        ${card("真实 Worker 使用量", w.state || "unknown", [
          ["模型调用", w.model_calls], ["Local 启动", w.local_launches], ["Token", w.tokens]], "mint")}
        ${card("模型估算费用", e.state || "unknown", [
          ["金额", e.amount], ["币种", e.currency], ["依据", e.basis]], "amber")}
        ${card("实际账单", a.state || "unavailable", [
          ["金额", a.amount], ["币种", a.currency], ["来源", a.source]], "red")}
      </div>
      <div class="warnbox" style="margin-top:10px">${esc(split.guard || "")}</div>
    </div>`;
  }

  // ------------------------------------------------------------------
  // files
  // ------------------------------------------------------------------
  function renderFiles(d) {
    const b = d.blocks || {};
    const s = d.summary || {};
    const projects = (b.projects || []).map((p) => `<div class="file-card ${p.authorized ? "" : "revoked"}">
      <div style="min-width:0">
        <div class="row">${stateDot(p.authorized ? "live" : "unavailable")}<b>${esc(p.name)}</b>${p.authorized ? chip("已授权", "mint") : chip("已撤销", "red")}</div>
        <div class="scope" style="margin-top:3px">${esc(p.project)}</div>
        <div class="row" style="margin-top:6px;flex-wrap:wrap">${(p.read_scope || []).map((x) => chip("R " + x, "grey")).join("")}${(p.write_scope || []).map((x) => chip("W " + x, "blue")).join("")}</div>
      </div>
      <div class="right tiny mono faint">${esc((p.counts || {}).completed || 0)}/${esc((p.counts || {}).total || 0)} 步</div>
      <div class="right">${p.authorized
        ? `<button class="btn btn-sm btn-danger" data-act="revoke" data-project="${esc(p.project)}" data-restore="false">撤销授权</button>`
        : `<button class="btn btn-sm" data-act="revoke" data-project="${esc(p.project)}" data-restore="true">恢复授权</button>`}</div>
    </div>`).join("");
    const audit = (b.audit || []).map((a) => `<div class="tl-item"><span class="tl-dot"></span><div class="tl-body"><div class="t">${esc(a.at)}</div><div class="b"><b>${esc(a.action)}</b> · ${esc(a.target)} · ${esc(a.result)}${a.detail && a.detail.scope ? ` · ${esc(a.detail.scope)}` : ""}</div></div></div>`).join("");
    return `
      <div class="panel">
        <div class="panel-head"><h3>已授权工程</h3><span class="hint">撤销调用核心授权层，不是面板隐藏</span></div>
        <div class="row" style="margin-bottom:12px">${chip("工程 " + (s.projects || 0), "")}${chip("已授权 " + (s.authorized || 0), "mint")}${chip("已撤销 " + (s.revoked || 0), "red")}${chip("AUTHZ " + label(s.file_service), s.file_service === "connected" ? "mint" : "grey")}</div>
        <div class="stack">${projects || `<div class="empty">没有项目</div>`}</div>
        <div class="warnbox" style="margin-top:12px">${esc((b.revoke || {}).reason || "")}</div>
      </div>
      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>只读范围</h3><span class="hint">硬边界</span></div>
          <div class="dotlist">${(b.read_only || []).map((x) => `<div>${stateDot("live")}<span>${esc(x)}</span></div>`).join("")}</div>
          <div class="notice" style="margin-top:12px">L05 不直接改写系统 ACL；撤销经由核心项目授权策略并由 authorize/evaluate 复核。若配置 AUTHZ 服务则委托实际授权层。</div>
        </div>
        <div class="panel">
          <div class="panel-head"><h3>访问日志</h3><span class="hint">L05 自有 audit</span></div>
          <div class="timeline">${audit || `<div class="empty">暂无访问记录</div>`}</div>
        </div>
      </div>`;
  }

  // ------------------------------------------------------------------
  // history
  // ------------------------------------------------------------------
  function renderHistory(d) {
    const b = d.blocks || {};
    const sessions = (b.sessions || []).map((s) => `<div class="session">
      <div style="min-width:0"><div class="title">${esc(s.title)}</div><div class="sub">${esc(s.id)} · ${esc(s.mode || "")} · ${esc(s.message_count || 0)} 条 · ${esc(s.last_text || "").slice(0, 48)}</div></div>
      <div class="tiny mono ${s.status === "OPEN" ? "" : "faint"}">${esc(s.status || "")}<br>${esc((s.updated_at || "").slice(0, 16))}</div>
      <div class="right"><button class="btn btn-sm" data-act="resume" data-session="${esc(s.id)}">接续</button></div>
    </div>`).join("");
    const memory = (b.memory || []).map((m) => `<div class="memory-item"><div class="kind">${esc(m.kind || "memory")} · ${esc(m.id || "")}</div><p>${esc(m.text)}</p></div>`).join("");
    const handoff = b.handoff || {};
    const existing = (handoff.existing || []).map((h) => `<a class="link tiny" href="/api/l05/handoff/download?name=${encodeURIComponent(h.name)}">${esc(h.name)}</a>`).join(" ");
    return `
      <div class="grid-2">
        <div class="panel">
          <div class="panel-head"><h3>项目会话</h3><span class="hint">接续只读取草稿与状态</span></div>
          ${sessions || `<div class="empty">该项目还没有会话。</div>`}
        </div>
        <div class="panel">
          <div class="panel-head"><h3>项目记忆</h3><span class="hint">${esc((b.memory || []).length)} 条</span></div>
          <div class="memory-list">${memory || `<div class="empty">暂无记忆</div>`}</div>
        </div>
      </div>
      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>精简交接</h3><span class="hint">由 state/events 生成</span></div>
          <div class="row" style="margin-bottom:10px"><button class="btn btn-primary btn-sm" data-act="handoff">生成交接文档</button><span class="tiny faint">${existing}</span></div>
          <pre class="handoff" id="handoffPreview">${esc(handoff.preview || "尚未生成。")}</pre>
        </div>
        <div class="panel">
          <div class="panel-head"><h3>事件时间线</h3><span class="hint">项目 events.jsonl</span></div>
          <div class="timeline">${(b.timeline || []).map((e) => `<div class="tl-item"><span class="tl-dot"></span><div class="tl-body"><div class="t">${esc(e.at)}</div><div class="b">${esc(e.kind)} ${e.step ? `<span class="chip grey mono">${esc(e.step)}</span>` : ""}</div></div></div>`).join("") || `<div class="empty">暂无事件</div>`}</div>
        </div>
      </div>`;
  }

  // ------------------------------------------------------------------
  // settings
  // ------------------------------------------------------------------
  function renderSettings(d) {
    const b = d.blocks || {};
    const features = (b.features || []).map((f) => `<div class="feature">
      <div class="name">${esc(f.label)}</div><div class="detail">${esc(f.detail)}</div>${status(f.state, label(f.state))}
    </div>`).join("");
    const modes = (b.modes || {}).modes || [];
    const routing = b.routing || {};
    const matrix = routing.matrix ? Object.entries(routing.matrix) : [];
    const dag = ((b.advanced_dag || {}).steps || []);
    const ks = (b.l_services || b.k_services || []).map((k) => `<tr title="contract: ${esc(k.contract)}"><td><b>${esc(k.id)}</b></td><td>${esc(k.label)}</td><td class="nowrap">${status(k.state, label(k.state))}</td><td class="muted tiny">${esc(k.detail)}</td></tr>`).join("");
    return `
      <div class="grid-2">
        <div class="panel">
          <div class="panel-head"><h3>界面模式</h3><span class="hint">只影响 L05 密度</span></div>
          <div class="seg" id="uiMode">
            <button data-umode="basic" class="${(b.ui || {}).ui_mode === "basic" ? "on" : ""}">普通模式</button>
            <button data-umode="advanced" class="${(b.ui || {}).ui_mode === "advanced" ? "on" : ""}">高级 DAG</button>
          </div>
          <div class="tiny faint" style="margin-top:8px">不改变核心执行模式、预算、授权或调度。</div>
          <div style="margin-top:16px">${features}</div>
        </div>
        <div class="panel">
          <div class="panel-head"><h3>运行环境</h3><span class="hint">只读</span></div>
          <div class="kv" style="display:grid;grid-template-columns:90px 1fr;gap:7px 10px;font-size:12px">
            <span class="faint">版本</span><span class="mono">${esc((b.runtime || {}).version)}</span>
            <span class="faint">Python</span><span class="mono">${esc((b.runtime || {}).python)}</span>
            <span class="faint">数据区</span><span class="mono">${esc((b.runtime || {}).data_root)}</span>
            <span class="faint">核心</span><span class="mono">${esc((b.runtime || {}).core_root)}</span>
            <span class="faint">默认模式</span><span>${esc((b.modes || {}).default_mode)}</span>
          </div>
          <div class="eyebrow" style="margin:16px 0 8px">EXECUTION MODES</div>
          ${modes.map((m) => `<div class="spread" style="padding:7px 0;border-bottom:1px solid var(--line-soft)"><span>${esc(m.label)} <span class="mono tiny faint">${esc(m.mode)}</span></span><span class="tiny mono">预算 ${esc(m.budget)} · 并行 ${esc(m.max_parallel)}</span></div>`).join("")}
        </div>
      </div>

      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>模型路由</h3><span class="hint">只读矩阵</span></div>
          ${matrix.length ? `<table class="table"><thead><tr><th>场景</th><th>客户端</th></tr></thead><tbody>${matrix.map(([k, v]) => `<tr><td>${esc(k)}</td><td class="mono">${esc(typeof v === "object" ? JSON.stringify(v) : v)}</td></tr>`).join("")}</tbody></table>` : `<div class="empty">路由矩阵未返回可渲染字段。</div>`}
          <div class="warnbox" style="margin-top:12px">修改路由需要核心接入；L05 不写全局 AI 配置。</div>
        </div>
        <div class="panel">
          <div class="panel-head"><h3>授权管理</h3><span class="hint">统一审批；无直接授予接口</span></div>
          <div class="row" style="flex-wrap:wrap;margin-bottom:10px">${chip("explicit_project=" + ((b.authorization || {}).policy || {}).require_explicit_project_for_online, "amber")}${chip("grant=两步审批", "blue")}</div>
          <div class="notice">预算只能先创建申请，再由 owner 输入一次性代码与确认短语批准。直接 POST 授予额度会返回 410。撤销/恢复进入“文件权限”页，调用核心授权层。</div>
          <div class="tiny faint" style="margin-top:10px">${esc((b.authorization || {}).grant_api || "")}<br>${esc((b.authorization || {}).revoke_api || "")}</div>
        </div>
      </div>

      ${((b.ui || {}).ui_mode === "advanced") ? `<div class="panel" style="margin-top:16px">
        <div class="panel-head"><h3>高级 DAG（只读）</h3><span class="hint">来自 state.steps</span></div>
        <div class="dag">${dag.map((s) => `<div class="dag-step">${stateDot(s.status)}<b>${esc(s.step_id)}</b><span>${esc(s.title)}</span><span class="dep">← ${esc((s.depends_on || []).join(", ") || "root")}</span></div>`).join("") || `<div class="empty">没有步骤</div>`}</div>
      </div>` : `<div class="panel" style="margin-top:16px"><div class="panel-head"><h3>高级 DAG</h3><span class="hint">普通模式下折叠</span></div><div class="muted small">切到“高级 DAG”后显示只读依赖图。L05 不在这里编辑 DAG。</div></div>`}

      <div class="panel" style="margin-top:16px">
        <div class="panel-head"><h3>L01–L04 接入状态</h3><span class="hint">未配置不冒充已连接</span></div>
        <table class="table ktable"><thead><tr><th>ID</th><th>服务</th><th>状态</th><th>说明</th></tr></thead><tbody>${ks || `<tr><td colspan="4" class="muted">没有服务定义</td></tr>`}</tbody></table>
      </div>`;
  }

  // ------------------------------------------------------------------
  // L05 integration strip + approvals
  // ------------------------------------------------------------------
  function renderL05(d) {
    const b = d.blocks || {};
    const l05 = b.l05 || {};
    const p = d.provenance || {};
    const rows = (l05.matrix || []).map((m) => `<tr>
      <td><b>${esc(m.id)}</b></td><td>${esc(m.label)}</td>
      <td>${status(m.state, label(m.state))}</td>
      <td class="muted tiny">${esc(m.source)}</td>
      <td class="muted tiny">${esc(m.detail)}</td></tr>`).join("");
    const live = (p.live || []).map((x) => chip("L " + x, "mint")).join("") || chip("无 LIVE 来源", "grey");
    const est = (p.estimated || []).map((x) => chip("E " + x, "amber")).join("");
    const un = (p.unavailable || []).map((x) => chip("U " + x, "red")).join("");
    const extra = d.view === "cost" ? renderApprovals(b) : "";
    return `
      <div class="grid-2" style="margin-top:16px">
        <div class="panel">
          <div class="panel-head"><h3>L01–L04 能力矩阵</h3><span class="hint">live / unavailable 由来源决定</span></div>
          <table class="table ktable"><thead><tr><th>ID</th><th>能力</th><th>状态</th><th>来源</th><th>说明</th></tr></thead>
          <tbody>${rows || `<tr><td colspan="5" class="muted">没有能力矩阵</td></tr>`}</tbody></table>
          <div class="warnbox" style="margin-top:10px">${esc(l05.guard || "")}</div>
        </div>
        <div class="panel">
          <div class="panel-head"><h3>事实来源</h3><span class="hint">LIVE / 估算 / 不可用 分开</span></div>
          <div class="row" style="flex-wrap:wrap;margin-bottom:8px">${live}${est}${un}</div>
          <div class="tiny faint">托管会话：登记 ${esc((l05.session_registry || {}).registered || 0)} · 授权 ${esc((l05.session_registry || {}).authorized || 0)}</div>
          <div class="notice" style="margin-top:10px">Fixture 只在 FIXTURE 模式出现；不会进入本页 LIVE 数字，也不会写账本。</div>
        </div>
      </div>${extra}`;
  }

  function renderApprovals(b) {
    const a = b.approvals || {};
    const owner = a.owner || ((app.boot || {}).approval || {}).owner || "owner";
    const pending = (a.pending || []).map((r) => `<div class="approval-row">
      <div><div class="mono tiny">${esc(r.id)}</div><div>${esc(r.project)} · ${esc(r.client)} · ${esc(r.amount)} 次</div>
      <div class="tiny faint">${esc(r.requested_by)} · 到期 ${esc(r.expires_at)}</div></div>
      <div class="right row"><button class="btn btn-sm" data-act="budget-open" data-request="${esc(r.id)}" data-client="${esc(r.client)}" data-amount="${esc(r.amount)}" data-phrase="${esc(r.confirm_phrase)}">查看 CLI 命令</button></div>
    </div>`).join("");
    return `<div class="panel" style="margin-top:16px">
      <div class="panel-head"><h3>预算统一审批</h3><span class="hint">两步：申请 → owner 一次性代码 + 确认短语</span></div>
      <div class="row" style="flex-wrap:wrap;margin-bottom:10px">${chip("owner=" + owner, "blue")}${chip("pending=" + (a.pending || []).length, (a.pending || []).length ? "amber" : "grey")}${chip("直接授予接口=已移除", "red")}</div>
      <div class="approval-list">${pending || `<div class="empty">没有待审批请求。申请后账本不变，需审批才调用核心 quota.grant。</div>`}</div>
      <div class="grant-form" style="margin-top:12px">
        <label class="field"><span>客户端</span><select id="budgetClient"><option value="doubao">doubao</option><option value="antigravity">antigravity</option><option value="codex">codex</option><option value="opencode">opencode</option></select></label>
        <label class="field"><span>次数（1–5）</span><input id="budgetAmount" type="number" min="1" max="5" value="1"></label>
        <button class="btn btn-sm" data-act="budget-new">新建预算申请</button>
      </div>
      <div class="tiny faint" style="margin-top:8px">申请只写 pending 记录，不写账本；面板没有批准权限，必须在本机控制台运行 agenthub-admin.cmd。</div>
    </div>`;
  }

  function budgetModal(request) {
    openModal("预算申请 · " + request.id, `
      <div class="warnbox">Panel 不能批准或写入账本。该申请保持 pending，直到本机 owner 在真实控制台执行命令。</div>
      <div class="stack" style="margin-top:12px">
        <div class="tiny faint">在安装目录运行</div>
        <div class="code">agenthub-admin.cmd budget-approve ${esc(request.id)}</div>
        <div class="tiny faint">确认短语（命令会要求逐字输入）</div>
        <div class="code">${esc(request.confirm_phrase)}</div>
        <div class="tiny faint">HTTP 审批接口已移除（410）；审批身份来自本机 Windows 账户与控制台，不来自请求字段。</div>
      </div>`,
      `<button class="btn" data-act="close-modal">关闭</button>`);
  }

  function revokeModal(project, restore) {
    const action = restore ? "恢复授权" : "撤销授权";
    openModal(action + " · " + project, `
      <div class="warnbox">${restore ? "从撤销前备份恢复核心项目授权策略。" : "将通过核心授权策略禁用该项目全部客户端，并立即调用 authorization.evaluate 复核。不是面板隐藏。"}</div>
      <div class="stack" style="margin-top:12px">
        <label class="field"><span>操作人（by）</span><input id="revokeBy" value="owner"></label>
        <label class="field"><span>原因</span><input id="revokeReason" value="${restore ? "恢复项目授权" : "owner 撤销工作区授权"}"></label>
        <label class="field"><span>确认输入 ${restore ? "RESTORE" : "REVOKE"}</span><input id="revokeConfirm" autocomplete="off"></label>
      </div>`,
      `<button class="btn" data-act="close-modal">取消</button>
       <button class="btn ${restore ? "" : "btn-danger"}" data-act="revoke-send" data-project="${esc(project)}" data-restore="${restore ? "true" : "false"}">确认${action}</button>`);
  }

  // ------------------------------------------------------------------
  // dispatch + actions
  // ------------------------------------------------------------------
  const RENDERERS = {
    home: renderHome, ai: renderAI, tasks: renderTasks, workspace: renderWorkspace,
    cost: renderCost, files: renderFiles, history: renderHistory, settings: renderSettings,
  };

  async function loadView() {
    setBanner(null);
    const render = RENDERERS[app.view];
    if (!render) return;
    $("#view").innerHTML = `<div class="panel"><div class="muted">正在读取 ${esc(VIEW_LABELS[app.view])}…</div></div>`;
    try {
      const data = await api("/api/l05/" + app.view, { project: app.project });
      app.data = data;
      $("#view").innerHTML = render(data) + renderL05(data);
      setBanner(data);
    } catch (err) {
      $("#view").innerHTML = `<div class="panel"><div class="warnbox"><b>读取失败</b> · ${esc(err.message)}</div>
        <div class="row" style="margin-top:12px"><button class="btn" data-act="reload">重试</button><button class="btn" data-act="mode-live">切回 LIVE</button></div></div>`;
      setBanner({ data_state: "unavailable", limitations: [err.message] });
    }
  }

  async function reloadBoot() {
    app.boot = await api("/api/l05/bootstrap");
    const projects = app.boot.projects || [];
    const saved = localStorage.getItem(LS_PROJECT);
    const fromUrl = new URLSearchParams(location.search).get("project");
    if (fromUrl) app.project = fromUrl;
    else if (!app.project) app.project = saved || app.boot.current || "";
    if (app.project && projects.length && !projects.some((p) => p.path === app.project)) {
      app.project = app.boot.current || projects[0].path;
    }
    if (!app.project && projects[0]) app.project = projects[0].path;
    fillProjects();
    if (app.boot.settings && app.boot.settings.ui_mode) app.uiMode = app.boot.settings.ui_mode;
  }

  async function boot() {
    applyShell();
    syncClock();
    setInterval(syncClock, 1000);
    try {
      await reloadBoot();
    } catch (err) {
      $("#view").innerHTML = `<div class="panel"><div class="warnbox">无法读取 bootstrap：${esc(err.message)}</div></div>`;
      return;
    }
    await loadView();
  }

  // ---------------- actions ----------------
  async function action(name, payload, options = {}) {
    if (app.busy) return;
    app.busy = true;
    toast("执行中…", "info");
    try {
      const result = await api("/api/l05/" + name, { body: Object.assign({}, payload, { mode: app.mode }) });
      toast(options.ok || "已完成");
      if (options.reload !== false) { await reloadBoot(); await loadView(); }
      return result;
    } catch (err) {
      toast(err.message, "err");
      throw err;
    } finally {
      app.busy = false;
    }
  }

  function currentExecMode() {
    const on = $("#execMode") && $("#execMode .on");
    return on ? on.dataset.emode : "balanced";
  }

  async function handleClick(event) {
    const el = event.target.closest("[data-act]");
    if (!el) return;
    const act = el.dataset.act;
    if (act === "reload") { await loadView(); return; }
    if (act === "mode-live") { setMode("live"); return; }
    if (act === "close-modal") { $("#modal").close(); return; }
    if (act === "clear-plan") { app.plan = null; await loadView(); return; }
    if (act === "go-tasks") { app.view = "tasks"; applyShell(); await loadView(); return; }
    if (act === "client") { clientModal(el.dataset.agent); return; }
    if (act === "task-detail") {
      const t = [].concat((app.data.blocks.groups || {}).running || [], (app.data.blocks.groups || {}).failed || [], (app.data.blocks.groups || {}).queued || [], (app.data.blocks.groups || {}).done || []).find((x) => x.step_id === el.dataset.step);
      if (t) openModal("步骤 " + t.step_id, `<div class="kv" style="display:grid;grid-template-columns:90px 1fr;gap:6px 10px">
        <span class="faint">标题</span><span>${esc(t.title)}</span><span class="faint">状态</span><span>${status(t.status)}</span>
        <span class="faint">执行者</span><span>${esc(t.agent)} / ${esc(t.role)}</span><span class="faint">原因</span><span>${esc(t.reason_code || "")} ${esc(t.reason || "")}</span>
        <span class="faint">错误</span><span class="code">${esc(t.error || "无")}</span></div>`, `<button class="btn" data-act="close-modal">关闭</button>`);
      return;
    }
    if (act === "plan" || act === "plan-local") {
      const goal = ($("#goalText") || {}).value || "";
      if (!goal.trim()) { toast("请先描述目标", "err"); return; }
      try {
        const plan = await action("plan", { goal, local: act === "plan-local", execution_mode: currentExecMode() }, { reload: false, ok: act === "plan-local" ? "本地计划已生成" : "计划已生成" });
        app.plan = plan;
        await reloadBoot();
        await loadView();
      } catch (e) { /* toast already shown */ }
      return;
    }
    if (act === "execute") {
      const project = el.dataset.project || app.project;
      if (!project) { toast("没有可执行的项目", "err"); return; }
      await action("execute", { project }, { ok: "已启动执行" });
      app.view = "tasks"; applyShell(); await loadView();
      return;
    }
    if (act === "control") {
      await action("task/control", { project: el.dataset.project || app.project, control: el.dataset.control }, { ok: "控制指令已发送" });
      return;
    }
    if (act === "takeover") {
      takeoverModal(el.dataset.project, el.dataset.step);
      return;
    }
    if (act === "artifact") {
      const path = el.dataset.path;
      try {
        const qs = new URLSearchParams({ project: el.dataset.project, path, mode: app.mode });
        const res = await fetch("/api/l05/artifact?" + qs.toString());
        const doc = await res.json();
        if (!doc.ok) throw new Error(doc.error || "无法预览");
        openModal("产物预览 · " + path, `<div class="tiny faint">SHA-256 ${esc(doc.data.sha256 || "UNKNOWN")} · ${esc(doc.data.bytes || "UNKNOWN")} B</div>
          <pre>${esc(doc.data.preview || doc.data.note || "")}</pre>`, `<button class="btn" data-act="close-modal">关闭</button>`);
      } catch (err) { openModal("产物预览", `<div class="warnbox">${esc(err.message)}</div>`, `<button class="btn" data-act="close-modal">关闭</button>`); }
      return;
    }
    if (act === "ws-control") {
      const kind = (el.dataset.env || "").replace(/^L0[23]_/, "");
      await action("workspace/control", { kind, action: el.dataset.waction }, { ok: "工作区控制已发送" });
      return;
    }
    if (act === "revoke") {
      revokeModal(el.dataset.project, el.dataset.restore === "true");
      return;
    }
    if (act === "budget-new") {
      const client = ($("#budgetClient") || {}).value;
      const amount = Number(($("#budgetAmount") || {}).value || 1);
      try {
        const data = await action("budget/request", {
          project: app.project, client, amount,
          requested_by: ((app.boot || {}).approval || {}).owner || "l05-panel",
        }, { reload: false, ok: "预算申请已创建（账本未变）" });
        budgetModal(Object.assign({}, data.request, { approval_code: data.approval_code }));
      } catch (e) { /* handled */ }
      return;
    }
    if (act === "budget-open") {
      budgetModal({
        id: el.dataset.request, client: el.dataset.client,
        amount: Number(el.dataset.amount || 0), confirm_phrase: el.dataset.phrase,
      });
      return;
    }
    if (act === "budget-reject") {
      const reason = window.prompt("拒绝原因", "owner 拒绝本次预算申请");
      if (reason == null) return;
      await action("budget/reject", {
        request_id: el.dataset.request, approved_by: ((app.boot || {}).approval || {}).owner || "owner",
        reason,
      }, { ok: "已拒绝，账本未变" });
      return;
    }
    if (act === "resume") {
      try {
        const data = await action("history/resume", { project: app.project, session: el.dataset.session }, { reload: false, ok: "已读取接续信息" });
        openModal("会话接续", `<div class="tiny faint">session ${esc(el.dataset.session)}</div>
          <pre>${esc(JSON.stringify(data.resume || data.session || {}, null, 2))}</pre>`, `<button class="btn" data-act="close-modal">关闭</button>`);
      } catch (e) { /* handled */ }
      return;
    }
    if (act === "handoff") {
      try {
        const data = await action("history/handoff", { project: app.project }, { reload: false, ok: "交接文档已生成" });
        $("#handoffPreview").textContent = data.content || "";
        toast("已写入 handoffs/" + data.name);
      } catch (e) { /* handled */ }
      return;
    }
    if (act === "grant") {
      toast("直接授予已移除；请到成本中心创建预算申请", "err");
      return;
    }
  }

  function takeoverModal(project, step) {
    openModal("人工接管 · " + step, `<div class="warnbox">只有 UNCERTAIN 步骤允许 reconcile。接管会写入核心事件日志。</div>
      <div class="stack" style="margin-top:12px">
        <label class="field"><span>操作人（by）</span><input id="takeBy" value="owner"></label>
        <label class="field"><span>原因（reason）</span><input id="takeReason" value="人工核对启动事实"></label>
      </div>`, `<button class="btn" data-act="close-modal">取消</button><button class="btn btn-primary" data-act="takeover-send" data-project="${esc(project)}" data-step="${esc(step)}">确认接管</button>`);
  }

  async function handleTakeoverSend(el) {
    const by = ($("#takeBy") || {}).value || "";
    const reason = ($("#takeReason") || {}).value || "";
    if (!by || !reason) { toast("请填写操作人与原因", "err"); return; }
    try {
      await action("task/takeover", { project: el.dataset.project, step: el.dataset.step, by, reason }, { ok: "接管已提交" });
      $("#modal").close();
    } catch (e) { /* handled */ }
  }

  async function handleRevokeSend(el) {
    const by = ($("#revokeBy") || {}).value || "";
    const reason = ($("#revokeReason") || {}).value || "";
    const confirm = ($("#revokeConfirm") || {}).value || "";
    const restore = el.dataset.restore === "true";
    if (!by || !reason) { toast("请填写操作人与原因", "err"); return; }
    try {
      await action(restore ? "files/restore" : "files/revoke", {
        project: el.dataset.project, by, reason, confirm,
      }, { ok: restore ? "项目授权已恢复" : "项目授权已撤销并复核" });
      $("#modal").close();
    } catch (e) { /* handled */ }
  }

  async function setMode(mode) {
    if (mode === app.mode) return;
    app.mode = mode;
    localStorage.setItem(LS_MODE, mode);
    applyShell();
    try { await reloadBoot(); await loadView(); } catch (e) { toast(e.message, "err"); }
  }

  async function setUIMode(mode) {
    try {
      await action("settings/mode", { ui_mode: mode }, { ok: "界面模式已更新" });
      app.uiMode = mode;
      await loadView();
    } catch (e) { /* handled */ }
  }

  // ---------------- bind ----------------
  function bind() {
    $("#nav").addEventListener("click", async (e) => {
      const btn = e.target.closest(".nav-item");
      if (!btn) return;
      app.view = btn.dataset.view;
      app.plan = app.view === "home" ? app.plan : null;
      applyShell();
      await loadView();
    });
    $$(".mode-switch button").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
    $("#btnRefresh").addEventListener("click", async () => { await reloadBoot(); await loadView(); });
    $("#projectSelect").addEventListener("change", async (e) => {
      app.project = e.target.value;
      localStorage.setItem(LS_PROJECT, app.project);
      try { await api("/api/l05/project/open", { body: { project: app.project, mode: app.mode } }); } catch (err) { /* non-fatal */ }
      await loadView();
    });
    $("#view").addEventListener("click", (e) => {
      const tab = e.target.closest("[data-tfilter]");
      if (tab) { app.taskFilter = tab.dataset.tfilter; loadView(); return; }
      const emode = e.target.closest("[data-emode]");
      if (emode) { $$("#execMode button").forEach((b) => b.classList.toggle("on", b === emode)); return; }
      const umode = e.target.closest("[data-umode]");
      if (umode) { setUIMode(umode.dataset.umode); return; }
      handleClick(e);
    });
    $("#modal").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-act]");
      if (!btn) return;
      if (btn.dataset.act === "takeover-send") { await handleTakeoverSend(btn); return; }
      if (btn.dataset.act === "revoke-send") { await handleRevokeSend(btn); return; }
      if (btn.dataset.act === "close-modal") { $("#modal").close(); }
    });
    $("#modal").addEventListener("close", () => { $("#modalBody").innerHTML = ""; });
  }

  document.addEventListener("DOMContentLoaded", () => { bind(); boot(); });
})();



/* AgentHub S06 · 项目上下文面板组件
   只从 /api/l06/context/overview 读取 JSON 并渲染；没有任何写操作入口。
   用法：在页面放置 <div data-agenthub-context></div>，加载本文件即可自动挂载。 */
(() => {
  "use strict";

  const API = "/api/l06/context/overview";
  const LS_PROJECT = "agenthub.l05.project";
  const STYLE_ID = "s06-context-style";

  const esc = (value) =>
    String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const pad = (value) => String(value == null ? 0 : value);

  function currentProject(el) {
    if (el && el.dataset && el.dataset.project) return el.dataset.project;
    try {
      return localStorage.getItem(LS_PROJECT) || "";
    } catch (err) {
      return "";
    }
  }

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      .s06-head{display:flex;flex-wrap:wrap;gap:10px;align-items:baseline;margin-bottom:10px}
      .s06-cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:10px 0 14px}
      .s06-card{border:1px solid rgba(128,128,128,.28);border-radius:8px;padding:10px 12px}
      .s06-card .n{font-size:22px;font-weight:650;line-height:1.2}
      .s06-card .l{font-size:12px;opacity:.72}
      .s06-card .x{font-size:11px;opacity:.62;margin-top:4px}
      .s06-table{width:100%;border-collapse:collapse;font-size:12px}
      .s06-table th,.s06-table td{border-bottom:1px solid rgba(128,128,128,.20);padding:6px 5px;text-align:left;vertical-align:top}
      .s06-table th{font-weight:600;opacity:.8}
      .s06-section{margin-top:14px}
      .s06-section h4{margin:0 0 6px;font-size:13px}
      .s06-note{font-size:11px;opacity:.7;margin-top:6px}
      .s06-badge{display:inline-block;border:1px solid rgba(128,128,128,.36);border-radius:10px;padding:0 6px;font-size:10px;margin-right:4px}
      .s06-sev-high{color:#b3261e;font-weight:650}
      .s06-sev-medium{color:#8a5a00}
      .s06-mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:11px}
      .s06-empty{font-size:12px;opacity:.6}
    `;
    document.head.appendChild(style);
  }

  function render(el, payload) {
    ensureStyle();
    const body = el.querySelector("[data-agenthub-context-body]") || el;
    if (!payload || payload.available === false) {
      body.innerHTML = `<div class="s06-empty">上下文服务未启用：${esc((payload && payload.reason) || "agenthub_context 未安装")}</div>`;
      return;
    }
    const p = payload.panel || payload;
    const view = p.size_view || {};
    const counts = p.counts || {};
    const est = view.estimated_tokens || {};
    const version = (p.version || {}).label || "UNVERSIONED";
    const project = (p.project || {}).name || "";

    const history = (p.history || []).map((row) => `
      <tr>
        <td class="s06-mono">r${esc(row.rev)}</td>
        <td class="s06-mono">${esc((row.at || "").slice(0, 19).replace("T", " "))}</td>
        <td>${esc(row.version)}</td>
        <td>${pad(row.claims)}</td>
        <td>${pad(row.conflicts)}</td>
        <td class="s06-mono">${esc(row.input_digest)}</td>
      </tr>`).join("") || `<tr><td colspan="6" class="s06-empty">暂无版本记录</td></tr>`;

    const decisions = (p.decisions || []).map((item) => `
      <tr>
        <td>${esc(item.status)}</td>
        <td>${esc(item.title)}</td>
        <td>${esc(item.class)}</td>
        <td>${esc(item.version)}</td>
        <td class="s06-mono">${esc(item.ref)}</td>
      </tr>`).join("") || `<tr><td colspan="5" class="s06-empty">无决策记录</td></tr>`;

    const issues = (p.issues || []).slice(0, 12).map((item) => `
      <tr>
        <td class="s06-sev-${esc(item.severity)}">${esc(item.severity)}</td>
        <td class="s06-mono">${esc(item.code)}</td>
        <td>${esc(item.subject)}</td>
        <td>${esc((item.summary || "").slice(0, 160))}</td>
      </tr>`).join("") || `<tr><td colspan="4" class="s06-empty">无冲突</td></tr>`;

    const packs = (p.packs || []).map((row) => `
      <tr>
        <td class="s06-mono">${esc(row.pack_id)}</td>
        <td>${esc(row.kind)}</td>
        <td>${esc(row.mode)}</td>
        <td>${pad(row.packed_chars)}</td>
        <td>${pad(row.raw_chars)}</td>
        <td>${esc(row.tokens)}</td>
      </tr>`).join("") || `<tr><td colspan="6" class="s06-empty">尚未生成上下文包</td></tr>`;

    body.innerHTML = `
      <div class="s06-head">
        <strong>${esc(project)}</strong>
        <span class="s06-badge">${esc(version)}</span>
        <span class="s06-mono">input ${esc((p.input_digest || "").slice(0, 12))}</span>
        <span class="s06-note">sources ${pad(counts.sources)} · claims ${pad(counts.active)} · high ${pad(counts.conflicts_high)}</span>
      </div>
      <div class="s06-cards">
        <div class="s06-card"><div class="l">实际字符数（本地测量）</div><div class="n">${pad(view.chars)}</div><div class="x">raw ${pad(view.raw_chars)}</div></div>
        <div class="s06-card"><div class="l">估算 Token（区间，非计量）</div><div class="n">${pad(est.low)}–${pad(est.high)}</div><div class="x">${esc(est.basis || "")}</div></div>
        <div class="s06-card"><div class="l">实际 Token（仅计量回执）</div><div class="n">${esc(view.actual_tokens == null ? "UNKNOWN" : view.actual_tokens)}</div><div class="x">没有回执就是 UNKNOWN</div></div>
      </div>
      <div class="s06-section"><h4>版本历史</h4>
        <table class="s06-table"><thead><tr><th>rev</th><th>时间</th><th>版本</th><th>claims</th><th>冲突</th><th>输入摘要</th></tr></thead>
        <tbody>${history}</tbody></table></div>
      <div class="s06-section"><h4>决策记录</h4>
        <table class="s06-table"><thead><tr><th>状态</th><th>决策</th><th>类别</th><th>版本</th><th>证据</th></tr></thead>
        <tbody>${decisions}</tbody></table></div>
      <div class="s06-section"><h4>冲突与已知问题</h4>
        <table class="s06-table"><thead><tr><th>级别</th><th>代码</th><th>主题</th><th>摘要</th></tr></thead>
        <tbody>${issues}</tbody></table></div>
      <div class="s06-section"><h4>最近上下文包</h4>
        <table class="s06-table"><thead><tr><th>pack</th><th>kind</th><th>mode</th><th>字符</th><th>raw</th><th>实际 Token</th></tr></thead>
        <tbody>${packs}</tbody></table></div>
      <div class="s06-note">${esc(view.difference_note || "")}</div>`;
  }

  async function load(el) {
    const project = currentProject(el);
    if (!project) {
      const body = el.querySelector("[data-agenthub-context-body]") || el;
      body.innerHTML = `<div class="s06-empty">先在顶部选择一个项目。</div>`;
      return;
    }
    try {
      const response = await fetch(`${API}?project=${encodeURIComponent(project)}`, { cache: "no-store" });
      const raw = await response.json();
      const payload = (raw && raw.ok === true && raw.data && typeof raw.data === "object") ? raw.data : raw;
      render(el, payload);
    } catch (err) {
      const body = el.querySelector("[data-agenthub-context-body]") || el;
      body.innerHTML = `<div class="s06-empty">读取失败：只读接口不可用（${esc(err && err.message)}）</div>`;
    }
  }

  function mountAll() {
    document.querySelectorAll("[data-agenthub-context]").forEach((el) => {
      if (el.dataset.s06Mounted === "1" && el.dataset.s06Project === currentProject(el)) return;
      el.dataset.s06Mounted = "1";
      el.dataset.s06Project = currentProject(el);
      load(el);
    });
  }

  window.AgentHubContextPanel = { mountAll, load, render };
  document.addEventListener("DOMContentLoaded", mountAll);
  const observer = new MutationObserver(() => mountAll());
  observer.observe(document.documentElement, { childList: true, subtree: true });
})();

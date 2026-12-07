/* AE03 手工协作台 — 前端。只和 /api/collab/* 说话，不碰任何外部窗口。 */
(function () {
  "use strict";

  var S = {
    token: "",
    boot: null,
    state: "",
    project: "",
    executor: "",
    priority: "",
    q: "",
    board: null,
    check: null,
    next: null,
    loading: false
  };

  function $(id) { return document.getElementById(id); }

  function esc(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function shortHash(value, n) {
    var text = String(value || "");
    return text ? text.slice(0, n || 12) : "—";
  }

  function qs(params) {
    var q = new URLSearchParams();
    Object.keys(params).forEach(function (key) {
      var v = params[key];
      if (v !== undefined && v !== null && v !== "") q.set(key, v);
    });
    return q.toString();
  }

  function apiGet(path, params) {
    var query = params ? qs(params) : "";
    return fetch(path + (query ? "?" + query : ""), { credentials: "same-origin" })
      .then(function (res) {
        return res.json().catch(function () {
          throw new Error("网关返回非 JSON（HTTP " + res.status + "）");
        });
      })
      .then(function (doc) {
        if (doc.ok === false) throw new Error((doc.error || doc.code || "请求失败") +
          (doc.code ? "（" + doc.code + "）" : ""));
        return doc.data || doc;
      });
  }

  function apiPost(action, payload) {
    return fetch("/api/collab/action", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-L05-Token": S.token },
      body: JSON.stringify({ action: action, payload: payload || {} })
    }).then(function (res) {
      return res.json().catch(function () { throw new Error("HTTP " + res.status); });
    }).then(function (doc) {
      if (doc.ok === false) {
        var err = new Error((doc.error || doc.code || "操作失败") +
          (doc.code ? "（" + doc.code + "）" : ""));
        err.code = doc.code || "";
        err.detail = doc.detail || {};
        throw err;
      }
      return doc.data || doc;
    });
  }

  function banner(html, kind) {
    var box = $("banner");
    if (!html) { box.innerHTML = ""; return; }
    box.innerHTML = '<div class="alert ' + (kind || "warn") + '">' + html + "</div>";
  }

  /* ------------------------------------------------------------- rendering */
  function renderKpis() {
    var board = S.board || {};
    var order = board.state_order || ["not_started", "in_progress", "waiting_dependency",
      "returned", "pending_acceptance", "closed"];
    var labels = board.state_labels || {};
    var counts = board.counts || {};
    $("kpis").innerHTML = order.map(function (key) {
      var active = S.state === key ? " active" : "";
      return '<button type="button" class="kpi' + active + '" data-state="' + esc(key) + '">' +
        "<b>" + esc(counts[key] || 0) + "</b><span>" + esc(labels[key] || key) + "</span></button>";
    }).join("");
    $("kpis").querySelectorAll(".kpi").forEach(function (node) {
      node.addEventListener("click", function () {
        var key = node.getAttribute("data-state");
        S.state = S.state === key ? "" : key;
        renderKpis();
        load();
      });
    });
  }

  function fillSelect(id, items, valueKey, labelKey, keepFirst) {
    var node = $(id);
    var current = node.value;
    var html = keepFirst ? '<option value="">' + esc(keepFirst) + "</option>" : "";
    html += items.map(function (item) {
      var v = typeof item === "string" ? item : item[valueKey];
      var l = typeof item === "string" ? item : item[labelKey];
      return '<option value="' + esc(v) + '">' + esc(l) + "</option>";
    }).join("");
    node.innerHTML = html;
    if (current) node.value = current;
  }

  function renderFilters() {
    var f = (S.board && S.board.facets) || { projects: [], executors: [] };
    fillSelect("project", f.projects || [], "id", "name", "全部项目");
    fillSelect("executor", f.executors || [], "name", "name", "全部执行者");
  }

  function stateChip(state, label) {
    return '<span class="chip ' + esc(state) + '">' + esc(label || state) + "</span>";
  }

  function rowHtml(row) {
    var flags = (row.flags || []).filter(function (f) { return f.severity !== "info"; });
    var flagTags = flags.slice(0, 2).map(function (f) {
      return '<span class="tag ' + (f.severity === "error" ? "err" : "warn") + '">' +
        esc(f.title) + "</span>";
    }).join("");
    var receipt = row.receipt || {};
    var receiptText = receipt.present
      ? ("通过 " + (receipt.verified || 0) + "/" + (receipt.total || 0) +
        (receipt.review && receipt.review.independent ? " · 有独立复审" : " · 无独立复审"))
      : "还没有回传";
    var depText = (row.depends_on && row.depends_on.length)
      ? "依赖 " + row.depends_on.join("、")
      : "无依赖";
    return '<div class="row" data-task="' + esc(row.task_id) + '" data-project="' +
      esc(row.project_id) + '" tabindex="0">' +
      '<div><div class="row-title"><span class="row-name">' + esc(row.title) + "</span>" +
      stateChip(row.state, row.state_label) + flagTags + "</div>" +
      '<div class="row-goal">' + esc(row.goal) + "</div>" +
      '<div class="row-meta">' +
      "<span>" + esc(row.project_name) + "</span>" +
      "<span>执行者 <i>" + esc(row.executor) + "</i></span>" +
      "<span>优先级 <i>" + esc(row.priority) + "</i></span>" +
      "<span>" + esc(row.mode_label) + "</span>" +
      "<span>" + esc(depText) + "</span>" +
      "<span>回传 <i>" + esc(receiptText) + "</i></span>" +
      (row.capability ? "<span>需要 <i>" + esc(row.capability) + "</i></span>" : "") +
      "</div></div>" +
      '<div class="row-right"><span class="row-act">' + esc(row.next.label) + " ›</span>" +
      (row.annotations && row.annotations.closed ? '<span class="tag">已标注关闭</span>' : "") +
      "</div></div>";
  }

  function renderRows() {
    var board = S.board || {};
    var rows = board.tasks || [];
    $("countHint").textContent = rows.length + " / " + (board.all_total || 0) + " 个任务" +
      (S.state ? "（状态：" + ((board.state_labels || {})[S.state] || S.state) + "）" : "");
    if (!rows.length) {
      $("rows").innerHTML = '<div class="empty">没有符合条件的任务。换个筛选，或者新建一个。</div>';
      return;
    }
    $("rows").innerHTML = rows.map(rowHtml).join("");
    $("rows").querySelectorAll(".row").forEach(function (node) {
      node.addEventListener("click", function () { openTask(node.getAttribute("data-task"),
        node.getAttribute("data-project")); });
      node.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter") openTask(node.getAttribute("data-task"),
          node.getAttribute("data-project"));
      });
    });
  }

  function renderGate() {
    var doc = S.check || {};
    var gate = $("gate");
    var items = doc.items || [];
    if (!doc.ok) {
      gate.className = "gate";
      $("gateTitle").textContent = "风险检查";
      $("gateCount").textContent = "";
      $("gateItems").innerHTML = '<div class="empty">' +
        esc(((S.board || {}).hint || "工作区未配置，无法检查。")) + "</div>";
      return;
    }
    var blocking = !!doc.blocking;
    gate.className = "gate" + (blocking ? " blocked" : "");
    $("gateTitle").textContent = blocking ? "有阻断项" : "没有阻断项";
    $("gateCount").textContent = (doc.counts.error || 0) + " 阻断 · " +
      (doc.counts.warning || 0) + " 提醒 · " + (doc.counts.info || 0) + " 说明";
    var shown = items.slice(0, 6);
    $("gateItems").innerHTML = shown.length ? shown.map(function (it) {
      return '<div class="item ' + esc(it.severity) + '"><b>' + esc(it.title) + "</b>" +
        "<span>" + esc(it.detail || "") + "</span>" +
        (it.tasks && it.tasks.length ? '<div class="refs">' + esc(it.tasks.join("、")) +
          (it.paths && it.paths.length ? " · " + esc(it.paths.slice(0, 2).join("、")) : "") +
          "</div>" : "") + "</div>";
    }).join("") : '<div class="empty">没有发现所有权、依赖或基线问题。</div>';
  }

  function renderNext() {
    var doc = S.next || {};
    if (!doc.ok) {
      $("nextBody").innerHTML = '<div class="empty">' + esc((S.board || {}).hint ||
        "工作区未配置。") + "</div>";
      return;
    }
    var items = doc.suggested || [];
    var body = items.length ? items.map(function (it) {
      return '<div class="next-card"><div class="top"><b>' + esc(it.title) + "</b>" +
        '<span class="tag">' + esc(it.priority) + "</span></div>" +
        '<div class="why">' + esc(it.project_name) + " · " + esc(it.reason || "") + "</div>" +
        (it.owned_files && it.owned_files.length
          ? '<div class="why mono">可写范围 ' + esc(it.owned_files.slice(0, 2).join("、")) +
            (it.owned_files.length > 2 ? " 等 " + it.owned_files.length + " 项" : "") + "</div>"
          : "") +
        '<div class="confirm-note">需要你确认后才派发；这里不会自动发出去。</div></div>';
    }).join("") : '<div class="empty">暂时没有可推荐的新任务。</div>';
    $("nextBody").innerHTML = body +
      '<div class="mono" style="margin-top:8px;color:#62748a">推荐器：' +
      esc(doc.decision || "SUGGEST_ONLY") + " · 自动派发 " +
      (doc.auto_dispatch ? "开" : "关") + " · 自动合并 " + (doc.auto_merge ? "开" : "关") +
      "</div>";
  }

  function renderWs() {
    var board = S.board || {};
    var ws = board.workspace || {};
    var info = (S.boot || {}).workspace || {};
    var tool = (S.boot || {}).tool || {};
    var rows = [
      ["工作区", info.root || ws.root || "未配置"],
      ["批次清单", (info.names || ws.names || []).join("、") || "—"],
      ["复用工具", tool.ok ? ("AC05 工具原样复用" + (tool.version ? " " + tool.version : "")) : "不可用"],
      ["Token 口径", "只有字符数；不发 tokenizer，不估算计费"],
      ["权限边界", "不派发、不合并、不审批；写入只有三处且都要确认"]
    ];
    $("wsBody").innerHTML = '<dl class="kv">' + rows.map(function (pair) {
      return "<dt>" + esc(pair[0]) + "</dt><dd>" + esc(pair[1]) + "</dd>";
    }).join("") + "</dl>";
  }

  /* ------------------------------------------------------------------ data */
  function load() {
    if (S.loading) return;
    S.loading = true;
    var params = {
      state: S.state, project: S.project, executor: S.executor,
      priority: S.priority, q: S.q
    };
    Promise.all([
      apiGet("/api/collab/overview", params),
      apiGet("/api/collab/check"),
      apiGet("/api/collab/next")
    ]).then(function (out) {
      S.board = out[0];
      S.check = out[1];
      S.next = out[2];
      var ws = $("ws");
      if (!S.board.ok) {
        ws.className = "pill bad";
        ws.textContent = "工作区未配置";
        banner(esc(S.board.hint || "请先配置协作工作区。") +
          " 这不是错误：控制台不会自己创建目录。", "warn");
        $("btnCreate").disabled = true;
      } else {
        ws.className = "pill ok";
        ws.textContent = S.board.root || "";
        banner("");
        $("btnCreate").disabled = false;
      }
      (S.board.errors || []).forEach(function (err) {
        banner("清单读取失败：" + esc(err.error), "err");
      });
      renderKpis();
      renderFilters();
      syncFilterInputs();
      renderRows();
      renderGate();
      renderNext();
      renderWs();
      applyDeepLink();
    }).catch(function (err) {
      banner("读取失败：" + esc(err.message), "err");
    }).then(function () { S.loading = false; });
  }

  /* ----------------------------------------------------------------- modal */
  function openModal(title, body, buttons, narrow) {
    $("modalTitle").textContent = title;
    $("modalBody").innerHTML = body;
    var modal = $("modal");
    modal.className = "modal" + (narrow ? " narrow" : "");
    var foot = $("modalFoot");
    foot.innerHTML = "";
    (buttons || []).forEach(function (btn) {
      var node = document.createElement("button");
      node.type = "button";
      node.className = "btn " + (btn.cls || "");
      node.textContent = btn.label;
      node.addEventListener("click", function () { btn.onClick(node); });
      foot.appendChild(node);
    });
    $("modalBack").className = "modal-back open";
  }

  function closeModal() {
    $("modalBack").className = "modal-back";
    $("modalBody").innerHTML = "";
    $("modalFoot").innerHTML = "";
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { return true; });
    }
    var area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(area);
    return Promise.resolve(ok);
  }

  function kv(pairs) {
    return '<dl class="kv">' + pairs.map(function (pair) {
      return "<dt>" + esc(pair[0]) + "</dt><dd>" + (pair[2] ? pair[1] : esc(pair[1])) + "</dd>";
    }).join("") + "</dl>";
  }

  function evidenceHtml(ev) {
    var layers = ev.layers || {};
    var order = ["EXECUTOR_CLAIM", "RAW_EVIDENCE", "INDEPENDENT_REVIEW"];
    var titles = { EXECUTOR_CLAIM: "执行者自述", RAW_EVIDENCE: "原始证据（本机重算）",
      INDEPENDENT_REVIEW: "独立复审" };
    var cols = order.map(function (key) {
      var layer = layers[key] || { count: 0, items: [], rule: "" };
      var empty = !layer.count;
      var items = (layer.items || []).slice(0, 6).map(function (it) {
        var text = it.subject || it.path || "";
        var value = it.value === undefined ? "" : JSON.stringify(it.value);
        if (value && value.length > 60) value = value.slice(0, 60) + "…";
        return "<li>" + esc(text) + (value ? " · " + esc(value) : "") + "</li>";
      }).join("");
      return '<div class="layer' + (empty ? " empty-layer" : "") + '">' +
        "<h4>" + esc(titles[key]) + "</h4>" +
        '<div class="rule">' + esc(layer.rule || "") + "</div>" +
        '<div class="count">' + (empty ? "缺失" : esc(layer.count) + " 条") + "</div>" +
        (items ? "<ul>" + items + "</ul>" : "") + "</div>";
    }).join("");
    return '<div class="cols3">' + cols + "</div>" +
      '<div class="mono" style="margin-top:8px">' + esc(ev.verdict_text || "") + "</div>";
  }

  function openTask(taskId, projectId) {
    apiGet("/api/collab/task", { task_id: taskId, project_id: projectId })
      .then(function (doc) {
        var row = doc.task || {};
        var rv = row.receipt || {};
        var ev = doc.evidence || {};
        var head = '<div class="row-title" style="margin-bottom:6px">' +
          "<b>" + esc(row.title) + "</b>" + stateChip(row.state, row.state_label) +
          '<span class="tag">' + esc(row.task_id) + "</span></div>" +
          '<div class="alert ' + (row.state === "closed" ? "warn" : "ok") + '">' +
          esc(row.state_hint) + "</div>";
        var facts = kv([
          ["项目", row.project_name],
          ["执行者", row.executor],
          ["优先级 / 风险", row.priority + " · " + row.risk],
          ["模式", row.mode_label],
          ["能力需求", row.capability || "未声明"],
          ["依赖", (row.depends_on || []).join("、") || "无"],
          ["可写范围", (row.write_scope || []).join("\n") || "无（回填任务只读）"],
          ["观察范围", (row.read_scope || []).join("\n") || "—"],
          ["任务包", row.pack_error ? "生成失败：" + row.pack_error : "生成正常"],
          ["最近回传", rv.present
            ? (rv.state + " · " + (rv.imported_at || "") + " · " + (rv.binding || ""))
            : "还没有"],
          ["交付摘要", rv.delivery_digest ? rv.delivery_digest : "—"],
          ["检查", rv.present ? (rv.checks_passed + "/" + rv.checks_total + " 项通过") : "—"],
          ["产品验收", rv.product_acceptance || "NOT_ASSERTED"]
        ]);
        var checks = (doc.receipt_checks || []).filter(function (c) { return !c.ok; });
        var checkList = checks.length ? '<div class="items" style="padding:0">' +
          checks.map(function (c) {
            return '<div class="item ' + (c.severity === "fatal" ? "error" : "warning") +
              '"><b>' + esc(c.code) + "</b><span>" + esc(c.detail || "") + "</span></div>";
          }).join("") + "</div>" : '<div class="empty">没有未通过的检查。</div>';
        var notes = (doc.annotations && doc.annotations.reviews || []).map(function (n) {
          return '<div class="item info"><b>复审标注 · ' + esc(n.reviewer) + "</b><span>" +
            esc(n.verdict || "") + " · " + esc(shortHash(n.sha256, 16)) + "</span>" +
            '<div class="refs">' + esc(n.path) + "</div></div>";
        }).join("");
        if (doc.annotations && doc.annotations.closed) {
          notes += '<div class="item warning"><b>已关闭</b><span>' +
            esc(doc.annotations.closed_reason) + "</span></div>";
        }
        var body = head + facts +
          "<h3 style='margin:16px 0 8px;font-size:13px'>三层证据（不合并）</h3>" +
          evidenceHtml(ev) +
          "<h3 style='margin:16px 0 8px;font-size:13px'>未通过的检查</h3>" + checkList +
          (notes ? "<h3 style='margin:16px 0 8px;font-size:13px'>人工标注</h3>" + notes : "");

        var buttons = [];
        var closeBtn = { label: "关闭窗口", cls: "", onClick: closeModal };
        if (row.state === "closed") {
          buttons.push({ label: "重新打开", cls: "btn-warn",
            onClick: function () { openReopen(row); } });
        } else if (row.state === "returned") {
          buttons.push({ label: "挂独立复审", cls: "btn-primary",
            onClick: function () { openReview(row); } });
          buttons.push({ label: "关闭任务", cls: "btn-danger",
            onClick: function () { openClose(row); } });
        } else if (row.state === "pending_acceptance") {
          buttons.push({ label: "确认关闭", cls: "btn-danger",
            onClick: function () { openClose(row); } });
        } else if (rv.present) {
          buttons.push({ label: "重新导入", cls: "btn-primary",
            onClick: function () { openImport(row); } });
          if (row.mode !== "backfill") {
            buttons.push({ label: "查看并复制提示词", cls: "",
              onClick: function () { previewPrompt(row.project_id, row.task_id); } });
          }
        } else {
          if (row.mode !== "backfill") {
            buttons.push({ label: "查看并复制提示词", cls: "btn-primary",
              onClick: function () { previewPrompt(row.project_id, row.task_id); } });
          }
          buttons.push({ label: "导入回传", cls: "btn-primary",
            onClick: function () { openImport(row); } });
        }
        buttons.push(closeBtn);
        openModal(row.title, body, buttons);
      })
      .catch(function (err) { banner("读取任务失败：" + esc(err.message), "err"); });
  }

  /* --------------------------------------------------------------- actions */
  function promptBody(doc, copied) {
    return '<div class="alert ' + (copied ? "ok" : "warn") + '">' +
      (copied ? "已复制到剪贴板。" : "先看一遍，再点下面的按钮复制。") +
      " 复制之后粘贴到一个新的 AI 对话里即可；这一步不会替你发送。</div>" +
      '<div class="mono">字符数 ' + esc(doc.chars) + " · Token " + esc(doc.tokens) +
      " · 预算 " + esc(doc.budget_chars) + " 字符 · 提示词指纹 " +
      esc(shortHash(doc.prompt_digest, 16)) + "</div>" +
      '<div class="mono" style="margin:6px 0 10px">' + esc(doc.token_note || "") + "</div>" +
      '<pre class="prompt">' + esc(doc.text) + "</pre>" +
      (doc.checks_ok ? "" : '<div class="alert warn">提示词自检未通过：' +
        esc((doc.failed_checks || []).join("、")) + "</div>") +
      '<div class="mono" style="margin-top:8px">本地文件：' + esc(doc.saved || "尚未保存") +
      "</div>";
  }

  function previewPrompt(projectId, taskId) {
    apiGet("/api/collab/prompt", { project_id: projectId, task_id: taskId })
      .then(function (doc) {
        openModal("任务提示词 · 先看再复制", promptBody(doc, false), [
          { label: "关闭窗口", cls: "", onClick: closeModal },
          { label: "保存并复制", cls: "btn-primary", onClick: function (node) {
            node.disabled = true;
            apiPost("prompt", { project_id: projectId, task_id: taskId,
              save: true, confirmed: true })
              .then(function (saved) {
                return copyText(saved.text).then(function (ok) {
                  openModal("任务提示词 · 已准备好", promptBody(saved, ok), [
                    { label: "完成", cls: "btn-primary", onClick: function () {
                      closeModal(); load();
                    } }]);
                  if (!ok) banner("浏览器拒绝了自动复制，请手动全选复制。", "warn");
                });
              })
              .catch(function (err) {
                node.disabled = false;
                banner("保存提示词失败：" + esc(err.message), "err");
              });
          } }]);
      })
      .catch(function (err) { banner("生成提示词失败：" + esc(err.message), "err"); });
  }

  function openImport(row) {
    var body = '<div class="field"><label>回传文件路径（本机绝对路径）</label>' +
      '<input id="impPath" placeholder="D:\\交付目录\\RESULT.json">' +
      '<div class="note">执行者把 RESULT.json 存到本机，把路径贴进来即可。也可以直接粘贴内容。</div></div>' +
      '<div class="field"><label>或者，粘贴 RESULT.json 内容</label>' +
      '<textarea id="impBody" placeholder="{ ... }"></textarea></div>' +
      '<div class="two"><div class="field"><label>报告文件路径（可选）</label>' +
      '<input id="impReport" placeholder="D:\\交付目录\\REPORT.md"></div>' +
      '<div class="field"><label>选项</label><div>' +
      '<label class="check"><input type="checkbox" id="impFreeze"> 声明了快照但还没归档时，自动冻结</label>' +
      '<label class="check"><input type="checkbox" id="impLive"> 允许使用活动工作区（不推荐）</label>' +
      "</div></div></div>" +
      '<div class="alert warn">导入只登记事实：会重算哈希、绑定基线，并写一条回执；它不批准、不合并、也不等于产品验收。</div>';
    openModal("导入回传 · " + row.title, body, [
      { label: "取消", cls: "", onClick: closeModal },
      { label: "导入并记录", cls: "btn-primary", onClick: function (node) {
        var path = $("impPath").value.trim();
        var text = $("impBody").value.trim();
        if (!path && !text) { banner("请先给一个路径，或粘贴 RESULT.json 内容。", "err"); return; }
        node.disabled = true;
        node.textContent = "导入中…";
        apiPost("import", {
          project_id: row.project_id, task_id: row.task_id,
          source_path: path, content: path ? null : text,
          report_path: $("impReport").value.trim(),
          freeze: $("impFreeze").checked, allow_live: $("impLive").checked,
          confirmed: true
        }).then(function (doc) {
          var fatal = (doc.fatal || []).join("、");
          var checks = (doc.checks_failed || []).map(function (c) {
            return '<div class="item ' + (c.severity === "fatal" ? "error" : "warning") +
              '"><b>' + esc(c.code) + "</b><span>" + esc(c.detail || "") + "</span></div>";
          }).join("");
          openModal("导入结果 · " + row.title,
            '<div class="alert ' + (doc.success ? "ok" : "err") + '">' +
            (doc.success ? "已导入，回执已记录。" : "导入被拒，原文件没有改动。") +
            "</div>" + kv([
              ["回执编号", doc.receipt_id],
              ["回执状态", doc.state],
              ["执行者声明", doc.status_declared + "（" + doc.status_class + "）"],
              ["基线绑定", doc.binding],
              ["交付摘要", doc.delivery_digest],
              ["可复算证据", (doc.facts && doc.facts.VERIFIED_EVIDENCE || 0) + " 件"],
              ["阻断原因", fatal || "无"],
              ["产品验收", doc.product_acceptance]
            ]) + (checks ? "<h3 style='margin:12px 0 6px;font-size:13px'>未通过的检查</h3><div class='items' style='padding:0'>" + checks + "</div>" : "") +
            '<div class="mono" style="margin-top:8px">' + esc(doc.authority || "") + "</div>",
            [{ label: "回到任务", cls: "btn-primary", onClick: function () {
              closeModal(); load(); openTask(row.task_id, row.project_id);
            } }]);
        }).catch(function (err) {
          node.disabled = false;
          node.textContent = "导入并记录";
          banner("导入失败：" + esc(err.message), "err");
        });
      } }]);
  }

  function openReview(row) {
    var body = '<div class="field"><label>复审报告路径</label>' +
      '<input id="revPath" placeholder="D:\\...\\REVIEW.md"></div>' +
      '<div class="two"><div class="field"><label>复审人</label>' +
      '<input id="revBy" placeholder="必须是没参与实现的人"></div>' +
      '<div class="field"><label>结论</label><select id="revVerdict">' +
      '<option value="">未判定</option><option value="ALLOW">通过</option>' +
      '<option value="BLOCK">有问题</option></select></div></div>' +
      '<div class="alert warn">挂复审只是指向一份现存文件并记录哈希；它不是审批记录，也不会自动放行。</div>';
    openModal("挂独立复审 · " + row.title, body, [
      { label: "取消", cls: "", onClick: closeModal },
      { label: "记录复审", cls: "btn-primary", onClick: function (node) {
        node.disabled = true;
        apiPost("review-attach", {
          project_id: row.project_id, task_id: row.task_id,
          path: $("revPath").value.trim(), reviewer: $("revBy").value.trim(),
          verdict: $("revVerdict").value, independent: true, confirmed: true
        }).then(function (doc) {
          closeModal(); load();
          banner("已记录复审标注：" + esc(shortHash(doc.annotation.sha256, 16)), "ok");
        }).catch(function (err) {
          node.disabled = false;
          banner("记录失败：" + esc(err.message), "err");
        });
      } }]);
  }

  function openClose(row) {
    var body = '<div class="field"><label>关闭原因（会写进清单，至少 4 个字）</label>' +
      '<textarea id="closeReason" placeholder="例如：回填登记已完成，不再跟进；本次关闭不放行任何变更"></textarea></div>' +
      '<div class="alert warn">关闭是本地标注：不撤销回执、不构成验收，也不会改变任何文件。</div>';
    openModal("关闭任务 · " + row.title, body, [
      { label: "取消", cls: "", onClick: closeModal },
      { label: "确认关闭", cls: "btn-danger", onClick: function (node) {
        node.disabled = true;
        apiPost("task-close", { project_id: row.project_id, task_id: row.task_id,
          reason: $("closeReason").value.trim(), confirmed: true })
          .then(function () { closeModal(); load(); banner("已标注关闭。", "ok"); })
          .catch(function (err) {
            node.disabled = false;
            banner("关闭失败：" + esc(err.message), "err");
          });
      } }]);
  }

  function openReopen(row) {
    var body = '<div class="field"><label>重新打开的原因</label>' +
      '<textarea id="reopenReason" placeholder="需要继续跟进"></textarea></div>';
    openModal("重新打开 · " + row.title, body, [
      { label: "取消", cls: "", onClick: closeModal },
      { label: "重新打开", cls: "btn-warn", onClick: function (node) {
        node.disabled = true;
        apiPost("task-reopen", { project_id: row.project_id, task_id: row.task_id,
          reason: $("reopenReason").value.trim(), confirmed: true })
          .then(function () { closeModal(); load(); banner("已重新打开。", "ok"); })
          .catch(function (err) {
            node.disabled = false;
            banner("操作失败：" + esc(err.message), "err");
          });
      } }]);
  }

  function openCreate() {
    var projects = ((S.board || {}).facets || {}).projects || [];
    var options = projects.map(function (p) {
      return '<option value="' + esc(p.id) + '">' + esc(p.name) + "</option>";
    }).join("");
    var body = '<div class="two"><div class="field"><label>所属项目</label>' +
      '<select id="cProject">' + options + "</select></div>" +
      '<div class="field"><label>执行者（人工选择）</label>' +
      '<input id="cExecutor" placeholder="例如：DeepSeek / OpenCode / WorkBuddy"></div></div>' +
      '<div class="field"><label>标题</label><input id="cTitle" placeholder="一句话说明要做什么"></div>' +
      '<div class="field"><label>目标（至少 10 个字）</label>' +
      '<textarea id="cGoal" placeholder="做到什么算完成？写给一个完全不了解背景的 AI 看。"></textarea></div>' +
      '<div class="three"><div class="field"><label>优先级</label><select id="cPriority">' +
      '<option>P0</option><option>P1</option><option selected>P2</option><option>P3</option>' +
      "</select></div>" +
      '<div class="field"><label>能力需求</label><input id="cCap" placeholder="例如：前端界面"></div>' +
      '<div class="field"><label>风险</label><select id="cRisk">' +
      '<option value="low">low</option><option value="medium" selected>medium</option>' +
      '<option value="high">high</option><option value="critical">critical</option>' +
      "</select></div></div>" +
      '<div class="two"><div class="field"><label>可写范围（每行一个，相对项目根）</label>' +
      '<textarea id="cOwned" placeholder="lab/v042_preparation/某某/**"></textarea>' +
      '<div class="note">只给这一个任务该写的目录；写太宽会被拒绝。</div></div>' +
      '<div class="field"><label>只读基线 / 输入（每行一个，开工前的状态）</label>' +
      '<textarea id="cBase" placeholder="lab/.../baseline/README.md"></textarea></div></div>' +
      '<div class="two"><div class="field"><label>依赖任务（逗号分隔，可空）</label>' +
      '<input id="cDeps" placeholder="M-1, M-2"></div>' +
      '<div class="field"><label>验收项（每行一条）</label>' +
      '<textarea id="cAccept" placeholder="文件存在&#10;测试通过"></textarea></div></div>' +
      '<div class="alert warn">创建只是往现有批次清单里加一条声明：不派发、不建审批、不占文件。</div>';
    openModal("新建手工协作任务", body, [
      { label: "取消", cls: "", onClick: closeModal },
      { label: "创建任务", cls: "btn-primary", onClick: function (node) {
        var lines = function (id) {
          return $(id).value.split(/\r?\n|,/).map(function (s) { return s.trim(); })
            .filter(Boolean);
        };
        var spec = {
          project_id: $("cProject").value,
          title: $("cTitle").value.trim(),
          goal: $("cGoal").value.trim(),
          executor: $("cExecutor").value.trim(),
          priority: $("cPriority").value,
          capability: $("cCap").value.trim(),
          risk: $("cRisk").value,
          owned_files: lines("cOwned"),
          baseline_paths: lines("cBase"),
          depends_on: lines("cDeps"),
          acceptance: lines("cAccept"),
          confirmed: true
        };
        node.disabled = true;
        node.textContent = "创建中…";
        apiPost("task-create", spec).then(function (doc) {
          closeModal(); load();
          banner("已创建 " + esc(doc.task_id) + (doc.warnings && doc.warnings.length
            ? "（" + esc(doc.warnings.join("；")) + "）" : "") + "。下一步：复制提示词交给执行者。",
            "ok");
        }).catch(function (err) {
          node.disabled = false;
          node.textContent = "创建任务";
          var detail = (err.detail && err.detail.problems || []).map(function (p) {
            return p.message;
          }).join("；");
          banner("创建失败：" + esc(err.message) + (detail ? " — " + esc(detail) : ""), "err");
        });
      } }]);
  }

  /* ---------------------------------------------------------------- 深链接 */
  var linked = false;

  function applyUrlFilters() {
    var params = new URLSearchParams(window.location.search);
    var state = params.get("state") || "";
    if (state) S.state = state;
    var project = params.get("project") || "";
    if (project) S.project = project;
    var executor = params.get("executor") || "";
    if (executor) S.executor = executor;
    var priority = params.get("priority") || "";
    if (priority) S.priority = priority;
    var query = params.get("q") || "";
    if (query) S.q = query;
  }

  function syncFilterInputs() {
    $("project").value = S.project;
    $("executor").value = S.executor;
    $("priority").value = S.priority;
    $("q").value = S.q;
  }

  function applyDeepLink() {
    if (linked) return;
    linked = true;
    var params = new URLSearchParams(window.location.search);
    var taskId = params.get("task") || "";
    var projectId = params.get("project") || "";
    var view = params.get("view") || "";
    if (!taskId) {
      if (view === "create") openCreate();
      return;
    }
    if (view === "prompt") { previewPrompt(projectId, taskId); return; }
    if (view === "import") {
      apiGet("/api/collab/task", { task_id: taskId, project_id: projectId })
        .then(function (doc) { openImport(doc.task || {}); })
        .catch(function (err) { banner("读取任务失败：" + esc(err.message), "err"); });
      return;
    }
    openTask(taskId, projectId);
  }

  /* ------------------------------------------------------------------- init */
  function bind() {
    $("refresh").addEventListener("click", function () { load(); });
    $("clear").addEventListener("click", function () {
      S.state = ""; S.project = ""; S.executor = ""; S.priority = ""; S.q = "";
      $("project").value = ""; $("executor").value = ""; $("priority").value = "";
      $("q").value = "";
      renderKpis(); load();
    });
    $("project").addEventListener("change", function (ev) {
      S.project = ev.target.value; load();
    });
    $("executor").addEventListener("change", function (ev) {
      S.executor = ev.target.value; load();
    });
    $("priority").addEventListener("change", function (ev) {
      S.priority = ev.target.value; load();
    });
    var timer = null;
    $("q").addEventListener("input", function (ev) {
      clearTimeout(timer);
      var value = ev.target.value.trim();
      timer = setTimeout(function () { S.q = value; load(); }, 260);
    });
    $("btnCreate").addEventListener("click", openCreate);
    $("modalClose").addEventListener("click", closeModal);
    $("modalBack").addEventListener("click", function (ev) {
      if (ev.target === $("modalBack")) closeModal();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closeModal();
    });
  }

  function boot() {
    bind();
    /* AE03：链接可以带筛选（?state=returned&project=...&q=...），
       从别的页面跳进来时不用先手动点一遍。非法值忽略，交给后端过滤。 */
    var initial = new URLSearchParams(window.location.search);
    ["state", "project", "executor", "priority", "q"].forEach(function (key) {
      var value = initial.get(key);
      if (value) S[key] = value;
    });
    var meta = document.querySelector('meta[name="l05-state-token"]');
    var injected = meta ? String(meta.getAttribute("content") || "") : "";
    if (injected && injected.indexOf("__L05") !== 0) S.token = injected;
    var ready = S.token
      ? Promise.resolve()
      : apiGet("/api/l05/bootstrap").then(function (doc) {
        S.boot = doc;
        S.token = (doc.security || {}).state_token || "";
      }).catch(function (err) {
        banner("无法读取面板会话令牌：" + esc(err.message) +
          "（只读浏览可以，写入会失败）", "warn");
      });
    ready.then(function () {
      applyUrlFilters();
      apiGet("/api/collab/state").then(function (doc) {
        S.boot = Object.assign({}, S.boot || {}, doc);
        renderWs();
      }).catch(function () { /* overview 会给出同样的信息 */ });
      load();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();

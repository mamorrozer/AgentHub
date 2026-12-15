/* S09 board: fetch a read-only snapshot, render it, never write. */
(function () {
  "use strict";

  var SOURCES = ["/api/v04/devops/snapshot", "/api/snapshot", "./data/snapshot.json"];

  function esc(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function short(hash, n) {
    return hash ? String(hash).slice(0, n || 12) : "—";
  }

  function pill(text, tone) {
    return '<span class="pill ' + (tone || "") + '">' + esc(text) + "</span>";
  }

  function toneFor(status) {
    var s = String(status || "").toUpperCase();
    if (!s || s === "NONE" || s === "DRAFT") return "";
    if (/PASS|COMPLETED|READY|MERGED|OK/.test(s)) return "ok";
    if (/FAIL|BLOCKED|CONFLICT|VIOLATION|MISMATCH/.test(s)) return "bad";
    if (/CANCEL|EXCLUD|SUPERSED|WAIT|REUSED/.test(s)) return "warn";
    return "info";
  }

  function render(doc) {
    var project = doc.project || {};
    var status = project.status || "UNKNOWN";

    document.getElementById("project-line").textContent =
      (project.title || "S09") + " · " + (project.goal_id || "—") +
      " · 基线 " + short(project.baseline_digest, 12) +
      " · " + (project.baseline_files || 0) + " 文件";
    var badge = document.getElementById("status-badge");
    badge.textContent = status;
    badge.className = "badge " + toneFor(status);

    var counts = doc.conflict_summary || {};
    var plan = doc.merge_plan || {};
    var tests = plan.tests || {};
    var stats = [
      ["模块", (doc.tasks || []).length],
      ["候选补丁", (doc.patches || []).length],
      ["冲突", (counts.errors || 0) + " <small>错误 / " + (counts.warnings || 0) + " 警告</small>"],
      ["合并计划", plan.status || "—"],
      ["合成测试", (tests.passed || 0) + " / " + (tests.ran || 0) + " <small>通过</small>"],
      ["发行文件", (doc.release || {}).files || 0]
    ];
    document.getElementById("stats").innerHTML = stats.map(function (row) {
      return '<div class="stat"><div class="k">' + esc(row[0]) +
        '</div><div class="v">' + row[1] + "</div></div>";
    }).join("");

    var taskRows = (doc.tasks || []).map(function (t) {
      return "<tr>" +
        '<td class="mono">' + esc(t.task_id) + "</td>" +
        "<td>" + esc(t.module_id) + "</td>" +
        "<td>" + esc(t.owner) + "</td>" +
        "<td>" + esc(t.stage) + "</td>" +
        '<td class="mono">' + esc(t.workspace) + "<br>" +
        pill(t.workspace_exists ? "已建" : "缺失", t.workspace_exists ? "ok" : "warn") + "</td>" +
        '<td class="mono">' + esc(t.patch_id || "—") + "<br>" +
        pill(t.patch_status, toneFor(t.patch_status)) + "</td>" +
        "<td>" + pill(t.test || "未测", toneFor(t.test)) + "</td>" +
        "</tr>";
    }).join("");
    document.getElementById("task-rows").innerHTML =
      taskRows || '<tr><td colspan="7" class="empty">无任务</td></tr>';

    var patchRows = (doc.patches || []).map(function (p) {
      return "<tr>" +
        '<td class="mono">' + esc(p.patch_id) + "</td>" +
        "<td>" + esc(p.task_id) + "</td>" +
        "<td>" + esc(p.author) + "</td>" +
        "<td>" + pill(p.status, toneFor(p.status)) + "</td>" +
        "<td>" + pill(p.test || "未测", toneFor(p.test)) + "</td>" +
        '<td class="mono">' + (p.files || []).map(esc).join("<br>") + "</td>" +
        '<td class="mono">' + esc(short(p.diff_sha256, 16)) + "</td>" +
        "</tr>";
    }).join("");
    document.getElementById("patch-rows").innerHTML =
      patchRows || '<tr><td colspan="7" class="empty">无补丁</td></tr>';

    document.getElementById("conflict-line").textContent =
      (counts.ok ? "无阻塞" : "存在阻塞") + " · " + (counts.errors || 0) + " 错误";
    var conflicts = (doc.conflicts || []).map(function (c) {
      return "<li>" + pill(c.kind || "?", toneFor(c.kind)) + " " +
        '<span class="mono">' + esc(c.patch_id || c.task_id || "") + "</span>" +
        '<div class="meta">' + esc(c.detail || c.message || "") + "</div></li>";
    }).join("");
    document.getElementById("conflict-list").innerHTML =
      conflicts || '<li class="empty">无冲突记录</li>';

    document.getElementById("plan-line").textContent =
      (plan.plan_id || "—") + " · 集成者 " + (plan.integrator || "未指派");
    var order = (plan.order || []).map(function (id, index) {
      return '<li><span class="mono">' + esc(id) + "</span></li>";
    }).join("");
    document.getElementById("order-list").innerHTML =
      order || '<li class="empty">尚无合并计划</li>';

    var excluded = (plan.excluded || []).map(function (row) {
      return '<li class="mono">' + esc(row.task_id) + " " +
        pill(row.status, toneFor(row.status)) +
        '<div class="meta">' + esc(row.reason) + "</div></li>";
    }).join("");
    document.getElementById("excluded-box").innerHTML = excluded
      ? '<div class="hint" style="margin:10px 0 6px">被排除</div><ul class="list">' +
        excluded + "</ul>"
      : "";

    var rel = doc.release || {};
    var pre = doc.preflight || {};
    var life = doc.lifecycle || {};
    var gates = plan.gates || {};
    var kvRows = [
      ["发行目录", rel.dir],
      ["写入者", rel.writer],
      ["发行摘要", rel.digest],
      ["门执行器", rel.gate_executor],
      ["发行前检查", (pre.ok ? "通过" : "未通过") + " · " + (pre.findings || 0) + " 项 / " + (pre.targets || 0) + " 目标"],
      ["冻结阶段", (life.frozen || []).join(", ") || "无"],
      ["门控", Object.keys(gates).map(function (k) {
        return k + "=" + (gates[k] ? "通过" : "未通过");
      }).join(" · ") || "—"]
    ];
    document.getElementById("release-kv").innerHTML = kvRows.map(function (row) {
      return '<div class="k">' + esc(row[0]) + '</div><div class="v mono">' +
        esc(row[1] || "—") + "</div>";
    }).join("");

    document.getElementById("generated").textContent =
      "快照 " + (doc.generated_at || "—");
  }

  function load(index) {
    index = index || 0;
    if (index >= SOURCES.length) {
      document.getElementById("project-line").textContent = "无法加载快照";
      document.getElementById("project-line").className = "sub err";
      return;
    }
    fetch(SOURCES[index], { cache: "no-store" })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.json();
      })
      .then(function (doc) { return (doc && doc.ok === true && doc.data && typeof doc.data === "object") ? doc.data : doc; })
      .then(render)
      .catch(function () { load(index + 1); });
  }

  document.getElementById("refresh").addEventListener("click", function () { load(0); });
  load(0);
})();

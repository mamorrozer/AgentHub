# -*- coding: utf-8 -*-
"""Console component payload: project history, decisions, conflicts, sizes.

The payload is the contract; the HTML page and the JS component are two renderers
of the same JSON.  No action endpoint is exposed here: this is a read-only view,
so a UI bug cannot approve a task or grant a budget.
"""
from __future__ import annotations

import html
import json
from pathlib import Path

from . import config as C
from . import store as store_mod
from .util import human_bytes, now_iso, short_sha


def build(store: store_mod.ContextStore, *, pack_limit: int = 8) -> dict:
    snapshot = store.load_snapshot()
    summary = snapshot.get("summary") or {}
    history = store.history()
    metrics = store.metrics()
    tokens = [m.get("tokens") for m in metrics if m.get("tokens") not in (None, "", C.TOKEN_UNKNOWN)]
    actual_tokens = int(sum(tokens)) if tokens else C.TOKEN_UNKNOWN

    last_pack = metrics[-1] if metrics else {}
    chars = int((last_pack.get("sizes") or {}).get("packed_chars", 0) or 0)
    est = _estimate_from_metrics(last_pack)

    return {
        "schema": C.SCHEMA_PANEL,
        "generated_at": now_iso(),
        "project": snapshot.get("project") or {},
        "version": snapshot.get("current_version") or {},
        "input_digest": snapshot.get("input_digest") or "",
        "counts": snapshot.get("counts") or {},
        "history": [
            {
                "rev": row.get("rev"),
                "at": row.get("at"),
                "version": (row.get("version") or {}).get("label", ""),
                "input_digest": short_sha(row.get("input_digest", "")),
                "claims": (row.get("counts") or {}).get("active"),
                "conflicts": (row.get("counts") or {}).get("conflicts"),
                "conflict_list": row.get("conflicts") or [],
            }
            for row in history[-20:]
        ],
        "decisions": summary.get("DECISIONS") or [],
        "issues": summary.get("KNOWN_ISSUES") or [],
        "next_actions": summary.get("NEXT_ACTIONS") or [],
        "packs": [
            {
                "pack_id": m.get("pack_id"), "kind": m.get("kind"), "mode": m.get("mode"),
                "packed_chars": (m.get("sizes") or {}).get("packed_chars"),
                "raw_chars": (m.get("sizes") or {}).get("raw_chars"),
                "ratio": (m.get("sizes") or {}).get("ratio"),
                "estimated_tokens": m.get("estimated_tokens_range"),
                "tokens": m.get("tokens"),
                "at": m.get("at"),
            }
            for m in metrics[-pack_limit:]
        ],
        "size_view": {
            "chars": chars,
            "chars_label": "实际字符数（本地测量）",
            "estimated_tokens": est,
            "estimated_tokens_label": "估算 Token（区间，非计量）",
            "actual_tokens": actual_tokens,
            "actual_tokens_label": "实际 Token（仅计量回执）",
            "difference_note": ("字符是实测；估算是按 2.2–4.0 字符/Token 的粗区间；"
                                "实际 Token 只有 tokenizer 或计费回执才算。三者不可互相替代。"),
            "bytes": int((last_pack.get("sizes") or {}).get("packed_bytes", 0) or 0),
            "raw_chars": int((last_pack.get("sizes") or {}).get("raw_chars", 0) or 0),
        },
        "source_health": {
            "sources": len(summary.get("sources") or []),
            "by_kind": _by_kind(summary.get("sources") or []),
            "notes": (summary.get("scan") or {}).get("notes") or [],
        },
    }


def _estimate_from_metrics(row: dict) -> dict:
    est = row.get("estimated_tokens_range")
    if isinstance(est, dict):
        return est
    return {"kind": "RANGE", "low": 0, "high": 0, "basis": "NO_PACK_YET"}


def _by_kind(sources: list[dict]) -> dict:
    out: dict[str, int] = {}
    for src in sources:
        out[src.get("kind", "other")] = out.get(src.get("kind", "other"), 0) + 1
    return dict(sorted(out.items()))


def to_text(payload: dict) -> str:
    counts = payload.get("counts") or {}
    size = payload.get("size_view") or {}
    lines = [
        "AgentHub 项目上下文面板 (S06)",
        "project: %s" % (payload.get("project") or {}).get("name"),
        "version: %s   input: %s" % (
            (payload.get("version") or {}).get("label") or "UNVERSIONED",
            short_sha(payload.get("input_digest", ""))),
        "",
        "counts: sources=%s active=%s verified=%s report=%s conflicts=%s high=%s" % (
            counts.get("sources"), counts.get("active"), counts.get("verified"),
            counts.get("executor_report"), counts.get("conflicts"), counts.get("conflicts_high")),
        "",
        "sizes: chars=%s raw=%s (%s)  est_tokens=%s-%s  actual_tokens=%s" % (
            size.get("chars"), size.get("raw_chars"), human_bytes(size.get("bytes", 0)),
            (size.get("estimated_tokens") or {}).get("low"),
            (size.get("estimated_tokens") or {}).get("high"),
            size.get("actual_tokens")),
        "",
        "实际字符数（本地测量）: %s" % size.get("chars"),
        "估算 Token（区间，非计量）: %s–%s（%s）" % (
            (size.get("estimated_tokens") or {}).get("low"),
            (size.get("estimated_tokens") or {}).get("high"),
            (size.get("estimated_tokens") or {}).get("basis")),
        "实际 Token（仅计量回执）: %s" % size.get("actual_tokens"),
        "",
        "history:",
    ]
    for row in payload.get("history") or []:
        lines.append("  r%s  %s  v=%s  claims=%s  conflicts=%s  %s" % (
            row.get("rev"), row.get("at"), row.get("version"), row.get("claims"),
            row.get("conflicts"), row.get("input_digest")))
    lines.append("")
    lines.append("decisions:")
    for item in payload.get("decisions") or []:
        lines.append("  - [%s] %s (%s)" % (item.get("status"), item.get("title"), item.get("version")))
    lines.append("")
    lines.append("conflicts / issues:")
    for item in (payload.get("issues") or [])[:12]:
        lines.append("  - [%s] %s %s" % (item.get("severity"), item.get("code"), item.get("subject")))
    lines.append("")
    lines.append("note: " + (size.get("difference_note") or ""))
    return "\n".join(lines) + "\n"


def to_html(payload: dict) -> str:
    counts = payload.get("counts") or {}
    size = payload.get("size_view") or {}
    project = payload.get("project") or {}
    version = payload.get("version") or {}
    est = size.get("estimated_tokens") or {}

    history_rows = "".join(
        "<tr><td>r%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td><code>%s</code></td></tr>"
        % (r.get("rev"), html.escape(str(r.get("at", ""))), html.escape(str(r.get("version", ""))),
           r.get("claims"), r.get("conflicts"), html.escape(str(r.get("input_digest", ""))))
        for r in payload.get("history") or [])
    decision_rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td><code>%s</code></td></tr>"
        % (html.escape(str(d.get("status"))), html.escape(str(d.get("title"))),
           html.escape(str(d.get("class"))), html.escape(str(d.get("version"))),
           html.escape(str(d.get("ref"))))
        for d in payload.get("decisions") or [])
    issue_rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
        % (html.escape(str(i.get("severity"))), html.escape(str(i.get("code"))),
           html.escape(str(i.get("subject"))), html.escape(str(i.get("summary"))))
        for i in (payload.get("issues") or [])[:20])
    pack_rows = "".join(
        "<tr><td><code>%s</code></td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
        % (html.escape(str(p.get("pack_id"))), html.escape(str(p.get("kind"))),
           html.escape(str(p.get("mode"))), p.get("packed_chars"), p.get("raw_chars"),
           html.escape(str(p.get("tokens"))))
        for p in payload.get("packs") or [])

    template = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AgentHub 项目上下文面板</title>
<style>
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:24px;color:#16181d;background:#fff}
h1{font-size:18px;margin:0 0 4px}.sub{color:#666;font-size:12px;margin-bottom:18px}
table{border-collapse:collapse;width:100%;font-size:13px;margin-top:6px}
th,td{border-bottom:1px solid #e6e8ec;padding:7px 6px;text-align:left;vertical-align:top}
th{background:#f5f6f8;font-weight:600}code{font-size:12px;color:#444}
.cards{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:12px}
.card{border:1px solid #e6e8ec;border-radius:8px;padding:12px 14px}
.card .num{font-size:22px;font-weight:650;margin:4px 0}.card .lbl{font-size:12px;color:#666}
.box{border:1px solid #e6e8ec;border-radius:8px;padding:12px 16px;margin-top:18px}
.box h2{font-size:14px;margin:0 0 8px}.muted{color:#777;font-size:12px}
</style></head><body>
<h1>AgentHub 项目上下文面板（S06）</h1>
<div class="sub">$project_name &middot; $version_label &middot; input <code>$digest_short</code> &middot; $generated_at</div>
<div class="cards">
  <div class="card"><div class="lbl">实际字符数（本地测量）</div><div class="num">$chars</div><div class="muted">raw $raw_chars &middot; $bytes_h</div></div>
  <div class="card"><div class="lbl">估算 Token（区间，非计量）</div><div class="num">$est_low–$est_high</div><div class="muted">$est_basis</div></div>
  <div class="card"><div class="lbl">实际 Token（仅计量回执）</div><div class="num">$actual_tokens</div><div class="muted">没有回执就是 UNKNOWN</div></div>
</div>
<div class="box"><h2>三者区别</h2><div class="muted">$difference_note</div></div>
<div class="box"><h2>计数</h2>
<table><thead><tr><th>源文件</th><th>当前 claims</th><th>已验证</th><th>执行者报告</th><th>冲突</th><th>高优先级</th></tr></thead>
<tbody><tr><td>$n_sources</td><td>$n_active</td><td>$n_verified</td><td>$n_report</td><td>$n_conflicts</td><td>$n_high</td></tr></tbody></table></div>
<div class="box"><h2>版本历史</h2><table><thead><tr><th>rev</th><th>时间</th><th>版本</th><th>claims</th><th>冲突</th><th>输入</th></tr></thead><tbody>$history</tbody></table></div>
<div class="box"><h2>决策记录</h2><table><thead><tr><th>状态</th><th>决策</th><th>类别</th><th>版本</th><th>证据</th></tr></thead><tbody>$decisions</tbody></table></div>
<div class="box"><h2>冲突与已知问题</h2><table><thead><tr><th>级别</th><th>代码</th><th>主题</th><th>摘要</th></tr></thead><tbody>$issues</tbody></table></div>
<div class="box"><h2>最近上下文包</h2><table><thead><tr><th>pack</th><th>kind</th><th>mode</th><th>字符</th><th>raw</th><th>实际 Token</th></tr></thead><tbody>$packs</tbody></table></div>
</body></html>
"""
    from string import Template

    return Template(template).safe_substitute(
        project_name=html.escape(str(project.get("name", ""))),
        version_label=html.escape(str(version.get("label") or "UNVERSIONED")),
        digest_short=html.escape(short_sha(payload.get("input_digest", ""))),
        generated_at=html.escape(str(payload.get("generated_at", ""))),
        chars=size.get("chars", 0),
        raw_chars=size.get("raw_chars", 0),
        bytes_h=human_bytes(size.get("bytes", 0)),
        est_low=est.get("low", 0),
        est_high=est.get("high", 0),
        est_basis=html.escape(str(est.get("basis", ""))),
        actual_tokens=size.get("actual_tokens", C.TOKEN_UNKNOWN),
        difference_note=html.escape(str(size.get("difference_note", ""))),
        n_sources=counts.get("sources", 0),
        n_active=counts.get("active", 0),
        n_verified=counts.get("verified", 0),
        n_report=counts.get("executor_report", 0),
        n_conflicts=counts.get("conflicts", 0),
        n_high=counts.get("conflicts_high", 0),
        history=history_rows,
        decisions=decision_rows or "<tr><td colspan='5'>无</td></tr>",
        issues=issue_rows or "<tr><td colspan='4'>无</td></tr>",
        packs=pack_rows or "<tr><td colspan='6'>尚无上下文包</td></tr>",
    )


def write(store: store_mod.ContextStore, out_dir: str | Path | None = None) -> dict:
    payload = build(store)
    out = Path(out_dir) if out_dir else store.dir / "panel"
    out.mkdir(parents=True, exist_ok=True)
    (out / "context_panel.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                                            encoding="utf-8")
    (out / "context_panel.txt").write_text(to_text(payload), encoding="utf-8")
    (out / "context_panel.html").write_text(to_html(payload), encoding="utf-8")
    return {"schema": C.SCHEMA_PANEL + ".write", "out_dir": str(out),
            "files": [str(out / "context_panel.json"), str(out / "context_panel.txt"),
                      str(out / "context_panel.html")], "payload": payload}

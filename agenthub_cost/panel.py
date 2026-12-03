# -*- coding: utf-8 -*-
"""A small cost panel: known usage, UNKNOWN, estimate, and the bill boundary.

The panel is a rendering of :mod:`agenthub_cost.meter` plus the bucket audit.
It writes JSON (machine readable), HTML (a single self-contained page) and a
plain-text table (terminal).  It never invents a number.
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path

from . import buckets, labels, meter, policy as policy_mod

SCHEMA = "agenthub.cost_mode.panel/1"


def build(project, *, policy=None, launch_root=None, root=None) -> dict:
    project = Path(project).resolve()
    policy = policy or policy_mod.load(project)
    snapshot = meter.quota_snapshot(project)
    usage = meter.collect(project, policy=policy, launch_root=launch_root, root=root)
    audit = buckets.inspect(snapshot, policy, sessions=_sessions(project))
    estimate = meter.estimate_total(usage)
    return {
        "schema": SCHEMA,
        "generated_for": str(project),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "policy": policy_mod.describe(policy),
        "units": {
            "launch": "worker process starts",
            "provider_request": "vendor HTTP requests",
            "token": "input/output/cache tokens",
            "bill": "money actually invoiced",
        },
        "meter": usage,
        "estimate": estimate,
        "buckets": audit,
        "boundaries": [
            "launch != provider_request: one CLI launch can send zero or many requests",
            "provider_request != token: one request can carry any number of tokens",
            "token != bill: a subscription may bill per seat, not per token",
            "bill is UNKNOWN until an owner imports the provider statement",
        ],
        "headline": _headline(usage, estimate, audit),
    }


def _sessions(project) -> dict:
    path = project / ".agenthub_personal" / "sessions" / "client_sessions.json"
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


def _fmt(unit) -> str:
    if unit.get("value") is None:
        return "UNKNOWN (%s)" % unit.get("basis", labels.UNKNOWN)
    value = unit["value"]
    if isinstance(value, float):
        value = "%.4f" % value
    return "%s (%s)" % (value, unit.get("basis"))


def _headline(usage, estimate, audit) -> list:
    lines = []
    totals = usage["totals"]
    lines.append("launch(known): %s" % _fmt(totals["launch"]))
    lines.append("provider requests: %s" % _fmt(totals["provider_request"]))
    lines.append("tokens: %s" % _fmt(totals["token"]))
    lines.append("bill: %s" % _fmt(totals["bill"]))
    lines.append("estimate: %s" % _fmt(estimate))
    if audit["status"] != "CLEAN":
        lines.append("bucket audit: %s" % ",".join(audit["codes"]))
    else:
        lines.append("bucket audit: no duplicate bucket")
    return lines


def to_text(panel: dict) -> str:
    lines = []
    lines.append("AgentHub N05 cost panel")
    lines.append("project: %s" % panel["generated_for"])
    lines.append("policy active: %s   mode: %s"
                 % (panel["policy"]["active"], panel["policy"]["mode"]))
    lines.append("")
    lines.append("%-14s %-12s %-18s %-20s %-18s %-22s"
                 % ("client", "bucket", "launch", "provider_request", "token", "bill"))
    for row in panel["meter"]["rows"]:
        lines.append("%-14s %-12s %-18s %-20s %-20s %-22s" % (
            row["client"], row["bucket"], _fmt(row["launch"]),
            _fmt(row["provider_request"]), _fmt(row["token"]), _fmt(row["bill"])))
    lines.append("")
    for item in panel["headline"]:
        lines.append("- " + item)
    if panel["buckets"]["status"] != "CLEAN":
        lines.append("")
        lines.append("bucket audit detail:")
        for pair in panel["buckets"]["dual_bucket_pairs"]:
            lines.append("  %s -> %s  alias_spent=%s canonical_spent=%s  %s"
                         % (pair["alias"], pair["canonical"], pair["alias_spent"],
                            pair["canonical_spent"], pair["code"]))
        for item in panel["buckets"]["session_identity_duplicates"]:
            lines.append("  same native session under two client ids: %s %s"
                         % (item["session_id"], ",".join(item["clients"])))
    lines.append("")
    lines.append("boundary:")
    for line in panel["boundaries"]:
        lines.append("  " + line)
    if panel["meter"]["unknown_fields"]:
        lines.append("")
        lines.append("UNKNOWN fields (%d):" % len(panel["meter"]["unknown_fields"]))
        for item in panel["meter"]["unknown_fields"]:
            lines.append("  " + item)
    return "\n".join(lines) + "\n"


def to_html(panel: dict) -> str:
    from string import Template

    rows = ""
    for row in panel["meter"]["rows"]:
        cells = "".join("<td>%s</td>" % html.escape(_fmt(row[key])) for key in
                        ("launch", "provider_request", "token", "bill"))
        rows += ("<tr><td>%s</td><td>%s</td>%s<td>%s</td></tr>\n"
                 % (html.escape(row["client"]), html.escape(row["bucket"]), cells,
                    html.escape(_fmt(row["estimate"]))))
    audit = panel["buckets"]
    audit_line = ("no duplicate bucket" if audit["status"] == "CLEAN"
                  else ", ".join(audit["codes"]))
    unknown = "".join("<li>%s</li>" % html.escape(item)
                      for item in panel["meter"]["unknown_fields"]) or "<li>none</li>"
    boundaries = "".join("<li>%s</li>" % html.escape(item)
                         for item in panel["boundaries"])
    headline = "".join("<li>%s</li>" % html.escape(item)
                       for item in panel["headline"])
    template = Template("""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AgentHub 成本面板</title>
<style>
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:24px;color:#16181d;background:#fff}
h1{font-size:18px;margin:0 0 4px} .sub{color:#666;font-size:12px;margin-bottom:18px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid #e6e8ec;padding:8px 6px;text-align:left}
th{background:#f5f6f8;font-weight:600} .muted{color:#777}
.box{border:1px solid #e6e8ec;border-radius:8px;padding:12px 16px;margin-top:18px}
.box h2{font-size:14px;margin:0 0 8px} ul{margin:0;padding-left:18px;font-size:13px;line-height:1.7}
</style></head><body>
<h1>AgentHub 成本面板（N05）</h1>
<div class="sub">$project &middot; policy $active &middot; 生成于 $generated</div>
<table><thead><tr><th>client</th><th>bucket</th><th>launch</th><th>provider request</th>
<th>token</th><th>bill</th><th>estimate</th></tr></thead><tbody>
$rows</tbody></table>
<div class="box"><h2>已知量 / UNKNOWN / 估算</h2><ul>$headline</ul></div>
<div class="box"><h2>真实账单边界</h2><ul>$boundaries</ul></div>
<div class="box"><h2>Bucket 审计：$audit_line</h2><ul>
<li>policy 别名：$aliases</li><li>bucket 行数：$bucket_rows</li><li>预留记录：$reservations</li></ul></div>
<div class="box"><h2>UNKNOWN 字段</h2><ul>$unknown</ul></div>
</body></html>
""")
    return template.safe_substitute(
        project=html.escape(panel["generated_for"]),
        active=html.escape(str(panel["policy"]["active"])),
        generated=html.escape(panel["generated_at"]),
        rows=rows, headline=headline, boundaries=boundaries,
        audit_line=html.escape(audit_line),
        aliases=html.escape(json.dumps(audit["aliases"], ensure_ascii=False)),
        bucket_rows=audit["bucket_rows"], reservations=audit["reservations"],
        unknown=unknown)


def write(project, *, out_dir=None, policy=None, launch_root=None, root=None) -> dict:
    project = Path(project).resolve()
    panel = build(project, policy=policy, launch_root=launch_root, root=root)
    out = Path(out_dir) if out_dir else project / "results" / "cost_panel"
    out.mkdir(parents=True, exist_ok=True)
    (out / "cost_panel.json").write_text(
        json.dumps(panel, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out / "cost_panel.txt").write_text(to_text(panel), encoding="utf-8")
    (out / "cost_panel.html").write_text(to_html(panel), encoding="utf-8")
    return {"schema": SCHEMA + ".write", "out_dir": str(out),
            "files": [str(out / "cost_panel.json"), str(out / "cost_panel.txt"),
                      str(out / "cost_panel.html")],
            "headline": panel["headline"], "panel": panel}

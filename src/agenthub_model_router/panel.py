# -*- coding: utf-8 -*-
"""Cost panel and resource-status cards.

JSON for machines, a plain-text table for the terminal, and one self-contained
HTML page for a human.  The page never prints a missing number as zero; it says
``UNKNOWN`` and names the basis.  No external CSS/JS asset is fetched.
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path

from . import budget, catalog as catalog_mod, policy as policy_mod, resources, stats

SCHEMA = "agenthub.model_router.panel/1"


def build(project, *, policy=None, catalog=None, stats_doc=None, preview=None) -> dict:
    project_path = Path(project).resolve()
    policy = policy or policy_mod.load(project_path)
    catalog = catalog or catalog_mod.load(project_path)
    stats_doc = stats_doc or stats.collect(project_path, policy=policy, catalog=catalog)
    budget_state = budget.state(project_path, stats_doc, policy)
    decisions = {}
    for candidate in (preview or {}).get("candidates") or []:
        decisions[candidate["service_id"]] = candidate
    cards = []
    for service in catalog.get("services") or []:
        card = resources.card(service)
        decision = decisions.get(service["service_id"])
        card["router"] = {
            "decision": (decision or {}).get("decision") or "NOT_EVALUATED",
            "auto_eligible": bool((decision or {}).get("auto_eligible")),
            "codes": list((decision or {}).get("codes") or []),
            "remediation": list((decision or {}).get("remediation") or []),
        }
        cards.append(card)
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project": str(project_path),
        "policy": policy_mod.describe(policy),
        "catalog_sources": catalog.get("sources"),
        "resources": cards,
        "stats": stats_doc,
        "budget": budget_state,
        "boundary": stats.boundary(),
        "legend": {
            "FREE": "no marginal money, no metered quota, or verified zero-weight model",
            "SUBSCRIBED": "covered by an already-paid subscription",
            "PAYG": "metered pay-as-you-go; a money price may still be UNKNOWN",
            "UNKNOWN": "billing source is not established; never auto-scheduled",
            "UNKNOWN_VALUE": "missing measurement, not zero",
        },
        "headline": _headline(cards, stats_doc, budget_state),
    }


def _fmt_unit(unit) -> str:
    if not isinstance(unit, dict) or unit.get("value") is None:
        return "UNKNOWN (%s)" % ((unit or {}).get("basis") or "UNKNOWN")
    value = unit["value"]
    if isinstance(value, float):
        value = ("%.4f" % value).rstrip("0").rstrip(".")
    return "%s (%s)" % (value, unit.get("basis"))


def _headline(cards, stats_doc, budget_state) -> list:
    totals = stats_doc.get("totals") or {}
    auto = [card for card in cards if card["router"]["auto_eligible"]]
    return [
        "services: %d, auto-selectable now: %d" % (len(cards), len(auto)),
        "launch: %s" % _fmt_unit(totals.get("launch")),
        "tokens: %s" % _fmt_unit(totals.get("token")),
        "bill (actual invoice): %s" % _fmt_unit(totals.get("bill")),
        "estimate (not a bill): %s" % _fmt_unit(totals.get("estimate")),
        "budget remaining: %s" % (
            "UNKNOWN" if not budget_state.get("remaining_known")
            else "%.4f %s" % (budget_state["remaining"], budget_state["currency"])),
    ]


def to_text(panel: dict) -> str:
    lines = []
    lines.append("AgentHub model router / cost panel")
    lines.append("project: %s" % panel["project"])
    lines.append("router active: %s   mode: %s"
                 % (panel["policy"]["active"], panel["policy"]["mode"]))
    lines.append("")
    lines.append("%-34s %-10s %-11s %-12s %-9s %-22s"
                 % ("service", "class", "auth", "quota", "auto?", "price"))
    for card in panel["resources"]:
        lines.append("%-34s %-10s %-11s %-12s %-9s %-22s" % (
            card["service_id"][:34], card["resource_class"],
            card["auth"]["state"], card["quota"]["state"],
            "YES" if card["router"]["auto_eligible"] else "NO",
            card["price"]["basis"]))
    lines.append("")
    for line in panel["headline"]:
        lines.append("- " + line)
    lines.append("")
    lines.append("boundary:")
    for key, text in panel["boundary"].items():
        lines.append("  %s: %s" % (key, text))
    unknown = (panel["stats"].get("unknown_fields") or [])
    if unknown:
        lines.append("")
        lines.append("UNKNOWN fields (%d):" % len(unknown))
        for item in unknown:
            lines.append("  " + item)
    return "\n".join(lines) + "\n"


def to_html(panel: dict) -> str:
    esc = html.escape
    rows = []
    for card in panel["resources"]:
        quota = card["quota"]
        quota_text = "%s" % quota.get("state")
        if quota.get("remaining") is not None:
            quota_text += " / %s %s" % (quota["remaining"], quota.get("unit"))
        quota_text += " (%s)" % quota.get("basis")
        codes = "<br>".join(esc(code) for code in card["router"]["codes"]) or "—"
        rows.append(
            "<tr><td><div class='sid'>%s</div><div class='muted'>%s · %s · %s</div></td>"
            "<td><span class='badge %s'>%s</span></td>"
            "<td>%s</td><td>%s</td><td>%s</td>"
            "<td><span class='%s'>%s</span></td><td class='codes'>%s</td></tr>" % (
                esc(card["service_id"]), esc(card.get("model_id") or ""),
                esc(card.get("channel_id") or ""), esc(card.get("region") or ""),
                esc(card["resource_class"].lower()), esc(card["resource_class"]),
                esc(card["auth"]["state"]), esc(quota_text),
                esc(card["price"]["basis"]),
                "ok" if card["router"]["auto_eligible"] else "no",
                "YES" if card["router"]["auto_eligible"] else "NO",
                codes))
    totals = panel["stats"].get("totals") or {}
    stat_rows = "".join(
        "<tr><td>%s</td><td>%s</td></tr>" % (esc(name), esc(_fmt_unit(totals.get(name))))
        for name in ("launch", "provider_request", "token", "bill", "estimate"))
    budget = panel["budget"]
    remaining = ("UNKNOWN" if not budget.get("remaining_known")
                 else "%.4f %s" % (budget["remaining"], budget["currency"]))
    headline = "".join("<li>%s</li>" % esc(item) for item in panel["headline"])
    page = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AgentHub 模型路由与成本面板</title>
<style>
:root{color-scheme:light dark;--bg:#0f1115;--card:#181b22;--line:#2a2f3a;--text:#e6e9ef;--muted:#9aa3b2;--ok:#4ade80;--no:#f87171;--warn:#fbbf24}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif}
main{max-width:1180px;margin:0 auto;padding:28px 20px 48px}h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:28px 0 10px;color:#c7cedb}
.muted{color:var(--muted);font-size:12px}.meta{color:var(--muted);font-size:13px;margin-bottom:18px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:8px;overflow:hidden}
th,td{padding:10px 12px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top;font-size:13px}
th{color:var(--muted);font-weight:600;background:#141821}tr:last-child td{border-bottom:0}
.sid{font-weight:600}.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600}
.badge.free{background:#123524;color:var(--ok)}.badge.subscribed{background:#1e2d4a;color:#93c5fd}
.badge.payg{background:#3a2a12;color:var(--warn)}.badge.unknown{background:#3a1218;color:var(--no)}
.ok{color:var(--ok);font-weight:600}.no{color:var(--no);font-weight:600}.codes{color:var(--muted);font-size:12px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px}
.card b{display:block;font-size:18px;margin-top:4px}
ul{margin:0;padding-left:18px}li{margin:3px 0;font-size:13px}
.note{margin-top:18px;padding:12px 14px;border-left:3px solid var(--warn);background:#191b1f;color:#cbd2df;font-size:12px}
</style></head><body><main>
<h1>AgentHub 模型路由与成本面板</h1>
<div class="meta">__PROJECT__ · router __ACTIVE__ · __GENERATED__</div>
<div class="cards"><div class="card">服务<div><b>__COUNT__</b></div><div class="muted">当前可自动调度 __AUTO__</div></div>
<div class="card">预算余额<div><b>__REMAINING__</b></div><div class="muted">__BUDGET_REASON__</div></div>
<div class="card">账单<div><b>__BILL__</b></div><div class="muted">实际发票，非估算</div></div>
<div class="card">估算<div><b>__ESTIMATE__</b></div><div class="muted">单价 × 已上报 Token</div></div></div>
<h2>资源状态</h2><table><thead><tr><th>服务</th><th>资源类别</th><th>认证</th><th>额度</th><th>价格依据</th><th>自动?</th><th>阻断原因</th></tr></thead><tbody>__ROWS__</tbody></table>
<h2>用量（四类单位分开）</h2><table><thead><tr><th>单位</th><th>观测</th></tr></thead><tbody>__STATS__</tbody></table>
<h2>摘要</h2><ul>__HEADLINE__</ul>
<div class="note">UNKNOWN 表示“没有测量”，不是 0。bill 只来自已导入的供应商账单；estimate 是单价 × 已上报 Token 的推算，两者不合并。共享额度池在核实前不叠加计数。</div>
</main></body></html>"""
    return (page.replace("__PROJECT__", esc(panel["project"]))
            .replace("__ACTIVE__", "active" if panel["policy"]["active"] else "closed")
            .replace("__GENERATED__", esc(panel["generated_at"]))
            .replace("__COUNT__", str(len(panel["resources"])))
            .replace("__AUTO__", str(sum(1 for card in panel["resources"]
                                        if card["router"]["auto_eligible"])))
            .replace("__REMAINING__", esc(remaining))
            .replace("__BUDGET_REASON__", esc(budget.get("reason") or ""))
            .replace("__BILL__", esc(_fmt_unit(totals.get("bill"))))
            .replace("__ESTIMATE__", esc(_fmt_unit(totals.get("estimate"))))
            .replace("__ROWS__", "".join(rows))
            .replace("__STATS__", stat_rows)
            .replace("__HEADLINE__", headline))


def write(panel: dict, out_dir) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "model_router_panel.json"
    text_path = out / "model_router_panel.txt"
    html_path = out / "model_router_panel.html"
    json_path.write_text(json.dumps(panel, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    text_path.write_text(to_text(panel), encoding="utf-8")
    html_path.write_text(to_html(panel), encoding="utf-8")
    return {"json": str(json_path), "text": str(text_path), "html": str(html_path)}

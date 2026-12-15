"""Per-turn credit/token accounting for the WorkBuddy / CodeBuddy CLI stream.

Implements the documented ``usage_update`` contract:

* ``type=system, subtype=usage_update`` frames carry
  ``_meta["codebuddy.ai/turnUsage"]``;
* stage frames are aggregated by ``(requestId, stage.id)`` and **overwritten**,
  never added; also ``delta`` is never added on top of a stage;
* a snapshot frame (and the identical copy inside ``result._meta``) replaces
  the displayed total and is never counted twice;
* ``credits`` is only what the client reported; missing means unknown, never 0.

The module is dependency-free and is also used by the WorkBuddy adapter when
it builds ``client_report``.
"""

from __future__ import annotations

META_KEY = "codebuddy.ai/turnUsage"
REQUEST_KEY = "codebuddy.ai/requestId"


def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _meta(event):
    meta = event.get("_meta")
    return meta if isinstance(meta, dict) else {}


def _request_id(event):
    meta = _meta(event)
    return (event.get("_requestId") or meta.get(REQUEST_KEY)
            or meta.get(META_KEY, {}).get("requestId"))


def _turn_usage(event):
    value = _meta(event).get(META_KEY)
    return value if isinstance(value, dict) else None


def _stage_entry(stage):
    usage = stage.get("usage") if isinstance(stage.get("usage"), dict) else {}
    return {
        "id": stage.get("id"),
        "source": stage.get("source"),
        "model": stage.get("model"),
        "credits": _num(stage.get("credits")),
        "input_tokens": _num(usage.get("input_tokens")),
        "output_tokens": _num(usage.get("output_tokens")),
        "cache_read_input_tokens": _num(usage.get("cache_read_input_tokens")),
        "cache_creation_input_tokens": _num(usage.get("cache_creation_input_tokens")),
    }


def summarize_usage(events, result=None):
    """Aggregate usage_update frames into one honest per-run summary."""
    turns = {}
    order = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        if event.get("type") != "system" or event.get("subtype") != "usage_update":
            continue
        payload = _turn_usage(event)
        if not payload:
            continue
        request_id = payload.get("requestId") or _request_id(event) or "unknown"
        if request_id not in turns:
            turns[request_id] = {"request_id": request_id, "stages": {}, "snapshot": None,
                                 "credit_status": None, "kind_events": 0}
            order.append(request_id)
        turn = turns[request_id]
        turn["kind_events"] += 1
        kind = payload.get("kind")
        if kind == "stage":
            stage = payload.get("stage")
            if isinstance(stage, dict) and stage.get("id"):
                turn["stages"][stage["id"]] = _stage_entry(stage)
        elif kind == "snapshot":
            turn["snapshot"] = _stage_list(payload.get("stages"))
            total = payload.get("total") if isinstance(payload.get("total"), dict) else {}
            turn["credit_status"] = total.get("creditStatus")
        else:
            total = payload.get("total")
            if isinstance(total, dict) and any(key in total for key in ("credits", "usage")):
                turn["credit_status"] = total.get("creditStatus")

    result_meta = _turn_usage(result or {})
    if isinstance(result_meta, dict) and result_meta.get("kind") == "snapshot":
        request_id = result_meta.get("requestId") or _request_id(result or {}) or "unknown"
        turn = turns.setdefault(request_id, {"request_id": request_id, "stages": {},
                                             "snapshot": None, "credit_status": None,
                                             "kind_events": 0})
        if request_id not in order:
            order.append(request_id)
        # Same fact as the terminal snapshot: store, do not add.
        turn["snapshot"] = _stage_list(result_meta.get("stages"))
        total = result_meta.get("total") if isinstance(result_meta.get("total"), dict) else {}
        turn["credit_status"] = total.get("creditStatus") or turn["credit_status"]

    by_turn = []
    total_credits = 0.0
    total_tokens = 0
    known = 0
    unknown = 0
    partial = 0
    by_model = {}
    for request_id in order:
        turn = turns[request_id]
        stages = turn["snapshot"] if turn["snapshot"] is not None else list(turn["stages"].values())
        credits = 0.0
        credits_known = True
        any_credits = False
        tokens = 0
        for stage in stages:
            value = stage.get("credits")
            if value is None:
                credits_known = False
            else:
                any_credits = True
                credits += value
            tokens += int((stage.get("input_tokens") or 0) + (stage.get("output_tokens") or 0))
            if stage.get("model"):
                bucket = by_model.setdefault(stage["model"], {"credits": 0.0, "credits_known": True,
                                                               "tokens": 0})
                if value is None:
                    bucket["credits_known"] = False
                else:
                    bucket["credits"] += value
                bucket["tokens"] += int((stage.get("input_tokens") or 0)
                                        + (stage.get("output_tokens") or 0))
        status = turn["credit_status"] or (
            "known" if (credits_known and any_credits)
            else ("partial" if any_credits else "unknown")
        )
        if status == "known":
            known += 1
        elif status == "partial":
            partial += 1
        else:
            unknown += 1
        total_credits += credits
        total_tokens += tokens
        by_turn.append({
            "request_id": request_id,
            "credits": round(credits, 6) if (credits_known and any_credits) else None,
            "credit_status": status,
            "tokens": tokens,
            "stages": len(stages),
        })
    if not by_turn:
        overall = "unknown"
    elif known and (partial or unknown):
        overall = "partial"
    elif known and not (partial or unknown):
        overall = "known"
    elif partial:
        overall = "partial"
    else:
        overall = "unknown"
    for bucket in by_model.values():
        bucket["credits"] = round(bucket["credits"], 6) if bucket["credits_known"] else None
    return {
        "schema": "agenthub.workbuddy.turn-usage/1",
        "turns": len(by_turn),
        # Only a fully known total is reported.  A partial sum would silently
        # present unknown stages as zero credits.
        "credits": round(total_credits, 6) if by_turn and overall == "known" else None,
        "credit_status": overall,
        "tokens": total_tokens,
        "by_turn": by_turn,
        "by_model": by_model,
    }


def _stage_list(stages):
    items = []
    for stage in stages or []:
        if isinstance(stage, dict) and stage.get("id"):
            items.append(_stage_entry(stage))
    return items


def summarize_stream_usage(events, result=None):
    """Adapter-facing wrapper that tolerates anything and never raises."""
    try:
        return summarize_usage(events, result)
    except Exception as exc:  # noqa: BLE001 - reporting must never break a run
        return {"schema": "agenthub.workbuddy.turn-usage/1", "turns": 0, "credits": None,
                "credit_status": "unknown", "tokens": 0, "by_turn": [], "by_model": {},
                "error": "%s: %s" % (type(exc).__name__, exc)}


def acp_turn_credits(notification):
    """ACP ``session/update`` usage_update: credits live in ``cost.amount``."""
    update = (notification or {}).get("params", {}).get("update") or {}
    if update.get("sessionUpdate") != "usage_update":
        return None
    cost = update.get("cost") if isinstance(update.get("cost"), dict) else {}
    amount = _num(cost.get("amount"))
    meta = update.get("_meta") if isinstance(update.get("_meta"), dict) else {}
    request_credits = _num(meta.get("codebuddy.ai/requestCredits"))
    return {"credits": request_credits if request_credits is not None else amount,
            "currency": cost.get("currency") or "",
            "request_id": meta.get("codebuddy.ai/requestId")}

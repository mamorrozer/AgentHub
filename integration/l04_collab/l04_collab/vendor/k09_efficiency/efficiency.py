"""Concrete efficiency features.

Each feature is a wrapper around an existing implementation where one exists:

* simple-task fast path  -> ``engineering_ops.fastpath`` (B01)
* existing plan reuse    -> ``engineering_ops.callgraph`` fingerprint (A02)
* incremental log        -> ``engineering_ops.incremental`` (A04)
* resume/fresh decision  -> ``token_saver.session_cost`` (Token-Saver)

Context-block deduplication and batch-tool grouping are the new pieces K09 adds;
they consume A03's shingle implementation for near-duplicate detection instead of
inventing a second similarity metric.

All savings are labelled: characters and bytes are proxies, round-trips are
predicted, and token savings stay ``UNKNOWN`` until a client reports usage.
"""
from __future__ import annotations

import hashlib
import json
import re

from . import bridge, labels, prices

SCHEMA = "agenthub.k09.efficiency/1"

DETERMINISTIC_KINDS = {"format", "formatting", "read", "list", "hash", "lint",
                       "status", "copy", "grep", "validate"}


def _blocks(blocks):
    out = []
    for index, block in enumerate(blocks or []):
        if isinstance(block, str):
            body = {"id": "block-%d" % index, "text": block, "role": "other"}
        elif isinstance(block, dict):
            body = {"id": str(block.get("id") or "block-%d" % index),
                    "text": str(block.get("text") or block.get("content") or ""),
                    "role": block.get("role") or "other"}
        else:
            continue
        out.append(body)
    return out


def fast_path(task, *, override=None) -> dict:
    """B01 route for one task; no model call."""
    fastpath = bridge.ops("fastpath")
    spec = fastpath.Task(
        task_id=str(task.get("task_id") or "task"),
        kind=str(task.get("kind") or "build"),
        modules=int(task.get("modules") or 1),
        files_touched=int(task.get("files_touched") or 1),
        independent_tracks=int(task.get("independent_tracks") or 1),
        dependency_depth=int(task.get("dependency_depth") or 1),
        risk=str(task.get("risk") or "low"),
        has_user_plan=bool(task.get("has_user_plan")),
        needs_review=bool(task.get("needs_review")),
        shared_write_target=bool(task.get("shared_write_target")),
        budget_calls_left=task.get("budget_calls_left"),
        tags=list(task.get("deterministic_ops") or []),
    )
    route = fastpath.decide(spec, override=override) if override else fastpath.decide(spec)
    body = route.as_dict()
    body.update({
        "basis": "REUSED_B01_FASTPATH",
        "zero_model_route": route.route in ("local", "reuse_plan", "blocked"),
        "predicted_seconds": fastpath.predicted_seconds(spec, route),
        "predicted_status": labels.PREDICTED_NOT_MEASURED,
    })
    return body


def dedupe_context(blocks, *, threshold=0.8, min_shingle=64) -> dict:
    """Drop exact and near-duplicate context blocks, keeping the first copy."""
    context_audit = bridge.ops("context_audit")
    prepared = _blocks(blocks)
    kept, dropped = [], []
    keep_shingles = []
    seen_exact = {}
    for block in prepared:
        text = block["text"]
        norm = context_audit.normalise(text)
        digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        if digest in seen_exact:
            dropped.append({"id": block["id"], "reason": "EXACT_DUPLICATE",
                            "duplicate_of": seen_exact[digest],
                            "chars": len(text)})
            continue
        shingle_set = context_audit.shingles(text, min_shingle) if norm else set()
        duplicate_of = None
        for prior_id, prior in keep_shingles:
            if not shingle_set or not prior:
                continue
            union = len(shingle_set | prior)
            if union and len(shingle_set & prior) / float(union) >= threshold:
                duplicate_of = prior_id
                break
        if duplicate_of:
            dropped.append({"id": block["id"], "reason": "NEAR_DUPLICATE",
                            "duplicate_of": duplicate_of,
                            "chars": len(text)})
            continue
        seen_exact[digest] = block["id"]
        keep_shingles.append((block["id"], shingle_set))
        kept.append(block)

    before = sum(len(b["text"]) for b in prepared)
    after = sum(len(b["text"]) for b in kept)
    within = context_audit.duplicate_chars("\n".join(b["text"] for b in prepared))
    saved = before - after
    return {
        "schema": SCHEMA + ".context-dedup",
        "blocks_before": len(prepared),
        "blocks_after": len(kept),
        "kept_ids": [b["id"] for b in kept],
        "dropped": dropped,
        "chars_before": before,
        "chars_after": after,
        "saved_chars": saved,
        "saved_ratio": round(saved / float(before), 4) if before else 0.0,
        "within_text_duplicated_chars": within.get("duplicated_chars", 0),
        "estimated_tokens_before_proxy": round(before / 4.0, 1),
        "estimated_tokens_after_proxy": round(after / 4.0, 1),
        "basis": labels.CHARS_PROXY,
        "token_savings": labels.UNKNOWN,
        "note": "character reduction is a proxy; no client reported token counts",
    }


def plan_reuse(goal, *, constraints=None, inputs=None, existing_plans=None) -> dict:
    """A02 fingerprint match: reuse a plan only when goal/constraints/inputs match."""
    callgraph = bridge.ops("callgraph")
    fingerprint = callgraph.fingerprint(goal, constraints, inputs)
    normalised_goal = re.sub(r"\s+", " ", str(goal or "")).strip().lower()
    matches, stale = [], []
    for plan in existing_plans or []:
        if not isinstance(plan, dict):
            continue
        plan_fp = plan.get("fingerprint") or callgraph.fingerprint(
            plan.get("goal") or "", plan.get("constraints"), plan.get("inputs"))
        plan_goal = re.sub(r"\s+", " ", str(plan.get("goal") or "")).strip().lower()
        if plan_fp == fingerprint:
            matches.append({"plan_id": plan.get("plan_id"), "fingerprint": plan_fp})
        elif plan_goal and plan_goal == normalised_goal:
            stale.append({"plan_id": plan.get("plan_id"), "fingerprint": plan_fp,
                          "reason": "GOAL_MATCH_INPUTS_CHANGED"})
    reusable = bool(matches)
    return {
        "schema": SCHEMA + ".plan-reuse",
        "goal": goal,
        "fingerprint": fingerprint,
        "reusable": reusable,
        "plan_id": matches[0]["plan_id"] if matches else None,
        "matches": matches,
        "stale_candidates": stale,
        "planning_calls_saved": 1 if reusable else 0,
        "status": "REUSE" if reusable else "NO_MATCH",
        "basis": "PLAN_FINGERPRINT_MATCH",
        "note": ("an existing plan with identical goal/constraints/inputs is reused"
                 if reusable else "no identical plan; a planner call is still required"),
    }


def incremental_delta(events, cursor=0) -> dict:
    """A04 delta read; only changes after ``cursor`` are returned."""
    incremental = bridge.ops("incremental")
    lines = []
    for event in events or []:
        if isinstance(event, str):
            lines.append(event)
        else:
            lines.append(json.dumps(event, ensure_ascii=False, sort_keys=True))
    parsed = incremental.events_from_lines(lines)
    delta = incremental.query(parsed, cursor)
    full_bytes = sum(len(line) for line in lines)
    delta_bytes = len(json.dumps(delta, ensure_ascii=False))
    saved = max(0, full_bytes - delta_bytes)
    return {
        "schema": SCHEMA + ".incremental",
        "cursor_in": cursor,
        "cursor_out": delta.get("cursor"),
        "changed": delta.get("changed"),
        "delta": delta,
        "full_bytes": full_bytes,
        "delta_bytes": delta_bytes,
        "saved_bytes": saved,
        "saved_ratio": round(saved / float(full_bytes), 4) if full_bytes else 0.0,
        "basis": labels.BYTES_PROXY,
        "note": "byte comparison on the log payload; not a token measurement",
    }


def batch_tool_calls(calls, *, max_batch=8) -> dict:
    """Group independent, idempotent tool calls into one batch.

    A call is never batched when it is destructive, has an external side effect,
    depends on another call in the same batch, shares a declared write target, or
    requires an exclusive resource already held by the batch.
    """
    prepared = []
    for index, call in enumerate(calls or []):
        if not isinstance(call, dict):
            continue
        prepared.append({
            "id": str(call.get("id") or "call-%d" % index),
            "tool": call.get("tool") or "unknown",
            "side_effect": str(call.get("side_effect") or "read").lower(),
            "reads": list(call.get("reads") or []),
            "writes": list(call.get("writes") or []),
            "depends_on": [str(d) for d in (call.get("depends_on") or [])],
            "resource": call.get("exclusive_resource"),
        })

    unsafe = [c["id"] for c in prepared if c["side_effect"] in ("destructive", "external")]
    by_id = {c["id"]: c for c in prepared}
    batches = []
    unbatched = []

    def can_add(batch, call):
        if call["id"] in unsafe:
            return False, "UNSAFE_SIDE_EFFECT"
        if len(batch) >= max_batch:
            return False, "BATCH_FULL"
        for other in batch:
            if other["id"] in call["depends_on"] or call["id"] in other["depends_on"]:
                return False, "DEPENDENCY_IN_BATCH"
            if other["resource"] and other["resource"] == call["resource"]:
                return False, "EXCLUSIVE_RESOURCE"
        if call["writes"]:
            for other in batch:
                if set(other["writes"]) & set(call["writes"]):
                    return False, "SHARED_WRITE_TARGET"
        return True, "SAFE"

    for call in prepared:
        if call["id"] in unsafe:
            unbatched.append({"id": call["id"], "reason": "UNSAFE_SIDE_EFFECT"})
            continue
        placed = False
        for batch in batches:
            ok, reason = can_add(batch, call)
            if ok:
                batch.append(call)
                placed = True
                break
        if not placed:
            batches.append([call])

    round_trips_before = len(prepared)
    round_trips_after = len(batches) + len(unbatched)
    return {
        "schema": SCHEMA + ".batch-tools",
        "calls": len(prepared),
        "batches": [{"ids": [c["id"] for c in batch],
                     "tools": sorted({c["tool"] for c in batch}),
                     "writes": sorted({w for c in batch for w in c["writes"]})}
                    for batch in batches],
        "unbatched": unbatched,
        "round_trips_before": round_trips_before,
        "round_trips_after": round_trips_after,
        "saved_round_trips": max(0, round_trips_before - round_trips_after),
        "status": labels.PREDICTED_NOT_MEASURED,
        "note": ("predicted round-trip reduction; batching only groups independent, "
                 "non-conflicting calls"),
    }


def resume_vs_fresh(project, *, entries=None, fresh_chars=2400,
                    max_resume_ratio=1.25, config=None, client=None,
                    model=None, now=None, observed_tokens=None) -> dict:
    """Token-Saver decision plus an explicitly-labelled cost comparison."""
    session_cost = bridge.session_cost()
    decision = session_cost.choose_session_strategy(
        project, fresh_chars=fresh_chars, max_resume_ratio=max_resume_ratio,
        entries=entries)
    config = prices.normalise_config(config)
    client = client or decision.get("client_id") or "local"
    model = model or "*"
    resume_chars = int(decision.get("resume_chars") or 0)
    fresh_chars = int(decision.get("fresh_chars") or fresh_chars)
    tokens = observed_tokens or {
        "resume": round(resume_chars / 4.0, 1),
        "fresh": round(fresh_chars / 4.0, 1),
    }
    token_basis = labels.REAL_TOKENS if observed_tokens else labels.CHARS_PROXY
    price_info = prices.resolve_price(config, client, model, now)
    resume_amount = prices.estimate_amount(
        {"input_tokens": int(tokens["resume"])}, price_info)
    fresh_amount = prices.estimate_amount(
        {"input_tokens": int(tokens["fresh"])}, price_info)
    comparison = {
        "resume": {"chars": resume_chars, "tokens": tokens["resume"],
                   "tokens_basis": token_basis, "estimate": resume_amount},
        "fresh": {"chars": fresh_chars, "tokens": tokens["fresh"],
                  "tokens_basis": token_basis, "estimate": fresh_amount},
    }
    cheaper, savings = None, None
    if resume_amount.get("amount") is not None and fresh_amount.get("amount") is not None:
        cheaper = "resume" if resume_amount["amount"] <= fresh_amount["amount"] else "fresh"
        savings = round(abs(fresh_amount["amount"] - resume_amount["amount"]), 6)
    decision.update({
        "cost_comparison": comparison,
        "cheaper_side": cheaper,
        "savings_amount": savings,
        "savings_status": labels.ESTIMATED if cheaper else labels.UNKNOWN,
        "cost_note": ("amounts are estimates; resume tokens are a character proxy"
                      if token_basis == labels.CHARS_PROXY else
                      "amounts are estimates from reported tokens"),
    })
    return decision


def build_plan(task, *, config=None, profile=None, now=None) -> dict:
    """Compose every applicable feature into one labelled plan."""
    config = prices.normalise_config(config)
    task = task or {}
    sections, caveats = {}, []
    model_calls_avoided = 0
    chars_saved = 0
    bytes_saved = 0
    round_trips_saved = 0

    try:
        route = fast_path(task)
        sections["fast_path"] = route
        if route.get("zero_model_route"):
            model_calls_avoided += 1
    except Exception as exc:  # noqa: BLE001
        sections["fast_path"] = {"status": "ERROR", "error": str(exc)}

    if task.get("context_blocks"):
        dedup = dedupe_context(task["context_blocks"])
        sections["context_dedup"] = dedup
        chars_saved += dedup.get("saved_chars", 0)

    if task.get("existing_plans") or task.get("goal"):
        reuse = plan_reuse(task.get("goal") or "",
                           constraints=task.get("constraints"),
                           inputs=task.get("inputs"),
                           existing_plans=task.get("existing_plans"))
        sections["plan_reuse"] = reuse
        model_calls_avoided += int(reuse.get("planning_calls_saved") or 0)

    if task.get("archived_events"):
        delta = incremental_delta(task["archived_events"], task.get("log_cursor") or 0)
        sections["incremental_log"] = delta
        bytes_saved += delta.get("saved_bytes", 0)

    if task.get("tool_calls"):
        batch = batch_tool_calls(task["tool_calls"])
        sections["batch_tools"] = batch
        round_trips_saved += batch.get("saved_round_trips", 0)

    if task.get("session_entries") or task.get("project"):
        resume = resume_vs_fresh(
            task.get("project") or ".",
            entries=task.get("session_entries"),
            fresh_chars=int(task.get("fresh_chars") or 2400),
            config=config, client=task.get("session_client"),
            model=task.get("session_model"), now=now,
            observed_tokens=task.get("session_tokens"))
        sections["resume_vs_fresh"] = resume
        if resume.get("choice") == "resume":
            chars_saved += int(resume.get("saved_chars_estimate") or 0)

    if not sections:
        caveats.append("no efficiency input was provided")

    return {
        "schema": SCHEMA + ".plan",
        "task_id": task.get("task_id"),
        "sections": sections,
        "summary": {
            "model_calls_avoided": model_calls_avoided,
            "chars_saved_proxy": chars_saved,
            "bytes_saved_proxy": bytes_saved,
            "round_trips_saved_predicted": round_trips_saved,
            "token_savings": labels.UNKNOWN,
            "money_savings": labels.UNKNOWN,
        },
        "labels": {
            "char_savings": labels.CHARS_PROXY,
            "byte_savings": labels.BYTES_PROXY,
            "round_trips": labels.PREDICTED_NOT_MEASURED,
            "token_savings": labels.UNKNOWN,
        },
        "caveats": caveats + [
            "character/byte savings are proxies and never presented as token savings",
            "round-trip savings are predicted, not measured",
        ],
    }

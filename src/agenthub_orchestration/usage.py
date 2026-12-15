"""Honest usage accounting for R17 E04.

The old accounting inferred ``model_requests`` from ``launch_started``:

    elif receipt.get("launch_started") is True:
        count = 1

Starting a CLI process is not proof that a provider received a request.  This
module separates every quantity the product actually knows:

===================  =====================================================
counter              meaning
===================  =====================================================
process_launches     host-observed process creation (0/1/UNKNOWN)
local_http_requests  HTTP sends observed *by this host* (0/1/n/UNKNOWN)
provider_requests    provider-observed request count (n/UNKNOWN)
input_tokens         client-reported input tokens (REPORTED/UNKNOWN)
output_tokens        client-reported output tokens (REPORTED/UNKNOWN)
total_tokens         client-reported total tokens (REPORTED/UNKNOWN)
credits              provider/client-reported credits (REPORTED/UNKNOWN)
cost_usd             provider-reported cost (REPORTED/UNKNOWN)
daily_executions     host ledger executions today (MEASURED from ledger)
===================  =====================================================

Rules:

* ``UNKNOWN`` stays ``UNKNOWN`` - it is never rewritten to 0 or 1.
* ``launch_started is True`` proves one process launch, nothing else.
* zero reported tokens does not prove zero cost: ``cost_usd`` remains
  UNKNOWN unless a provider-side cost fact exists.
* refunds are *not* re-implemented here.  The D02 settlement document
  (``agenthub.l01.settlement/1``) is passed through verbatim and marked
  ``authoritative``.
"""
from __future__ import annotations

from typing import Any

ACCOUNTING_SCHEMA = "agenthub.usage-accounting/1"

MEASURED = "MEASURED"
REPORTED = "REPORTED"
UNKNOWN = "UNKNOWN"

COUNTERS = (
    "process_launches",
    "local_http_requests",
    "provider_requests",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "credits",
    "cost_usd",
)

# Adapters that run a local CLI as a child process.  The host itself performs
# no HTTP: the child owns its own transport, so a host-observed zero HTTP count
# is a fact about the host, not about the provider.
LOCAL_CLI_ADAPTERS = {"cli", "codex", "antigravity-cli", "antigravity", "codex-cli"}


def counter(state: str, value: Any = None, *, evidence: str | None = None,
            source: str | None = None) -> dict[str, Any]:
    if state not in (MEASURED, REPORTED, UNKNOWN):
        raise ValueError(f"invalid accounting state: {state!r}")
    if state == UNKNOWN:
        value = None
    if state == MEASURED and type(value) is not int:
        raise ValueError("MEASURED counters must be integers")
    return {"state": state, "value": value, "evidence": evidence, "source": source}


def unknown_counter(source: str | None = None) -> dict[str, Any]:
    return counter(UNKNOWN, None, source=source)


def _int_or_none(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _usage_dict(receipt: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(receipt, dict):
        return {}
    usage = receipt.get("usage")
    return usage if isinstance(usage, dict) else {}


def _launch_counter(receipt: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(receipt, dict):
        return unknown_counter("worker_receipt_missing")
    if "launch_started" not in receipt and "start_outcome" not in receipt:
        return unknown_counter("worker_receipt_without_launch_evidence")
    launched = receipt.get("launch_started")
    outcome = str(receipt.get("start_outcome") or "").strip().upper()
    if launched is True or outcome == "STARTED":
        return counter(MEASURED, 1, evidence="worker_receipt.launch_started",
                       source="host_process_table")
    if outcome == "STARTED_UNVERIFIED":
        # The broker asserted a start but no host receipt proves the process
        # actually exists.  Do not turn that assertion into a measured 1.
        return unknown_counter("broker_launch_unverified")
    if launched is False or outcome == "NOT_STARTED":
        return counter(MEASURED, 0, evidence="worker_receipt.start_outcome=NOT_STARTED",
                       source="host_process_table")
    return unknown_counter("launch_state_unknown")


def _http_counter(receipt: dict[str, Any] | None, adapter_kind: str | None) -> dict[str, Any]:
    if isinstance(receipt, dict):
        observation = receipt.get("http_observation")
        if isinstance(observation, dict):
            value = _int_or_none(observation.get("actual_model_requests"))
            if value is None:
                value = _int_or_none(observation.get("http_requests"))
            if value is not None:
                return counter(MEASURED, value, evidence="worker_receipt.http_observation",
                               source="host_http_client")
        sent = _int_or_none(receipt.get("http_requests_sent"))
        if sent is not None:
            return counter(MEASURED, sent, evidence="worker_receipt.http_requests_sent",
                           source="host_http_client")
        if receipt.get("http_request_sent") is True:
            return counter(MEASURED, 1, evidence="worker_receipt.http_request_sent",
                           source="host_http_client")
        if receipt.get("http_request_sent") is False:
            return counter(MEASURED, 0, evidence="worker_receipt.http_request_sent=false",
                           source="host_http_client")
    if adapter_kind and adapter_kind.lower() in LOCAL_CLI_ADAPTERS:
        return counter(MEASURED, 0, evidence="adapter=local_cli_passthrough",
                       source="host_http_client")
    return unknown_counter("http_observation_missing")


def _provider_counter(receipt: dict[str, Any] | None) -> dict[str, Any]:
    """Only provider-side observations prove a provider request."""
    if not isinstance(receipt, dict):
        return unknown_counter("worker_receipt_missing")
    for key in ("actual_model_requests", "provider_request_count"):
        value = _int_or_none(receipt.get(key))
        if value is not None:
            return counter(MEASURED, value, evidence=f"worker_receipt.{key}",
                           source="provider_observation")
    observation = receipt.get("http_observation")
    if isinstance(observation, dict):
        value = _int_or_none(observation.get("actual_model_requests"))
        if value is not None:
            return counter(MEASURED, value,
                           evidence="worker_receipt.http_observation.actual_model_requests",
                           source="provider_observation")
    if receipt.get("provider_request_id") or receipt.get("provider_receipt"):
        return counter(MEASURED, 1, evidence="worker_receipt.provider_receipt",
                       source="provider_observation")
    return unknown_counter("provider_request_unproven")


def _token_counter(receipt: dict[str, Any] | None, *keys: str) -> dict[str, Any]:
    usage = _usage_dict(receipt)
    for key in keys:
        value = _int_or_none(usage.get(key))
        if value is not None:
            return counter(REPORTED, value, evidence=f"worker_receipt.usage.{key}",
                           source="client_report")
    return unknown_counter("usage_not_reported")


def _credits_counter(receipt: dict[str, Any] | None) -> dict[str, Any]:
    usage = _usage_dict(receipt)
    for key in ("credits", "credit_used", "credits_used"):
        value = _int_or_none(usage.get(key))
        if value is not None:
            return counter(REPORTED, value, evidence=f"worker_receipt.usage.{key}",
                           source="client_report")
        if type(usage.get(key)) is float and usage[key] >= 0:
            return counter(REPORTED, usage[key], evidence=f"worker_receipt.usage.{key}",
                           source="client_report")
    return unknown_counter("credits_not_reported")


def _cost_counter(receipt: dict[str, Any] | None) -> dict[str, Any]:
    """Zero tokens never proves zero cost."""
    if not isinstance(receipt, dict):
        return unknown_counter("worker_receipt_missing")
    for container in (receipt.get("provider_billing"), receipt.get("usage")):
        if not isinstance(container, dict):
            continue
        for key in ("cost_usd", "total_cost_usd", "billed_usd", "cost"):
            value = container.get(key)
            if type(value) in (int, float) and value >= 0:
                return counter(REPORTED, value,
                               evidence=f"worker_receipt.{'provider_billing' if container is receipt.get('provider_billing') else 'usage'}.{key}",
                               source="provider_billing")
    if str(receipt.get("billing_disposition") or "").upper() in {
            "BILLABLE_STARTED", "NON_BILLABLE_ZERO_TOKEN"}:
        # A disposition is not a price.  Keep the number unknown.
        return unknown_counter("cost_not_itemized")
    return unknown_counter("cost_not_reported")


def _daily_counter(daily: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(daily, dict):
        return unknown_counter("daily_ledger_unavailable")
    used, limit = _int_or_none(daily.get("used")), _int_or_none(daily.get("limit"))
    if used is None or limit is None:
        return unknown_counter("daily_ledger_incomplete")
    return {"state": MEASURED, "value": used, "evidence": "trust_policy.daily_budget",
            "source": "host_daily_ledger", "date": daily.get("date"),
            "limit": limit, "remaining": max(0, limit - used)}


def build_usage_accounting(
    *,
    receipt: dict[str, Any] | None,
    test_only: bool = False,
    adapter_kind: str | None = None,
    settlement: dict[str, Any] | None = None,
    daily_budget: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the per-attempt accounting document.  Never guesses."""
    if test_only:
        # A synthetic adapter has no provider transport and does not perform
        # host HTTP itself.  Zero launches/requests are therefore *measured*
        # facts of the test adapter, not inferences from a process launch.
        counters = {
            "process_launches": _launch_counter(receipt),
            "local_http_requests": counter(MEASURED, 0, evidence="test_only_adapter",
                                           source="host_http_client"),
            "provider_requests": counter(MEASURED, 0, evidence="test_only_adapter",
                                         source="test_adapter_no_transport"),
            "input_tokens": _token_counter(receipt, "input_tokens", "prompt_tokens"),
            "output_tokens": _token_counter(receipt, "output_tokens", "completion_tokens"),
            "total_tokens": _token_counter(receipt, "total_tokens"),
            "credits": _credits_counter(receipt),
            "cost_usd": _cost_counter(receipt),
            "daily_executions": _daily_counter(daily_budget),
        }
        return {
            "schema": ACCOUNTING_SCHEMA,
            "test_only": True,
            "counters": counters,
            "settlement": _settlement(settlement),
            "notes": ["TEST_ONLY execution: no real provider traffic is claimed."],
        }

    counters = {
        "process_launches": _launch_counter(receipt),
        "local_http_requests": _http_counter(receipt, adapter_kind),
        "provider_requests": _provider_counter(receipt),
        "input_tokens": _token_counter(receipt, "input_tokens", "prompt_tokens"),
        "output_tokens": _token_counter(receipt, "output_tokens", "completion_tokens"),
        "total_tokens": _token_counter(receipt, "total_tokens"),
        "credits": _credits_counter(receipt),
        "cost_usd": _cost_counter(receipt),
        "daily_executions": _daily_counter(daily_budget),
    }
    notes: list[str] = []
    if counters["provider_requests"]["state"] == UNKNOWN:
        notes.append("provider_requests UNKNOWN: process launch/progress does not prove a provider request.")
    if counters["cost_usd"]["state"] == UNKNOWN:
        notes.append("cost_usd UNKNOWN: no provider-side cost fact; zero tokens is not zero cost.")
    return {
        "schema": ACCOUNTING_SCHEMA,
        "test_only": False,
        "counters": counters,
        "settlement": _settlement(settlement),
        "notes": notes,
    }


def _settlement(settlement: dict[str, Any] | None) -> dict[str, Any]:
    """D02 settlement is authoritative; never recompute a refund here."""
    if not isinstance(settlement, dict) or not settlement:
        return {"authoritative": True, "state": UNKNOWN, "document": None,
                "note": "no D02 settlement document was produced for this attempt"}
    return {"authoritative": True, "state": "SETTLED", "document": dict(settlement),
            "note": "verbatim agenthub.l01.settlement/1 from D02"}


def provider_request_count(accounting: dict[str, Any] | None) -> int | None:
    """Return the proven provider request count, or None when unknown."""
    if not isinstance(accounting, dict):
        return None
    entry = (accounting.get("counters") or {}).get("provider_requests") or {}
    if entry.get("state") != MEASURED:
        return None
    value = entry.get("value")
    return value if type(value) is int else None


def process_launch_count(accounting: dict[str, Any] | None) -> int | None:
    if not isinstance(accounting, dict):
        return None
    entry = (accounting.get("counters") or {}).get("process_launches") or {}
    if entry.get("state") != MEASURED:
        return None
    value = entry.get("value")
    return value if type(value) is int else None


def counter_summary(accounting: dict[str, Any] | None) -> dict[str, Any]:
    """Compact view for CLI/panel display: never widens UNKNOWN to a number."""
    if not isinstance(accounting, dict):
        accounting = build_usage_accounting(receipt=None)
    counters = accounting.get("counters") or {}
    return {name: (counters.get(name) or unknown_counter()) for name in
            ("process_launches", "local_http_requests", "provider_requests",
             "total_tokens", "cost_usd", "daily_executions")}


__all__ = [
    "ACCOUNTING_SCHEMA",
    "COUNTERS",
    "LOCAL_CLI_ADAPTERS",
    "MEASURED",
    "REPORTED",
    "UNKNOWN",
    "build_usage_accounting",
    "counter",
    "counter_summary",
    "process_launch_count",
    "provider_request_count",
    "unknown_counter",
]
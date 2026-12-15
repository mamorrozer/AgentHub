# -*- coding: utf-8 -*-
"""Evidence labels for every N05 cost-mode number.

Nothing in this package may print a cost figure without one of these labels.
The central rule is inherited from K09: a missing measurement is ``UNKNOWN``,
never zero, and a price *estimate* is never presented as a bill.
"""
from __future__ import annotations

UNKNOWN = "UNKNOWN"
NOT_MEASURED = "NOT_MEASURED"
MEASURED = "MEASURED"
HISTORICAL_RECOMPUTE = "HISTORICAL_RECOMPUTE"
SIMULATED = "SIMULATED"
PREDICTED_NOT_MEASURED = "PREDICTED_NOT_MEASURED"
ESTIMATED = "ESTIMATED"
ESTIMATED_PARTIAL = "ESTIMATED_PARTIAL"
CHARS_PROXY = "CHARS_PROXY_NOT_TOKENS"
BYTES_PROXY = "BYTES_PROXY_NOT_TOKENS"
ZERO_BY_CONSTRUCTION = "ZERO_BY_CONSTRUCTION"
NOT_APPLICABLE = "NOT_APPLICABLE"
NO_ACTUAL_BILL = "NO_ACTUAL_BILL_IMPORTED"
ACTUAL_BILL = "ACTUAL_BILL"
REPORTED = "REPORTED"
PARTIAL = "PARTIAL"

# The four units N05 keeps apart on purpose.
UNIT_LAUNCH = "launch"                 # one OS process / worker start
UNIT_PROVIDER_REQUEST = "provider_request"  # one HTTP request to the vendor
UNIT_TOKEN = "token"                   # input/output/cache tokens
UNIT_BILL = "bill"                     # money actually invoiced

UNITS = (UNIT_LAUNCH, UNIT_PROVIDER_REQUEST, UNIT_TOKEN, UNIT_BILL)

# statuses that mean "this did not consume a model request"
ZERO_MODEL_KINDS = {"local_zero_model"}
LOCAL_CLIENTS = {"local", "local-only", "local_deterministic", "localdeterministic"}


def merge(known: int, unknown: int, *, complete=MEASURED, partial=PARTIAL) -> str:
    if known <= 0:
        return UNKNOWN
    return partial if unknown else complete


def is_local(client) -> bool:
    return str(client or "").strip().lower() in LOCAL_CLIENTS

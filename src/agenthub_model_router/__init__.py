# -*- coding: utf-8 -*-
"""AgentHub model router — model identity vs service channel, free-first routing.

Public API:

* :func:`agenthub_model_router.preview.decide`  - explainable decision record
* :func:`agenthub_model_router.integration.apply_routing_decision` - mainline hook
* :func:`agenthub_model_router.panel.build`     - cost/resource cards
* :func:`agenthub_model_router.intake.record_quota` / ``record_auth`` - manual facts

The module never sends a model request, never reads a credential, never creates
a second quota/ledger and never changes the formal install tree.
"""
from __future__ import annotations

__version__ = "0.1.0"
SCHEMA_VERSION = "agenthub.model_router/1"

from . import budget, catalog, gate, identity, intake, integration, launch, panel, policy, preview, resources, stats  # noqa: E402,F401

__all__ = ["budget", "catalog", "gate", "identity", "intake", "integration",
           "launch", "panel", "policy", "preview", "resources", "stats",
           "__version__", "SCHEMA_VERSION"]

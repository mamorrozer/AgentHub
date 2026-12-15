# -*- coding: utf-8 -*-
"""AgentHub N05 low-cost mode.

Reuses the existing Core, Controller, L01-L05, M03 and LB02-A.  It adds no
scheduler, no authorization system and no online budget ledger; it only
decides, limits, labels and reports.
"""
from __future__ import annotations

__version__ = "1.0.0"

from . import buckets, context, integration, labels, limits, meter, panel, policy, roles, session  # noqa: F401,E501

__all__ = ["buckets", "context", "integration", "labels", "limits", "meter",
           "panel", "policy", "roles", "session", "__version__"]

# -*- coding: utf-8 -*-
"""N03 — AgentHub AI client onboarding wizard.

The package is deliberately read-only with respect to credentials and global
client configuration.  It discovers local executables, classifies readiness,
generates *project-level* MCP fragments, and exposes a small JSON interface for
the Panel.  Real model requests are only reachable through
``agenthub_n03.acceptance`` and require an externally produced approval record.
"""

__version__ = "n03.0.1"
__all__ = ["__version__"]

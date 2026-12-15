"""AgentHub multi-agent worker adapters (TASK 28, TEST_ONLY).

The package exposes a single operation contract over real client adapters and a
Host Launch Broker boundary.  It contains no network client, no credential
reader and no direct process launcher.  Every real launch must be requested
through an injected Host-owned broker; the synthetic broker in ``tests`` is the
only process launcher used by this delivery.
"""

from .contract import OPERATIONS, SCHEMA, make_envelope
from .status import STATUSES, REASONS, UNKNOWN_STATUS

__all__ = ["OPERATIONS", "SCHEMA", "make_envelope", "STATUSES", "REASONS",
           "UNKNOWN_STATUS"]

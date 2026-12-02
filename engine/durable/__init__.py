"""AH-DURABLE-CORE-01: TEST_ONLY durable transaction kernel.

Never import this package into a production Gate.  Every artifact produced by
this workspace is TEST_ONLY / MOCK_PASS; production acceptance stays disabled.
"""
from __future__ import annotations

__all__ = [
    "errors",
    "common",
    "database",
    "challenge_store",
    "outbox",
    "receipt_store",
    "adapter",
]

"""Linux-side synthetic measurement shim (A6.1).

No /proc or systemd introspection is performed here; this module exists so the
A6.1 protocol surface is symmetric. Real measurements land in A6.2.
"""
from __future__ import annotations

from .measure_windows import host_capability_report, measure_synthetic_linux  # re-export

__all__ = ["measure_synthetic_linux", "host_capability_report"]

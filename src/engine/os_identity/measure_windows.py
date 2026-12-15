"""Read-only OS measurement interfaces.

A6.1 provides synthetic fixtures and a capability report only. These modules
never claim a measured OS identity and never change the host.
"""
from __future__ import annotations


def measure_synthetic_windows() -> dict:
    """Synthetic Windows-shaped measurements for A6.1 tests."""
    return {
        "synthetic": True,
        "platform": "windows",
        "service": {
            "account": "NT SERVICE\\AHReviewer",
            "sid": "S-1-5-80-1111-2222-3333-4444",
            "service_sid": "S-1-5-80-1111-2222-3333-4444",
            "service_sid_in_token": True,
            "session_id": 0,
            "parent_image": "C:\\Windows\\System32\\services.exe",
            "started_by": "SCM",
            "admin_group": False,
            "dangerous_privileges": [],
            "groups": ["S-1-5-80-1111-2222-3333-4444", "S-1-5-32-545"],
        },
        "executor": {
            "account": "ah-exec",
            "sid": "S-1-5-21-1001",
            "integrity": "LOW",
            "groups": ["S-1-5-32-545"],
            "no_new_privs": True,
        },
    }


def measure_synthetic_linux() -> dict:
    """Synthetic Linux-shaped measurements for A6.1 tests."""
    return {
        "synthetic": True,
        "platform": "linux",
        "service": {
            "account": "ah-reviewer",
            "uid": 61002,
            "parent_pid": 1,
            "started_by": "systemd",
            "capabilities": [],
            "admin_group": False,
            "dangerous_privileges": [],
        },
        "executor": {
            "account": "ah-exec",
            "uid": 61001,
            "capabilities": [],
            "no_new_privs": True,
        },
    }


def host_capability_report() -> dict:
    """Static, read-only statement. No host facts are claimed as verified."""
    return {
        "synthetic": True,
        "measured": False,
        "identity_level": "NOT_VERIFIED",
        "reason": "A6.1 has no independent OS principal, ACL or service measurement",
        "OS_VERIFIED_PRODUCIBLE": False,
    }

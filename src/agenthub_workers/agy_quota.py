"""Read-only Antigravity live quota collector (`agy.exe usage --json`) with 60s cache."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

DEFAULT_CACHE_TTL_SECONDS = 60.0
DEFAULT_FETCH_TIMEOUT_SECONDS = 15.0
HUB_THIN_THRESHOLD_PCT = 30.0
HUB_RECOVERY_THRESHOLD_PCT = 20.0
ADVISOR_CIRCUIT_THRESHOLD_PCT = 30.0

_INVALID_PCT_STRINGS = {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}

_ISOLATED_ENV_KEYS = (
    "HOME",
    "PATH",
    "LANG",
    "TMPDIR",
    "TMP",
    "TEMP",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "SYSTEMROOT",
    "WINDIR",
    "XDG_CONFIG_HOME",
    "XDG_RUNTIME_DIR",
    "XDG_DATA_HOME",
    "DBUS_SESSION_BUS_ADDRESS",
)


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _reset_time(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        pass
    return None


def _resolve_cache_path(data_root: Path | str | None = None) -> Path | None:
    try:
        if data_root is not None:
            root = Path(data_root)
        else:
            import agenthub_data_root
            root = Path(agenthub_data_root.resolve("cli"))
        return root / "cache" / "agy_usage.json"
    except Exception:
        return None


def _resolve_pinned_agy() -> tuple[Path | None, str | None]:
    """Return pinned absolute ``agy.exe`` path without relying on PATH lookup."""
    try:
        from . import provider_cli
        info = provider_cli._discover_antigravity_readonly()
    except Exception:
        return None, "missing_cli"

    exe = info.get("executable")
    if not info.get("installed") or not exe:
        return None, "missing_cli"
    if not info.get("pin_ok"):
        return None, "unpinned_cli"
    path = Path(str(exe))
    if not path.is_absolute() or not path.is_file():
        return None, "missing_cli"
    if os.name == "nt" and path.suffix.lower() != ".exe":
        return None, "missing_cli"
    return path, None


def _empty_pool() -> dict[str, Any]:
    return {
        "remaining_pct": None,
        "window_label": None,
        "resets_at": None,
        "5h": None,
        "7d": None,
    }


def _pool_remaining_pct(quota: dict[str, Any], key: str) -> float | int | None:
    """Return a usable pool percentage; bool and non-numeric values stay unknown."""
    if not isinstance(quota, dict):
        return None
    pool = quota.get(key)
    if not isinstance(pool, dict):
        return None
    pct = pool.get("remaining_pct")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        return None
    if not math.isfinite(pct) or not 0.0 <= pct <= 100.0:
        return None
    return pct


def pool_remaining_pct(quota: dict[str, Any], key: str) -> float | int | None:
    """Public read-only view of a usable pool percentage (``None`` = unknown)."""
    return _pool_remaining_pct(quota, key)


def _is_valid_pool_shape(pool: Any) -> bool:
    """A present pool must be a dict; None/empty dict are legitimate absence."""
    return pool is None or isinstance(pool, dict)


def _is_invalid_percentage(value: Any) -> bool:
    """Explicit numeric values outside [0, 100], or non-finite, are invalid."""
    if isinstance(value, bool):
        return False  # A11 already treats bool as absent/ignored.
    if isinstance(value, str):
        # JSON 文件里 NaN/Infinity 只能以字符串形态出现；不得被当作合法缺失。
        return value.strip().lower() in _INVALID_PCT_STRINGS
    if not isinstance(value, (int, float)):
        return False  # A11 already treats non-numeric as absent/ignored.
    return not (math.isfinite(value) and 0.0 <= float(value) <= 100.0)


def evaluate_quota_posture(quota: dict[str, Any]) -> dict[str, Any]:
    """Compute hub mode and advisor circuit-breaker posture from pool percentages."""
    unknown = {
        "mode": "UNKNOWN",
        "thin_hub_recommended": None,
        "advisor_circuit_open": None,
    }
    if isinstance(quota, dict):
        for key in ("gemini", "claude_gpt"):
            pool = quota.get(key)
            if not _is_valid_pool_shape(pool):
                return dict(unknown)
            if isinstance(pool, dict):
                raw_pct = pool.get("remaining_pct")
                if _is_invalid_percentage(raw_pct):
                    return dict(unknown)

    gemini_pct = _pool_remaining_pct(quota, "gemini")
    claude_pct = _pool_remaining_pct(quota, "claude_gpt")

    if gemini_pct is not None and gemini_pct < HUB_RECOVERY_THRESHOLD_PCT:
        mode = "RECOVERY"
        thin_hub = True
    elif gemini_pct is not None and gemini_pct < HUB_THIN_THRESHOLD_PCT:
        mode = "THIN_HUB"
        thin_hub = True
    else:
        mode = "NORMAL"
        thin_hub = False

    advisor_circuit_open = claude_pct is not None and claude_pct < ADVISOR_CIRCUIT_THRESHOLD_PCT
    return {
        "mode": mode,
        "thin_hub_recommended": thin_hub,
        "advisor_circuit_open": advisor_circuit_open,
    }


def _unknown_result(reason: str) -> dict[str, Any]:
    """Build the complete UNKNOWN response without inventing quota data."""
    out: dict[str, Any] = {
        "status": "UNKNOWN",
        "reason": reason,
        "gemini": _empty_pool(),
        "claude_gpt": _empty_pool(),
    }
    out.update(evaluate_quota_posture(out))
    return out


def parse_agy_usage(payload: Any) -> dict[str, Any]:
    """Extract 5h/7d remaining percentages and tighter limit for Gemini & Claude/GPT pools."""
    invalid = _unknown_result("invalid_response")
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        return invalid
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return invalid

    stamp = _utc_now()
    pools: dict[str, dict[str, Any]] = {
        "gemini": _empty_pool(),
        "claude_gpt": _empty_pool(),
    }
    tightest: dict[str, tuple[float, bool]] = {}
    window_frac: dict[tuple[str, str], float] = {}

    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        name = str(group.get("name", "")).lower()
        for bucket in group["buckets"]:
            if not isinstance(bucket, dict):
                continue
            bid = str(bucket.get("id", "")).lower()
            if bid.startswith("gemini-") or "gemini" in name:
                pool_key = "gemini"
            elif bid.startswith(("3p-", "claude-")) or "claude" in name or "gpt" in name:
                pool_key = "claude_gpt"
            else:
                continue

            tag = str(bucket.get("window") or bid.rsplit("-", 1)[-1]).lower()
            label = {"5h": "5h", "hours": "5h", "weekly": "7d", "7d": "7d"}.get(tag)
            frac = bucket.get("remaining_fraction")
            if not label or type(frac) not in (float, int) or not 0 <= frac <= 1:
                continue

            raw_frac = float(frac)
            pct = round(raw_frac * 100.0, 1)
            resets_at = _reset_time(bucket.get("reset_time"))
            # A repeated window may never report a looser value than the
            # tightest margin already recorded for that same window label.
            window_key = (pool_key, label)
            if window_key not in window_frac or raw_frac < window_frac[window_key]:
                pools[pool_key][label] = {"remaining_pct": pct, "resets_at": resets_at}
                window_frac[window_key] = raw_frac

            # Compare before rounding and prefer 5h when both windows tie.
            limit = (raw_frac, label == "7d")
            if pool_key not in tightest or limit < tightest[pool_key]:
                tightest[pool_key] = limit
                pools[pool_key]["remaining_pct"] = pct
                pools[pool_key]["window_label"] = label
                pools[pool_key]["resets_at"] = resets_at
                pools[pool_key]["synced_at"] = stamp

    if not tightest:
        return invalid

    status = "ok" if len(tightest) == 2 else "partial"
    result: dict[str, Any] = {
        "status": status,
        "reason": "OK",
        "source": "agy_usage",
        "synced_at": stamp,
        "gemini": pools["gemini"],
        "claude_gpt": pools["claude_gpt"],
    }
    result.update(evaluate_quota_posture(result))
    return result


def fetch_agy_usage(timeout: float = DEFAULT_FETCH_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Run bounded `agy.exe usage --json` with isolated environment; degrade gracefully."""
    binary, err = _resolve_pinned_agy()
    if binary is None:
        return _unknown_result(err or "missing_cli")

    try:
        proc = subprocess.run(
            [str(binary), "usage", "--json"],
            shell=False,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={k: os.environ[k] for k in _ISOLATED_ENV_KEYS if k in os.environ},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode:
            reason = "cli_error"
        else:
            payload = json.loads(proc.stdout)
            return parse_agy_usage(payload)
    except subprocess.TimeoutExpired:
        reason = "timeout"
    except (ValueError, RecursionError):
        reason = "invalid_response"
    except (OSError, RuntimeError):
        reason = "cli_error"

    return _unknown_result(reason)


def _is_usable_cached_quota(cached: Any) -> bool:
    """Only serve a cache whose status, pools and window entries are structurally sane."""
    if not isinstance(cached, dict) or cached.get("status") not in ("ok", "partial"):
        return False
    if evaluate_quota_posture(cached)["mode"] == "UNKNOWN":
        return False
    for key in ("gemini", "claude_gpt"):
        pool = cached.get(key)
        if not isinstance(pool, dict):
            return False
        for window in ("5h", "7d"):
            detail = pool.get(window)
            if detail is None:
                continue
            if not isinstance(detail, dict):
                return False
            if _is_invalid_percentage(detail.get("remaining_pct")):
                return False
    return True


def get_live_quota(
    *,
    data_root: Path | str | None = None,
    ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
    force_refresh: bool = False,
    timeout: float = DEFAULT_FETCH_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Return live Antigravity quota with 60s file cache and UNKNOWN fallback."""
    cache_file = _resolve_cache_path(data_root)
    if not force_refresh and cache_file is not None and cache_file.is_file():
        try:
            # Windows may round equal FILETIME values to adjacent floats.
            # Subtract integer timestamps first, keeping future writes invalid.
            modified_ns = cache_file.stat().st_mtime_ns
            age_ns = time.time_ns() - modified_ns
            if 0 <= age_ns < ttl_seconds * 1_000_000_000:
                cached = json.loads(cache_file.read_text(encoding="utf-8-sig"))
                if _is_usable_cached_quota(cached):
                    cached["cache_hit"] = True
                    cached.update(evaluate_quota_posture(cached))
                    return cached
        except (OSError, ValueError):
            pass

    fresh = fetch_agy_usage(timeout=timeout)
    fresh["cache_hit"] = False
    if fresh.get("status") in ("ok", "partial") and cache_file is not None:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(cache_file.parent), prefix=".agy_usage.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(fresh, fh, ensure_ascii=False, indent=2)
                os.replace(tmp_name, cache_file)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError:
            pass
    return fresh


__all__ = [
    "ADVISOR_CIRCUIT_THRESHOLD_PCT",
    "DEFAULT_CACHE_TTL_SECONDS",
    "DEFAULT_FETCH_TIMEOUT_SECONDS",
    "HUB_RECOVERY_THRESHOLD_PCT",
    "HUB_THIN_THRESHOLD_PCT",
    "evaluate_quota_posture",
    "fetch_agy_usage",
    "get_live_quota",
    "parse_agy_usage",
    "pool_remaining_pct",
]

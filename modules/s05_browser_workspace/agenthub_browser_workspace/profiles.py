"""Profile isolation.

S05 never opens the user's daily browser profile. The only profiles it can
create live under ``<workspace>/browser_home/profiles`` and this module refuses
any path that resolves inside a Chrome/Edge/Firefox user-data directory.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from .errors import ErrorCode, WorkspaceError
from .util import is_inside, safe_name


def _env(name: str) -> str:
    return os.environ.get(name) or ""


def user_browser_profile_dirs() -> List[str]:
    """Known daily-browser user-data roots on this machine (existing only)."""
    local = _env("LOCALAPPDATA")
    roaming = _env("APPDATA")
    candidates: List[str] = []
    if local:
        candidates += [
            os.path.join(local, "Google", "Chrome", "User Data"),
            os.path.join(local, "Google", "Chrome Beta", "User Data"),
            os.path.join(local, "Google", "Chrome SxS", "User Data"),
            os.path.join(local, "Chromium", "User Data"),
            os.path.join(local, "Microsoft", "Edge", "User Data"),
            os.path.join(local, "Microsoft", "Edge Beta", "User Data"),
            os.path.join(local, "Microsoft", "Edge Dev", "User Data"),
        ]
    if roaming:
        candidates += [
            os.path.join(roaming, "Mozilla", "Firefox", "Profiles"),
            os.path.join(roaming, "Opera Software"),
        ]
    return [path for path in candidates if os.path.isdir(path)]


def assert_not_user_profile(path: str) -> str:
    """Raise if ``path`` would touch a daily-browser profile directory."""
    absolute = os.path.abspath(path)
    for root in user_browser_profile_dirs():
        if is_inside(absolute, root) or is_inside(root, absolute):
            raise WorkspaceError(
                ErrorCode.PROFILE_NOT_ALLOWED,
                "拒绝使用用户日常浏览器 profile: %s" % absolute,
                details={"userProfile": root},
                hint="S05 只允许 var/workspaces/<ws>/browser_home/profiles 下的独立目录",
            )
    return absolute


def profile_name(scope: str, project: str, task_id: str) -> str:
    """Stable, filesystem-safe profile identity for a project or a task."""
    if scope == "task":
        return safe_name("task-%s" % task_id, "task", 64)
    return safe_name("proj-%s" % project, "project", 64)


def profile_dir(config, ws_id: str, project: str, task_id: str, scope: Optional[str] = None) -> Dict[str, str]:
    """Create (or reuse) the isolated profile directory for this workspace."""
    chosen_scope = scope or config.profile_scope
    name = profile_name(chosen_scope, project, task_id)
    profiles_root = os.path.join(config.browser_home(ws_id), "profiles")
    directory = os.path.join(profiles_root, name)
    assert_not_user_profile(directory)
    assert_not_user_profile(profiles_root)
    os.makedirs(directory, exist_ok=True)
    return {"scope": chosen_scope, "name": name, "dir": directory, "root": profiles_root}


_COOKIE_FILES = ("Cookies", "Network/Cookies", "Login Data", "History", "Preferences", "Local State",
                 "Default/Cookies", "Default/Network/Cookies", "Default/Login Data",
                 "Default/History", "Default/Preferences")


def describe(profile_dir: str, workspace_root: str) -> Dict[str, Any]:
    """Facts a reviewer can check: where it is, and that it is not a user profile."""
    markers = []
    for rel in _COOKIE_FILES:
        candidate = os.path.join(profile_dir, rel.replace("/", os.sep))
        if os.path.isfile(candidate):
            markers.append(rel)
    return {
        "dir": profile_dir,
        "exists": os.path.isdir(profile_dir),
        "insideWorkspace": is_inside(profile_dir, workspace_root),
        "overlapsUserProfile": any(is_inside(profile_dir, root) for root in user_browser_profile_dirs()),
        "ownCookieStore": any(marker.endswith("Cookies") for marker in markers),
        "ownLocalState": "Local State" in markers,
        "markers": markers,
    }


def isolation_report(profile_dirs: List[str], workspace_root: str) -> Dict[str, Any]:
    entries = [describe(path, workspace_root) for path in profile_dirs]
    user_roots = user_browser_profile_dirs()
    return {
        "userProfileRoots": user_roots,
        "profiles": entries,
        "allInsideWorkspace": all(e["insideWorkspace"] for e in entries) if entries else False,
        "noneOverlapUserProfile": all(not e["overlapsUserProfile"] for e in entries) if entries else False,
        "distinct": len({os.path.normcase(e["dir"]) for e in entries}) == len(entries),
    }

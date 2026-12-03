"""Apply the L01 wiring to a *copy* of the frozen J05 tree.

The production tree is never edited in place by the tests or by this module.
`apply()` refuses a file whose pre-image hash is not the frozen J05 hash, so a
different tree cannot be silently patched.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from . import bootstrap

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"

# SHA-256 of the frozen J05 files this patch was authored against.
PRE_HASH = {
    "agenthub_workers/adapters/__init__.py":
        "cea0dc71ea5d8203548230ca2eafc72d4368b28c0066eb2952ec2e99840f3931",
    "personal/authorization.py":
        "5bfd3d0744d22b0c11b8c3cbb37e47fccb1ea624c3fc2d28997a792b2e98fc94",
    "personal/quota.py":
        "3e3d85d568eb15f63de637c7a5b325451c86ab96d733841c8c15158873eb3ebe",
    "personal/core.py":
        "d5b2c34058fce9a92c8d8c5f25aa7b8c59da4a3f2fe4aaa241ba2c5c19f137ed",
    "personal/controller/session_index.py":
        "d16b5f647fd8c8727c45a479afa324192d2f901f4cd5ab909c86b7ef5bbac362",
}


def _sha(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _replace(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise ValueError("%s: expected exactly one pre-image, found %d" % (label, count))
    return text.replace(old, new, 1)


def _adapters_init(text: str) -> str:
    old_imports = '''from .workbuddy_headless import WorkBuddyHeadlessAdapter

ADAPTERS = {'''
    new_imports = '''from .workbuddy_headless import WorkBuddyHeadlessAdapter


def _deepseek_adapter(client_id, config, broker, state_root):
    """Lazily import the K01 DeepSeek adapter; no hard-coded local path."""
    from k01.adapter import DeepSeekWorkerAdapter
    return DeepSeekWorkerAdapter(config, broker, state_root, client_id=client_id)


def _codex_deep_adapter(client_id, config, broker, state_root):
    """Lazily import the K02 Codex adapter; startup does not require it."""
    from agenthub_codex.adapter import CodexDeepAdapter
    return CodexDeepAdapter(config, broker, state_root)


ADAPTERS = {'''
    text = _replace(text, old_imports, new_imports, "adapters: imports")
    text = _replace(
        text,
        '    "codex": CodexExecAdapter,\n    "codex-cli": CodexExecAdapter,',
        '    "codex": CodexExecAdapter,\n'
        '    "deepseek": _deepseek_adapter,\n'
        '    "deepseek-cli": _deepseek_adapter,\n'
        '    "codex-deep": _codex_deep_adapter,\n'
        '    "codex-cli": CodexExecAdapter,',
        "adapters: ADAPTERS entries")
    text = _replace(
        text,
        '''    if client_id.startswith("antigravity-"):
        return _antigravity_adapter(client_id, config, broker, state_root)
    try:''',
        '''    if client_id.startswith("antigravity-"):
        return _antigravity_adapter(client_id, config, broker, state_root)
    if client_id in {"deepseek", "deepseek-cli"}:
        return _deepseek_adapter(client_id, config, broker, state_root)
    if client_id == "codex-deep":
        return _codex_deep_adapter(client_id, config, broker, state_root)
    try:''',
        "adapters: create_adapter")
    return text


def _authorization(text: str) -> str:
    text = _replace(
        text,
        '''ONLINE_CLIENTS = {
    "antigravity", "codex", "doubao", "workbuddy", "opencode",
}''',
        '''ONLINE_CLIENTS = {
    "antigravity", "codex", "deepseek", "doubao", "workbuddy", "opencode",
}''',
        "authorization: ONLINE_CLIENTS")
    text = _replace(
        text,
        '''    "codex": "codex",
    "doubao": "doubao",''',
        '''    "codex": "codex",
    "codex-deep": "codex",
    "deepseek": "deepseek",
    "deepseek-cli": "deepseek",
    "doubao": "doubao",''',
        "authorization: POLICY_CLIENT")
    text = _replace(
        text,
        '''CLIENT_CAPABILITIES = {
    "codex": ("text", "code", "file_write", "run", "review"),''',
        '''CLIENT_CAPABILITIES = {
    "codex": ("text", "code", "file_write", "run", "review"),
    "deepseek": ("text", "code", "file_write", "run", "review"),''',
        "authorization: capabilities")
    text = _replace(
        text,
        '''    for key in ("codex", "doubao", "workbuddy", "opencode", "antigravity"):
        if text == key or text.startswith(key + "-") or text.startswith(key + "_"):
            return key''',
        '''    for key in ("deepseek", "codex", "doubao", "workbuddy", "opencode", "antigravity"):
        if text == key or text.startswith(key + "-") or text.startswith(key + "_"):
            return key''',
        "authorization: family")
    text = _replace(
        text,
        '''    order.extend(["codex", "doubao", "workbuddy", "opencode", "antigravity", "local"])''',
        '''    order.extend(["deepseek", "codex", "doubao", "workbuddy", "opencode",
                  "antigravity", "local"])''',
        "authorization: candidate order")
    text = _replace(
        text,
        '''           allow_deferred_model: bool = False,
           strict_model: bool = False) -> dict:''',
        '''           allow_deferred_model: bool = False,
           strict_model: bool = False,
           runtime: dict | None = None,
           discovery: dict | None = None,
           reasoning_effort: str | None = None) -> dict:''',
        "authorization: decide signature")
    text = _replace(
        text,
        '''        result = evaluate(project=project, client=client, entrypoint=entry,
                          role=role, model=model, origin=origin,
                          allow_deferred_model=allow_deferred_model)''',
        '''        result = evaluate(project=project, client=client, entrypoint=entry,
                          role=role, model=model, origin=origin,
                          reasoning_effort=reasoning_effort,
                          allow_deferred_model=allow_deferred_model,
                          runtime=runtime, discovery=discovery)''',
        "authorization: decide evaluate")
    text = _replace(
        text,
        '''        role=result["role"], task_id=task_id, step_id=step_id,
        origin=effective_origin)''',
        '''        role=result["role"], task_id=task_id, step_id=step_id,
        origin=effective_origin, runtime=runtime, discovery=discovery,
        reasoning_effort=reasoning_effort)''',
        "authorization: authorize quota")
    return text


def _quota(text: str) -> str:
    text = _replace(
        text,
        '''    "codex": ["codex-local", "client-default"],
    "doubao": ["seed-lite-7b", "client-default"],''',
        '''    "codex": ["codex-local", "client-default"],
    "codex-deep": ["gpt-5", "gpt-5.1-codex", "client-default"],
    "deepseek": ["deepseek-chat", "deepseek-reasoner", "client-default"],
    "doubao": ["seed-lite-7b", "client-default"],''',
        "quota: catalog")
    text = _replace(
        text,
        '''        "codex": {"execute": 0, "plan": 0, "review": 0},
        "doubao": {"execute": 0, "plan": 0, "review": 0},''',
        '''        "codex": {"execute": 0, "plan": 0, "review": 0},
        "codex-deep": {"execute": 0, "plan": 0, "review": 0},
        "deepseek": {"execute": 0, "plan": 0, "review": 0},
        "doubao": {"execute": 0, "plan": 0, "review": 0},''',
        "quota: budgets")
    text = _replace(
        text,
        '''def acquire(*, entrypoint: str, project, client: str, model: str | None = None,
            role: str = "execute", task_id: str | None = None,
            step_id: str | None = None, origin: str | None = None) -> dict:''',
        '''def acquire(*, entrypoint: str, project, client: str, model: str | None = None,
            role: str = "execute", task_id: str | None = None,
            step_id: str | None = None, origin: str | None = None,
            runtime: dict | None = None, discovery: dict | None = None,
            reasoning_effort: str | None = None) -> dict:''',
        "quota: acquire signature")
    text = _replace(
        text,
        '''    auth = authorization.decide(
        client=client, entrypoint=entrypoint, model=model, role=role,
        origin=origin, project=project_dir, allow_deferred_model=False,
        strict_model=True)''',
        '''    auth = authorization.decide(
        client=client, entrypoint=entrypoint, model=model, role=role,
        origin=origin, project=project_dir, allow_deferred_model=False,
        strict_model=True, runtime=runtime, discovery=discovery,
        reasoning_effort=reasoning_effort)''',
        "quota: acquire decide")
    return text


def _core(text: str) -> str:
    text = _replace(
        text,
        'MODE = "PERSONAL_LOCAL"',
        'MODE = "PERSONAL_LOCAL"\n'
        '_L01_WORKERS = frozenset({"deepseek", "codex-deep", "doubao-k03",\n'
        '                          "workbuddy-k03", "opencode-k03"})\n'
        '_L01_WORKER_ALIASES = {\n'
        '    "deepseek": "deepseek", "codex": "codex-deep",\n'
        '    "codex-deep": "codex", "doubao": "doubao",\n'
        '    "doubao-k03": "doubao", "workbuddy": "workbuddy",\n'
        '    "workbuddy-k03": "workbuddy", "opencode": "opencode",\n'
        '    "opencode-k03": "opencode"}\n'
        '\n'
        'def _is_l01_agent(project, agent):\n'
        '    if agent in _L01_WORKERS:\n'
        '        return True\n'
        '    target = _L01_WORKER_ALIASES.get(agent)\n'
        '    if not target:\n'
        '        return False\n'
        '    root = Path(project) / STATE_NAME / "workers"\n'
        '    return any((root / (name + ".json")).exists()\n'
        '               for name in (agent, target))',
        "core: L01 client set")
    text = _replace(
        text,
        '''    else:
        registry = _clients()
        command = None''',
        '''    elif _is_l01_agent(project, agent):
        # L01 owns argv and lifecycle; the symbol below is never executed by
        # the controller, it only keeps the request shape stable.
        command = ["L01_BRIDGE"]
    else:
        registry = _clients()
        command = None''',
        "core: request branch")
    text = _replace(
        text,
        '''                if step["agent"] == "antigravity":
                    result = _run_antigravity_step(project, request)
                else:
                    # local / doubao / opencode keep the exact V1.1 path.
                    result = bridge.execute_step(request)''',
        '''                if step["agent"] == "antigravity":
                    result = _run_antigravity_step(project, request)
                elif _is_l01_agent(project, step["agent"]):
                    from l01.bridge import execute_step as l01_execute_step
                    result = l01_execute_step(request)
                else:
                    # local / doubao / opencode keep the exact V1.1 path.
                    result = bridge.execute_step(request)''',
        "core: dispatch branch")
    text = _replace(
        text,
        '''        auth = authorization.decide(
            client=agent, model=model or None, role=role, entrypoint=entrypoint,
            allow_deferred_model=True, project=project)''',
        '''        auth = authorization.decide(
            client=agent, model=model or None, role=role, entrypoint=entrypoint,
            reasoning_effort=str(spec.get("reasoning_effort") or "") or None,
            allow_deferred_model=True, project=project)''',
        "core: planning reasoning tier")
    text = _replace(
        text,
        '''        target["artifacts"] = artifacts''',
        '''        if result.get("session_id"):
            target["client_session_id"] = result["session_id"]
            target["client_transport"] = result.get("transport")
        target["artifacts"] = artifacts''',
        "core: persist client session")
    return text


def _session_index(text: str) -> str:
    text = _replace(
        text,
        '''def _is_resumable(client_id: str, status: str, session_id: str) -> bool:
    st = str(status or "").upper()
    if st in _NON_RESUMABLE_STATUSES:
        return False
    if not str(session_id or "").strip():
        return False
    if client_id in ("opencode", "workbuddy", "codex"):
        return False
    return st in ("ACTIVE", "PAUSED", "CANCELLED", "COMPLETED", "PENDING", "OPEN", "FAILED")''',
        '''def _is_resumable(client_id: str, status: str, session_id: str,
                  meta: dict | None = None) -> bool:
    st = str(status or "").upper()
    if st in _NON_RESUMABLE_STATUSES:
        return False
    if not str(session_id or "").strip():
        return False
    meta = meta or {}
    if meta.get("resumable") is True:
        return st in ("ACTIVE", "PAUSED", "CANCELLED", "COMPLETED", "PENDING",
                      "OPEN", "FAILED", "RESULT_READY")
    if client_id in ("opencode", "workbuddy"):
        return False
    if client_id == "codex":
        return bool(meta.get("native_session"))
    return st in ("ACTIVE", "PAUSED", "CANCELLED", "COMPLETED", "PENDING", "OPEN", "FAILED")''',
        "session_index: resumable")
    text = _replace(
        text,
        '''    if client_id == "workbuddy":
        return "MANUAL_REQUIRED: follow human handoff in results/ or TASK46 adapter."''',
        '''    if client_id == "codex-deep" and session_id:
        return f"codex exec resume {session_id} (native thread preserved)"
    if client_id == "deepseek" and session_id:
        return f"claude --resume {session_id} (K01 native CLI session)"
    if client_id == "workbuddy":
        return "MANUAL_REQUIRED: follow human handoff in results/ or TASK46 adapter."''',
        "session_index: hints")
    text = _replace(
        text,
        '''    meta: dict[str, Any] | None = None,
    global_index_path: Path | None = None,
) -> dict[str, Any]:''',
        '''    meta: dict[str, Any] | None = None,
    native_session_id: str = "",
    global_index_path: Path | None = None,
) -> dict[str, Any]:''',
        "session_index: native parameter")
    text = _replace(
        text,
        '''    resumable = _is_resumable(cid, status, sid)''',
        '''    meta = dict(meta or {})
    if native_session_id:
        meta.setdefault("native_session", native_session_id)
    resumable = _is_resumable(cid, status, sid, meta)''',
        "session_index: resumable call")
    text = _replace(
        text,
        '''        "meta": dict(meta or {}),''',
        '''        "meta": meta,''',
        "session_index: meta entry")
    text = _replace(
        text,
        '''            sid = str(step.get("antigravity_session_id") or step.get("run_id") or "").strip()''',
        '''            sid = str(step.get("client_session_id")
                      or step.get("antigravity_session_id")
                      or step.get("run_id") or "").strip()''',
        "session_index: sync sid")
    text = _replace(
        text,
        '''                meta={"attempt": step.get("attempt"), "reason_code": step.get("reason_code")},''',
        '''                meta={"attempt": step.get("attempt"), "reason_code": step.get("reason_code"),
                      "native_session": step.get("client_session_id"),
                      "transport": step.get("client_transport")},''',
        "session_index: sync meta")
    return text


TRANSFORMS = {
    "agenthub_workers/adapters/__init__.py": _adapters_init,
    "personal/authorization.py": _authorization,
    "personal/quota.py": _quota,
    "personal/core.py": _core,
    "personal/controller/session_index.py": _session_index,
}


def patched_text(name: str, original: str) -> str:
    return TRANSFORMS[name](original)


def apply(root: Path, *, backup=True) -> dict:
    root = Path(root).resolve()
    applied = []
    for name, transform in TRANSFORMS.items():
        path = root / name
        if not path.is_file():
            raise FileNotFoundError(str(path))
        original = path.read_text(encoding="utf-8")
        expected = PRE_HASH.get(name)
        if expected and _sha(path) != expected:
            raise ValueError("%s: pre-image hash differs from frozen J05" % name)
        if _markers_present(name, original):
            applied.append({"path": name, "already_applied": True})
            continue
        new = transform(original)
        if backup:
            backup_path = root / ".l01_backup" / (name.replace("/", "__") + ".orig")
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup_path)
        tmp = path.with_name(path.name + ".l01.tmp")
        tmp.write_text(new, encoding="utf-8")
        tmp.replace(path)
        applied.append({"path": name, "already_applied": False,
                        "sha256_before": hashlib.sha256(original.encode()).hexdigest(),
                        "sha256_after": hashlib.sha256(new.encode()).hexdigest()})
    return {"schema": "agenthub.l01.mainline-patch/1", "root": str(root),
            "files": applied}


def verify(root: Path) -> dict:
    root = Path(root).resolve()
    checks = {}
    for name in TRANSFORMS:
        path = root / name
        checks[name] = path.is_file() and _markers_present(name, path.read_text(
            encoding="utf-8"))
    return {"schema": "agenthub.l01.patch-verify/1", "root": str(root),
            "ok": all(checks.values()), "checks": checks}


def _markers_present(name: str, text: str) -> bool:
    markers = {
        "agenthub_workers/adapters/__init__.py": "_deepseek_adapter" in text and "codex-deep" in text,
        "personal/authorization.py": '"deepseek"' in text and "reasoning_effort=reasoning_effort" in text,
        "personal/quota.py": '"codex-deep"' in text and "runtime=runtime" in text,
        "personal/core.py": "_L01_WORKERS" in text and "l01.bridge" in text,
        "personal/controller/session_index.py": "codex-deep" in text and "native_session_id" in text,
    }
    return markers[name]


def write_patch_files(root: Path) -> list[Path]:
    """Write unified diffs for review; applying is done by :func:`apply`."""
    import difflib

    root = Path(root).resolve()
    out_dir = ROOT / "patches"
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, transform in TRANSFORMS.items():
        original = (root / name).read_text(encoding="utf-8").splitlines(True)
        new = transform("".join(original)).splitlines(True)
        diff = "".join(difflib.unified_diff(
            original, new, fromfile="a/" + name, tofile="b/" + name, n=3))
        target = out_dir / (name.replace("/", "__") + ".patch")
        target.write_text(diff, encoding="utf-8")
        written.append(target)
    combined = out_dir / "mainline_integration.patch"
    combined.write_text("\n".join(path.read_text(encoding="utf-8")
                                  for path in written), encoding="utf-8")
    return written


def _copy_demo(root: Path) -> Path:
    dest = Path(tempfile.mkdtemp(prefix="l01-tree-"))
    shutil.rmtree(dest)
    shutil.copytree(root, dest, ignore=shutil.ignore_patterns(
        ".git", "__pycache__", ".l01_backup", ".work"))
    return dest


if __name__ == "__main__":
    source = bootstrap.core_root()
    tree = _copy_demo(source)
    print(json.dumps(apply(tree), indent=2))
    print(json.dumps(verify(tree), indent=2))
    print("patched tree:", tree)

"""Disposable project/data-root fixtures for the acceptance cases.

Everything here is synthetic by construction: a stub worker binary (CPython
running a script that speaks the Antigravity event protocol), a temporary Host
Trust root sealed in the temporary data root, and a project policy that only
covers that temporary project. No real provider binary, credential or model is
used, and the owner's real AgentHub data root is never touched.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from .env import PYTHON, REPO, test_env

STUB_WORKER = r'''
import json, os, sys, time
from pathlib import Path

mode = os.environ.get("AH_TEST_MODE", "ok")
report_model = os.environ.get("AH_TEST_REPORT_MODEL", "")
cwd = Path.cwd()

# Launch counter: every worker launch appends one line, so the acceptance can
# prove that a refused replay never reached the worker again.
counter = Path(os.environ["AH_TEST_COUNTER"])
with counter.open("a", encoding="utf-8") as handle:
    handle.write("launch\n")

if mode == "sleep":
    time.sleep(30)
    sys.exit(0)

if mode == "silent":
    # Artifact written, but the protocol receipt is missing.
    out = cwd / "outputs" / "out.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("silent-output\n", encoding="utf-8")
    sys.exit(0)

if mode == "missing_artifact":
    print(json.dumps({"event": "init", "conversation_id": "conv-d07",
                      "init": {"cwd": str(cwd), "model": report_model}}), flush=True)
    print(json.dumps({"event": "result", "result": {
        "conversation_id": "conv-d07", "status": "SUCCESS", "response": "done",
        "num_turns": 1, "model": report_model,
        "usage": {"input_tokens": 10, "output_tokens": 5}}}), flush=True)
    sys.exit(0)

if mode == "fail":
    sys.stderr.write("synthetic fatal failure\n")
    sys.exit(2)

out = cwd / "outputs" / "out.txt"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text("antigravity-synthetic-output\n", encoding="utf-8")
# Parallel dispatch declares disjoint outputs per worker; the synthetic worker
# simply produces every declared name so integration can verify each hash.
for extra in ("a.txt", "b.txt"):
    (cwd / "outputs" / extra).write_text(f"parallel-{extra}\n", encoding="utf-8")
init_ev = {"event": "init", "conversation_id": "conv-d07", "init": {"cwd": str(cwd)}}
res_ev = {"event": "result", "result": {
    "conversation_id": "conv-d07", "status": "SUCCESS", "response": "done",
    "num_turns": 1, "usage": {"input_tokens": 120, "cached_input_tokens": 40,
                              "output_tokens": 30}}}
if report_model:
    init_ev["init"]["model"] = report_model
    res_ev["result"]["model"] = report_model
print(json.dumps(init_ev), flush=True)
print(json.dumps(res_ev), flush=True)
sys.exit(0)
'''


def sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def write_stub(workspace_root: Path) -> Path:
    stub = workspace_root / "stub_worker.py"
    stub.write_text(STUB_WORKER, encoding="utf-8")
    return stub


def init_git_project(project: Path) -> str:
    """Real git repo (parallel dispatch requires a clean tracked tree)."""
    def git(*args: str) -> str:
        proc = subprocess.run(
            ["git", "-C", str(project), "-c", "user.name=D07", "-c", "user.email=d07@localhost", *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        if proc.returncode:
            raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr[:400]}")
        return proc.stdout.strip()

    git("init", "-q", "-b", "main")
    (project / "README.md").write_text("d07 acceptance project\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-q", "-m", "d07 base")
    return git("rev-parse", "HEAD")


def provision_host_trust(data_root: Path) -> dict:
    """Real LOCAL_TRUSTED_OWNER provisioning (DPAPI-sealed keys) in the temp root."""
    env = test_env(data_root)
    code = (
        "import json,sys;"
        "from agenthub_workers import host_trust;"
        "r=host_trust.provision_local_owner_trust("
        "acknowledgement=host_trust.BACKEND_ACKS['windows-job']);"
        "print(json.dumps({'ok':bool(r.get('ok')),'code':r.get('code'),"
        "'host_instance_id':r.get('host_instance_id')}))"
    )
    proc = subprocess.run([PYTHON, "-B", "-X", "utf8", "-c", code], cwd=str(REPO), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if proc.returncode:
        return {"ok": False, "code": "PROVISION_FAILED", "stderr": proc.stderr[-2000:]}
    line = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    return json.loads(line[-1]) if line else {"ok": False, "code": "NO_OUTPUT", "stdout": proc.stdout}


def add_trust_root(project: Path, data_root: Path, *, provider: str = "antigravity-cli",
                   model: str = "gemini-4-neon-high", daily_limit: int = 20) -> dict:
    env = test_env(data_root)
    payload = {"project": str(project), "provider": provider, "model": model, "limit": daily_limit}
    code = (
        "import json,sys;"
        "from agenthub_workers import trust_policy;"
        "p=json.loads(sys.argv[1]);"
        "r=trust_policy.add_trust_root(p['project'],providers=[p['provider']],"
        "auto_allow_models=[p['model']],daily_auto_limit=p['limit']);"
        "print(json.dumps({'ok':True,'root_id':r.get('root_id')}))"
    )
    proc = subprocess.run([PYTHON, "-B", "-X", "utf8", "-c", code, json.dumps(payload)],
                          cwd=str(REPO), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    if proc.returncode:
        return {"ok": False, "code": "TRUST_ROOT_FAILED", "stderr": proc.stderr[-2000:]}
    line = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    return json.loads(line[-1]) if line else {"ok": False, "code": "NO_OUTPUT"}


def write_provider_pin(data_root: Path, provider: str, executable: Path) -> Path:
    payload = {
        "schema": "agenthub.providers-local/1",
        "providers": {
            provider: {
                "executable": str(executable),
                "executable_sha256": sha256_file(executable),
                "source": "r17-d07-synthetic-pin",
            }
        },
    }
    return _write_json(data_root / "config" / "providers.local.json", payload)


def record_runtime_probe(data_root: Path, client: str, executable: Path) -> dict:
    env = test_env(data_root)
    code = (
        "import json,sys;"
        "from l01 import runtime_probe;"
        "p=json.loads(sys.argv[1]);"
        "doc=runtime_probe.probe(p['client'],p['exe'],approved_by='r17-d07');"
        "path=runtime_probe.record(doc) if doc.get('ok') else None;"
        "print(json.dumps({'ok':bool(doc.get('ok')),'code':doc.get('code'),"
        "'path':str(path) if path else None}))"
    )
    payload = {"client": client, "exe": str(executable)}
    proc = subprocess.run([PYTHON, "-B", "-X", "utf8", "-c", code, json.dumps(payload)],
                          cwd=str(REPO), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    line = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    return json.loads(line[-1]) if line else {"ok": False, "code": "NO_OUTPUT",
                                              "stderr": proc.stderr[-1500:]}


def write_worker_profile(project: Path, client_key: str, *, executable: Path,
                         argv_prefix: list[str], model: str, timeout: int = 30,
                         real_mode: bool = True, test_only: bool = False) -> Path:
    """Owner-written profile. E03 writes an explicit TEST_ONLY synthetic profile."""
    body = {
        "enabled": True,
        "test_only": bool(test_only),
        "real_mode": bool(real_mode and not test_only),
        "preflight_approved": bool(test_only),
        "real_preflight_approved": bool(real_mode and not test_only),
        "execution_tier": "TEST_ONLY" if test_only else "LOCAL_TRUSTED_OWNER",
        "executable": str(executable),
        "executable_sha256": sha256_file(executable),
        "argv_prefix": argv_prefix,
        "model": model,
        "auth_mode": "synthetic_stub" if test_only else "antigravity_login",
        "subscription_status": "synthetic" if test_only else "available",
        "login_verified": False if test_only else True,
        "timeout_seconds": timeout,
        "env_allowlist": ["AH_TEST_MODE", "AH_TEST_PROVIDER", "AH_TEST_REPORT_MODEL",
                          "AH_TEST_COUNTER", "AGENTHUB_TEST_DATA_ROOT"],
    }
    return _write_json(project / ".agenthub_personal" / "workers" / f"{client_key}.json", body)


def write_data_root_meta(data_root: Path) -> Path:
    """Seal the disposable root as a test root (the product resolver checks mode)."""
    return _write_json(data_root / "data_root.meta.json", {
        "schema": "agenthub.data-root/1",
        "mode": "test",
        "created_by": "r17-e03-test-host",
        "product": "AgentHub",
    })


def write_synthetic_manifest(workspace, *, model: str, stub: Path,
                             provider: str = "antigravity-cli") -> Path:
    """Register exactly one synthetic service for the isolated E03 host."""
    document = {
        "schema": "agenthub.e03.synthetic-host/1",
        "tier": "TEST_ONLY",
        "synthetic": True,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "data_root": str(Path(workspace.data_root).resolve()),
        "project": str(Path(workspace.project).resolve()),
        "services": [{
            "provider": provider,
            "model": model,
            "service_id": "synthetic.%s.%s" % (provider, model),
            "worker": {
                "kind": "python_stub",
                "script": str(Path(stub).resolve()),
                "sha256": sha256_file(stub),
            },
        }],
        "notes": "R17-E03 isolated acceptance host; no real provider or account",
    }
    return _write_json(Path(workspace.root) / "e03_test_host.json", document)


def write_project_policy(project: Path, client_key: str, models: list[str],
                         *, default_project: bool = True) -> Path:
    payload = {
        "projects": {
            project.name: {
                "enabled": True,
                client_key: {
                    "enabled": True,
                    "auth_status": "logged_in",
                    "subscription_status": "available",
                    "models": list(models),
                },
            }
        }
    }
    if default_project:
        payload["default_project"] = project.name
    return _write_json(project / ".agenthub_personal" / "worker_policy.json", payload)


def write_budget_override(project: Path, client_key: str, limit: int) -> Path:
    return _write_json(project / ".agenthub_personal" / "state" / "budget_overrides.json",
                       {"budgets": {client_key: {"execute": int(limit)}}})


def grant_launch_budget(project: Path, data_root: Path, *, client: str, amount: int) -> dict:
    """Seed the real quota ledger bucket (the product's own ``quota.grant`` API)."""
    env = test_env(data_root)
    payload = {"project": str(project), "client": client, "amount": int(amount)}
    code = (
        "import json,sys;"
        "from personal import quota;"
        "p=json.loads(sys.argv[1]);"
        "r=quota.grant(p['project'],p['client'],amount=p['amount']);"
        "print(json.dumps({'ok':True,'result':r}))"
    )
    proc = subprocess.run([PYTHON, "-B", "-X", "utf8", "-c", code, json.dumps(payload)],
                          cwd=str(REPO), env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    line = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
    if proc.returncode or not line:
        return {"ok": False, "code": "GRANT_FAILED", "stderr": proc.stderr[-2000:]}
    return json.loads(line[-1])


def prepare_dispatch_case(workspace, *, model: str = "gemini-4-neon-high",
                          launches: int = 3, timeout: int = 30) -> dict:
    """Full synthetic owner path: trust root, provider pin, probe, policy, worker."""
    stub = write_stub(workspace.root)
    counter = workspace.root / "launch_counter.txt"
    counter.write_text("", encoding="utf-8")

    trust = provision_host_trust(workspace.data_root)
    if not trust.get("ok"):
        return {"ok": False, "stage": "host_trust", "detail": trust}
    write_data_root_meta(workspace.data_root)
    root = add_trust_root(workspace.project, workspace.data_root, model=model)
    if not root.get("ok"):
        return {"ok": False, "stage": "trust_root", "detail": root}
    pin = write_provider_pin(workspace.data_root, "antigravity-cli", Path(PYTHON))
    probe = record_runtime_probe(workspace.data_root, "antigravity", Path(PYTHON))
    if not probe.get("ok"):
        return {"ok": False, "stage": "runtime_probe", "detail": probe}

    write_worker_profile(workspace.project, "antigravity", executable=Path(PYTHON),
                         argv_prefix=[str(stub)], model=model, timeout=timeout,
                         test_only=True)
    write_project_policy(workspace.project, "antigravity", [model])
    write_budget_override(workspace.project, "antigravity", launches)
    granted = grant_launch_budget(workspace.project, workspace.data_root,
                                  client="antigravity-cli", amount=launches)
    if not granted.get("ok"):
        return {"ok": False, "stage": "launch_budget", "detail": granted}
    manifest = write_synthetic_manifest(workspace, model=model, stub=stub)

    extra_env = {
        "AGENTHUB_AGY_EXE": str(PYTHON),
        "AH_TEST_PROVIDER": "antigravity",
        "AH_TEST_REPORT_MODEL": model,
        "AH_TEST_MODE": "ok",
        "AH_TEST_COUNTER": str(counter),
        # The D07 stdio client selects the E03 launcher from this harness-only
        # variable; the product server never reads it.
        "R17_D07_HOST": "e03",
        "AGENTHUB_E03_TEST_PROFILE": str(manifest),
    }
    return {"ok": True, "stub": str(stub), "counter": str(counter), "env": extra_env,
            "trust": trust, "trust_root": root, "probe": probe,
            "pin": str(pin), "project": str(workspace.project),
            "e03_manifest": str(manifest)}
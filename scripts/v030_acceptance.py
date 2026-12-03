# -*- coding: utf-8 -*-
"""v0.3.0-dev deployment acceptance (offline, no model call).

Covers: program/data root separation, version handshake, the eight-page console,
N02 draft -> approval -> run -> result -> export, refusal paths (no TTY, no
approval, path escape, unknown project), UNCERTAIN reconcile with no replay, the
N04 engineering workflow, the N05 codex/codex-deep identity chain and the
panel's removed approval endpoints.

Writes evidence under ``<data>/evidence/v030_acceptance-<stamp>/``.
"""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT), str(ROOT / "src"), str(ROOT / "app")):
    if str(extra) not in sys.path:
        sys.path.insert(0, extra)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


class Runner:
    def __init__(self, root: Path, data: Path):
        self.root = root
        self.data = data
        self.cmd = root / "agenthub-admin.cmd"
        self.checks = []
        self.env = dict(os.environ)
        self.env.update({
            "AGENTHUB_DATA_DIR": str(data),
            "AGENTHUB_N02_CONFIG": str(data / "config" / "n02.json"),
            "AGENTHUB_ENGINEERING_ROOT": str(data / "engineering"),
            "L05_DATA_DIR": str(data),
            "AGENTHUB_RUNTIME_SELECTOR": str(data / "runtime" / "ACTIVE_BASELINE.json"),
        })
        os.environ.update(self.env)

    def cli(self, args, timeout=240) -> dict:
        completed = subprocess.run(["cmd.exe", "/c", str(self.cmd), *args],
                                   cwd=str(self.root), capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=timeout,
                                   env=self.env)
        return {"argv": args, "rc": completed.returncode,
                "stdout": completed.stdout.strip(), "stderr": completed.stderr.strip()}

    def check(self, name, ok, detail=""):
        self.checks.append({"name": name, "ok": bool(ok), "detail": detail})
        print("  [%s] %s%s" % ("OK" if ok else "FAIL", name,
                               (" — " + str(detail)[:180]) if detail else ""))
        return ok


def _draft(task_id: str, project: str, *, files=("requirement.md", "notes.md", "pricing.py"),
           expected=("requirements.json", "synthetic_check.json"), key=None, salt=""):
    return {
        "schema": "agenthub.n02.task-draft/1",
        "task_id": task_id,
        "project_id": project,
        "goal": "v0.3.0 deployment acceptance for %s %s" % (project, salt),
        "constraints": ["Read-only inputs; no project code is executed",
                        "Zero model launches", "One deterministic pass, no retry"]
        + ([salt] if salt else []),
        "allowed_files": list(files),
        "expected_artifacts": list(expected),
        "required_capabilities": ["deterministic", "text"],
        "preferred_worker": "local",
        "budget": {"max_model_launches": 0, "max_runtime_seconds": 120},
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=6))
        .isoformat(timespec="seconds").replace("+00:00", "Z"),
        "idempotency_key": key or ("v030-acc-" + task_id),
    }


def _write_draft(cfg, task_id: str, draft) -> Path:
    path = Path(cfg.inbox) / (task_id + ".task.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8", newline="\n")
    return path


def _http_session(base):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.open(base + "/", timeout=10).read()
    boot = json.loads(opener.open(base + "/api/l05/bootstrap", timeout=10).read())
    token = ((boot.get("data") or {}).get("security") or {}).get("state_token")
    return opener, {"X-L05-Token": token, "Accept": "application/json"}


def panel_checks(r, base: str) -> None:
    try:
        opener, headers = _http_session(base)
    except Exception as exc:  # noqa: BLE001
        r.check("panel.reachable", False, "%s: %s" % (type(exc).__name__, exc))
        return
    r.check("panel.reachable", True, base)
    views = ["home", "ai", "tasks", "workspace", "cost", "files", "history", "settings"]
    expected_block = {"home": "v030_runtime", "ai": "v030_clients", "tasks": "v030_tasks",
                      "workspace": "v030_workflows", "cost": "v030_cost"}
    for view in views:
        try:
            with opener.open(urllib.request.Request(base + "/api/l05/" + view, headers=headers),
                             timeout=30) as resp:
                body = json.loads(resp.read())
            doc = body.get("data") or {}
            blocks = doc.get("blocks") or {}
            want = expected_block.get(view)
            ok = bool(body.get("ok")) and (want is None or want in blocks)
            r.check("panel.view.%s" % view, ok,
                    "blocks=%s" % sorted(blocks.keys())[:8])
        except Exception as exc:  # noqa: BLE001
            r.check("panel.view.%s" % view, False, "%s: %s" % (type(exc).__name__, exc))
    # Panel approval channel must stay removed.
    req = urllib.request.Request(base + "/api/l05/approve", data=b"{}", headers=headers,
                                method="POST")
    try:
        opener.open(req, timeout=10)
        r.check("panel.approval_endpoint_removed", False, "unexpected 2xx")
    except urllib.error.HTTPError as exc:
        r.check("panel.approval_endpoint_removed", exc.code == 410, "HTTP %s" % exc.code)
    except Exception as exc:  # noqa: BLE001
        r.check("panel.approval_endpoint_removed", False, "%s: %s" % (type(exc).__name__, exc))


def n02_checks(r, cfg, store_mod, intake, approval, controller, evidence: Path) -> None:
    stamp = _stamp()
    ok_id = "N02-V030-OK-" + stamp
    bad_path_id = "N02-V030-PATH-" + stamp
    bad_proj_id = "N02-V030-PROJ-" + stamp
    unc_id = "N02-V030-UNC-" + stamp

    _write_draft(cfg, ok_id, _draft(ok_id, "v030-demo", salt="deploy acceptance " + stamp))
    _write_draft(cfg, bad_path_id, _draft(bad_path_id, "v030-demo",
                                          files=("requirement.md", "../escape.md")))
    _write_draft(cfg, bad_proj_id, _draft(bad_proj_id, "unknown-project"))
    r.cli(["task-scan"])
    r.cli(["task-scan"])  # idempotent second pass

    store = store_mod.open_store(cfg.ledger)
    try:
        def state_of(tid):
            try:
                return store.task(tid)["state"]
            except store_mod.StoreError:
                return None
        states = {tid: state_of(tid) for tid in (ok_id, bad_path_id, bad_proj_id)}
        r.check("n02.valid_draft_received", states[ok_id] == "RECEIVED", states[ok_id])
        r.check("n02.path_escape_rejected", states[bad_path_id] is None, states[bad_path_id])
        r.check("n02.unknown_project_rejected", states[bad_proj_id] is None,
                states[bad_proj_id])
    finally:
        store.close()

    before = r.cli(["task-run", ok_id])
    r.check("n02.run_before_approval_refused",
            before["rc"] == 1 and "APPROVAL_REQUIRED" in (before["stdout"] + before["stderr"]),
            before["stderr"][:120])

    tty = r.cli(["task-approve", ok_id])
    text = (tty["stdout"] + tty["stderr"]).lower()
    r.check("n02.approve_requires_tty", tty["rc"] != 0 and ("tty" in text or "控制台" in text),
            "rc=%s" % tty["rc"])

    store = store_mod.open_store(cfg.ledger)
    try:
        approved = approval.approve(cfg, store, ok_id, console="v030 acceptance (non-TTY API)")
        r.check("n02.binding_approval", approved["task"]["state"] == "APPROVED",
                approved["approval_digest"][:12])
    finally:
        store.close()

    run = r.cli(["task-run", ok_id])
    r.check("n02.run_succeeded",
            run["rc"] == 0 and "status=SUCCEEDED" in run["stdout"], run["stdout"][-160:])
    result = r.cli(["task-result", ok_id, "--max-bytes", "600"])
    r.check("n02.result_readable", result["rc"] == 0 and len(result["stdout"]) > 0,
            "bytes=%s" % len(result["stdout"]))
    export = r.cli(["task-export", ok_id])
    r.check("n02.export_hash_verified", export["rc"] == 0, export["stdout"][-160:])

    # UNCERTAIN: approve, enter RUNNING without executing, reconcile locally.
    _write_draft(cfg, unc_id, _draft(unc_id, "v030-demo",
                                    salt="crash-simulation-path " + stamp))
    r.cli(["task-scan"])
    store = store_mod.open_store(cfg.ledger)
    try:
        approval.approve(cfg, store, unc_id, console="v030 acceptance (crash simulation)")
        task = store.task(unc_id)
        store.begin_execution(unc_id, approval_digest=task["approval_digest"])
        replay = r.cli(["task-run", unc_id])
        r.check("n02.running_not_replayed", replay["rc"] != 0,
                replay["stderr"][:120])
        store.mark_uncertain(unc_id, reason="v030 acceptance crash simulation",
                             controller_status="LOCAL_RECONCILE_UNCERTAIN")
        r.check("n02.reconcile_uncertain", store.task(unc_id)["state"] == "UNCERTAIN")
        refused = r.cli(["task-run", unc_id])
        r.check("n02.uncertain_no_replay",
                refused["rc"] != 0 and "UNCERTAIN" in (refused["stdout"] + refused["stderr"]))
    finally:
        store.close()

    rejects = sorted((Path(cfg.reject_dir).glob("*.json")))
    codes = []
    for path in rejects[-4:]:
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        codes.extend(str(c) for c in (doc.get("reasons") or doc.get("codes") or []))
    (evidence / "n02_states.json").write_text(json.dumps({
        "ok_task": ok_id, "uncertain_task": unc_id, "reject_codes": codes,
        "reject_files": [p.name for p in rejects[-4:]],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def workflow_checks(r, data: Path, evidence: Path) -> None:
    manifest = data / "engineering" / "batches" / "v030_smoke.json"
    r.check("n04.batch_manifest", manifest.is_file(), str(manifest))
    draft = r.cli(["workflow-draft", "--manifest", str(manifest)])
    r.check("n04.draft_created", draft["rc"] == 0, draft["stdout"][-120:])
    run = r.cli(["workflow-run", "--batch", "B_V030"])
    r.check("n04.run_completed", run["rc"] == 0, run["stdout"][-160:])
    results = sorted((data / "engineering" / "tasks").glob("*/RESULT.json"))
    r.check("n04.result_json", bool(results), "%d result(s)" % len(results))
    status = r.cli(["workflow-status", "--batch", "B_V030"])
    r.check("n04.status_ok", status["rc"] == 0, status["stdout"][-120:])
    (evidence / "n04_workflow.json").write_text(json.dumps({
        "manifest": str(manifest), "results": [str(p) for p in results],
        "run_stdout": run["stdout"][-1500:],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def identity_checks(r, evidence: Path) -> None:
    from agenthub_cost import buckets  # noqa: WPS433
    from personal import authorization, core  # noqa: WPS433
    from tools.engineering_ops import budget_policy  # noqa: WPS433
    checks = {
        "authorization.POLICY_CLIENT[codex-deep]": authorization.POLICY_CLIENT.get("codex-deep"),
        "authorization.POLICY_CLIENT[codex]": authorization.POLICY_CLIENT.get("codex"),
        "core.registry(codex)->codex-deep": core._L01_WORKER_ALIASES.get("codex"),
        "core.registry(codex-deep)->codex": core._L01_WORKER_ALIASES.get("codex-deep"),
        "cost.bucket(codex-deep)": buckets.bucket_for("codex-deep"),
        "cost.bucket(codex)": buckets.bucket_for("codex"),
        "budget_policy.bucket(codex-deep)": budget_policy._bucket_client("codex-deep")
        if hasattr(budget_policy, "_bucket_client") else "n/a",
    }
    ok = (checks["authorization.POLICY_CLIENT[codex-deep]"] == "codex"
          and checks["cost.bucket(codex-deep)"] == "codex"
          and checks["cost.bucket(codex)"] == "codex"
          and checks["budget_policy.bucket(codex-deep)"] == "codex")
    r.check("identity.one_canonical_bucket", ok, json.dumps(checks))
    (evidence / "identity_chain.json").write_text(
        json.dumps(checks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--data-root", default=None)
    parser.add_argument("--base", default="http://127.0.0.1:8791")
    parser.add_argument("--skip-panel", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    data = Path(args.data_root or os.environ.get("AGENTHUB_DATA_DIR") or
                (root / "data")).resolve()
    evidence = data / "evidence" / ("v030_acceptance-" + _stamp())
    evidence.mkdir(parents=True, exist_ok=True)
    r = Runner(root, data)

    print("== AgentHub v0.3.0-dev acceptance ==")
    print("root=%s" % root)
    print("data=%s" % data)
    print("evidence=%s" % evidence)

    from agenthub_runtime import handshake, version  # noqa: WPS433
    doc = version.load_manifest(root)
    hello = handshake.hello("l05")
    r.check("runtime.manifest", doc.get("version") == "0.3.0-dev",
            "%s / %s" % (doc.get("version"), doc.get("channel")))
    r.check("runtime.handshake", hello.get("status") == "OK",
            "%s issues=%s" % (hello.get("status"),
                              [i.get("code") for i in hello.get("issues") or []]))
    r.check("runtime.data_root_external",
            data != root and root not in data.parents, str(data))
    r.check("runtime.one_program_root",
            (root / "VERSION.json").is_file() and
            len(list(root.parent.glob("VERSION.json"))) == 0, str(root))

    # N02
    from n02 import approval, config as n02config, controller, intake  # noqa: WPS433
    from n02 import store as store_mod  # noqa: WPS433
    cfg = n02config.load()
    r.check("n02.workflow_bridge_enabled", bool(cfg.workflow_enabled), str(cfg.workflow_root))
    r.check("n02.doctor", r.cli(["task-doctor"])["rc"] == 0)
    n02_checks(r, cfg, store_mod, intake, approval, controller, evidence)
    workflow_checks(r, data, evidence)
    identity_checks(r, evidence)

    from agenthub_cost import policy as cost_policy  # noqa: WPS433
    cost = cost_policy.load(None)
    r.check("n05.policy_shape", isinstance(cost, dict) and "buckets" in cost,
            str(sorted(cost.keys())[:8]))

    if not args.skip_panel:
        panel_checks(r, args.base)

    ok = all(c["ok"] for c in r.checks)
    summary = {"schema": "agenthub.v030.acceptance/1", "ok": ok,
               "checks": r.checks, "root": str(root), "data_root": str(data),
               "evidence": str(evidence), "generated_at": _now_iso()}
    (evidence / "SUMMARY.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    passed = sum(1 for c in r.checks if c["ok"])
    print("\nACCEPTANCE: %s (%d/%d checks)" % ("PASS" if ok else "FAIL",
                                              passed, len(r.checks)))
    print("evidence: %s" % evidence)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

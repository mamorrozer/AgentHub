"""Targeted offline unit tests for the 3 P0 dogfood friction fixes."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import host_trust, owner_lease, provider_cli as cli, trust_policy


# R17-D05: advisor routes fail closed on an unmeasured quota. These tests drive
# real routing, so they pin a measured healthy pool instead of relying on the
# build machine's ambient `agy usage` state.
_HEALTHY_QUOTA = {
    "status": "ok",
    "gemini": {"remaining_pct": 90.0},
    "claude_gpt": {"remaining_pct": 90.0},
}


def _provision_trust(data_root: Path) -> None:
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    ack = host_trust.expected_acknowledgement(backend)
    host_trust.provision_local_owner_trust(
        data_root=data_root,
        backend=backend,
        allowed_providers=["antigravity-cli", "codex"],
        acknowledgement=ack,
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


class _DummyBroker:
    is_host_broker = True
    supports_real_mode = True
    test_only = False

    def __init__(self, data_root=None):
        self.data_root = data_root

    def doctor(self):
        return {
            "status": "READY",
            "reason_code": "OK",
            "trust_profile": "LOCAL_TRUSTED_OWNER",
            "execution_mode": "LOCAL_TRUSTED_OWNER",
            "isolation_claim": "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
            "test_only": False,
            "protocol_test_only": False,
            "host_fact_verification": "VERIFIED",
            "local_owner_ready": True,
            "execution_tier": "LOCAL_TRUSTED_OWNER",
            "production_eligible": False,
            "key_provider_kind": "windows_dpapi" if os.name == "nt" else "posix_mode0600_local",
        }


class DogfoodP0FixesTests(unittest.TestCase):
    def test_workflow_run_review_only_and_review_prompt_file(self):
        from antigravity_worker.adapter import _augment_prompt_with_manifest
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            ws = root / "ws"
            proj = ws / "app"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
            _git(proj, "init")
            _git(proj, "config", "user.email", "t@example.com")
            _git(proj, "config", "user.name", "Tester")
            _git(proj, "add", ".")
            _git(proj, "commit", "-m", "init")
            (proj / "src" / "main.c").write_text("int main(void) { return 1; }\n", encoding="utf-8")

            rprompt = root / "review_prompt.md"
            rprompt.write_text("Check null pointer and integer overflow bugs.", encoding="utf-8")

            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()
            discover_ok = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}

            captured_reqs = []

            def fake_execute_step(req):
                captured_reqs.append(req)
                augmented = _augment_prompt_with_manifest(
                    req["prompt"],
                    {"inputs": [{"path": "inputs/000_main.c", "source_relpath": "src/main.c", "bytes": 32, "sha256": "0" * 64}]},
                    mode="accept-edits",
                )
                req["augmented_prompt"] = augmented
                out = proj / "outputs" / "review_report.md"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("# Review\nNo High/Medium/Low findings.\n", encoding="utf-8")
                return {
                    "status": "RESULT_READY",
                    "reason_code": "OK",
                    "reported_model": req["model"],
                    "model_match": True,
                    "actual_model_requests": 1,
                    "usage": {"total_tokens": 50},
                    "artifacts": [{"path": "outputs/review_report.md", "sha256": "a" * 64, "bytes": 40}],
                }

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA), \
                    patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                _provision_trust(data_root)
                trust_policy.add_trust_root(ws, providers=["antigravity-cli"], data_root=data_root)

                with patch.object(cli, "cmd_workflow_run", return_value={"status": "SUCCEEDED"}) as mock_wf:
                    rc = cli.main([
                        "workflow-run",
                        "--project", str(proj),
                        "--from-git-diff",
                        "--review-only",
                        "--review-prompt-file", str(rprompt),
                        "--review-model", "claude-sonnet-5-5-medium",
                        "--timeout", "420",
                        "--json",
                    ])
                    self.assertEqual(rc, 0)
                    parsed_args = mock_wf.call_args[0][0]
                    self.assertTrue(parsed_args.review_only)
                    self.assertEqual(parsed_args.timeout, 420)

                wf = cli.cmd_workflow_run(SimpleNamespace(
                    project=str(proj),
                    prompt=None,
                    prompt_file=None,
                    prompt_stdin=False,
                    review_only=True,
                    review_prompt_file=str(rprompt),
                    expected_artifact=None,
                    input=None,
                    from_git_diff="AUTO",
                    max_diff_files=24,
                    max_diff_bytes=524288,
                    no_diff_deps=False,
                    review_input=None,
                    review_artifact="outputs/review_report.md",
                    verify_cmd=f'"{cli.sys.executable}" -c "print(\'verify ok\')"',
                    verify_timeout=30,
                    auto_repair=False,
                    provider="antigravity-cli",
                    implement_model="gemini-4-hydrogen-medium",
                    review_model="claude-sonnet-5-5-medium",
                    effort=None,
                    grant_launches=10,
                    hours=8,
                    timeout=420,
                    yes=True,
                    test_harness=True,
                ))
                self.assertEqual(wf["status"], "SUCCEEDED")
                self.assertEqual(wf["model_requests"], 1)
                self.assertNotIn("implement", wf["stages"])
                self.assertIn("verify", wf["stages"])
                self.assertIn("independent_review", wf["stages"])
                self.assertEqual(len(captured_reqs), 1)
                req = captured_reqs[0]
                self.assertEqual(req["timeout_seconds"], 420)
                self.assertEqual(req["operation_kind"], "readonly_review")
                self.assertIn(cli.HEADLESS_TOOL_GUARDRAIL, req["prompt"])
                self.assertIn("Check null pointer and integer overflow bugs.", req["prompt"])
                self.assertIn("[Staged Inputs:", req["augmented_prompt"])
                self.assertIn("src/main.c", req["augmented_prompt"])

    def test_timeout_override_and_zero_token_plus_uncertain_quota_recovery(self):
        from antigravity_worker.adapter import AntigravityCliWorkerAdapter
        from l01 import bridge, runtime_probe
        from personal import quota
        from tools.engineering_ops.quota_state import QuotaState

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            proj = root / "proj"
            (proj / ".agenthub_personal" / "workers").mkdir(parents=True)
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "a.c").write_text("int a = 1;\n", encoding="utf-8")

            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch("agenthub_workers.provider_config.get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch.object(runtime_probe, "valid", return_value=True):
                _provision_trust(data_root)
                owner_lease.grant_lease(proj, providers=["antigravity-cli"], hours=8, data_root=data_root)
                (proj / ".agenthub_personal" / "worker_policy.json").write_text(
                    json.dumps({
                        "projects": {
                            proj.name: {
                                "enabled": True,
                                "antigravity": {
                                    "enabled": True,
                                    "auth_status": "logged_in",
                                    "subscription_status": "available",
                                    "models": ["claude-sonnet-5-5-medium"],
                                },
                            }
                        }
                    }),
                    encoding="utf-8",
                )
                (proj / ".agenthub_personal" / "workers" / "antigravity.json").write_text(
                    json.dumps({
                        "enabled": True,
                        "real_mode": True,
                        "real_preflight_approved": True,
                        "execution_tier": "LOCAL_TRUSTED_OWNER",
                        "model": "claude-sonnet-5-5-medium",
                        "timeout_seconds": 180,
                    }),
                    encoding="utf-8",
                )
                quota.grant(str(proj), "antigravity-cli", "execute", 3)

                seen_prepare_timeouts = []

                class _FakeAdapter:
                    def __init__(self, cfg, run_root_base):
                        self.cfg = cfg
                        self.run_root_base = run_root_base

                    def _run_root(self, task):
                        return self.run_root_base / str(task["run_id"])

                    def _state_for(self, task):
                        rr = self._run_root(task)
                        return SimpleNamespace(get=lambda: {
                            "status": "FAILED",
                            "stdout_path": str(rr / "stdout.log"),
                            "stderr_path": str(rr / "stderr.log"),
                        })

                    def prepare(self, task):
                        seen_prepare_timeouts.append(self.cfg.get("timeout_seconds"))
                        rr = self._run_root(task)
                        rr.mkdir(parents=True, exist_ok=True)
                        (rr / "stdout.log").write_text("", encoding="utf-8")
                        (rr / "stderr.log").write_text("401 authentication required\n", encoding="utf-8")
                        return {"status": "PREPARED"}

                    def start(self, task):
                        return {"status": "STARTED", "data": {"launch": {"host_fact_verified": True}}}

                    def poll(self, task):
                        return {
                            "status": "BLOCKED",
                            "reason_code": "UNAUTHENTICATED",
                            "reason_detail": "authentication required",
                        }

                def fake_adapter(key, cfg, broker_obj, state_root, gate):
                    return _FakeAdapter(cfg, state_root / "runs")

                template = {
                    "project": str(proj),
                    "task_id": "t-unauth",
                    "plan_id": "p-unauth",
                    "step_id": "s-unauth",
                    "run_id": "r-unauth",
                    "attempt": 1,
                    "attempt_id": "att-unauth-1",
                    "agent": "antigravity",
                    "client_id": "antigravity-cli",
                    "model": "claude-sonnet-5-5-medium",
                    "role": "execute",
                    "origin": "cli",
                    "execution_tier": "LOCAL_TRUSTED_OWNER",
                    "budget": {"unit": "launches", "max_launches": 1},
                    "prompt": "Review",
                    "inputs": ["src/a.c"],
                    "expected_artifacts": ["outputs/review_report.md"],
                    "timeout_seconds": 240,
                }
                with patch.object(bridge, "_adapter", side_effect=fake_adapter):
                    res = bridge.execute_step(
                        dict(template),
                        broker=_DummyBroker(),
                    )
                self.assertEqual(seen_prepare_timeouts, [240], res)
                self.assertEqual(res["status"], "BLOCKED")
                self.assertEqual(res["reason_code"], "UNAUTHENTICATED")
                self.assertEqual(res["quota_settlement"]["action"], "release_zero_token")
                self.assertIn("authentication required", res["stderr_tail"])
                snap = quota.snapshot(proj)
                b = [x for x in snap["buckets"] if x["client"] == "antigravity-cli" and x["role"] == "execute"][0]
                self.assertEqual((b["spent"], b["reserved"], b["remaining"]), (0, 0, 3))

                # No response or token report is not proof of a free launch.
                for n, method in enumerate(("poll", "start"), 1):
                    task = dict(template, task_id=f"lost{n}", step_id=f"s{n}",
                                run_id=f"lost{n}", attempt_id=f"lost-att{n}")
                    with patch.object(bridge, "_adapter", side_effect=fake_adapter), patch.object(
                            _FakeAdapter, method, side_effect=TimeoutError("fixture lost ack")):
                        lost = bridge.execute_step(task, broker=_DummyBroker())
                    self.assertEqual(lost["status"], "UNCERTAIN", lost)
                    bucket = next(x for x in quota.snapshot(proj)["buckets"]
                                  if x["client"] == "antigravity-cli" and x["role"] == "execute")
                    self.assertEqual((bucket["spent"], bucket["reserved"]), (0, n))

                task = dict(template, task_id="lost3", step_id="s3", run_id="lost3",
                            attempt_id="lost-att3")
                with patch.object(bridge, "_adapter", side_effect=fake_adapter), patch.object(
                        bridge, "time") as clock, patch.object(
                        _FakeAdapter, "cancel", create=True, side_effect=TimeoutError()) as cancel:
                    clock.monotonic.side_effect = [0, 300]
                    lost = bridge.execute_step(task, broker=_DummyBroker())
                cancel.assert_called_once()
                self.assertEqual(lost["status"], "UNCERTAIN")
                self.assertEqual(lost["quota_settlement"]["action"], "uncertain")
                bucket = next(x for x in quota.snapshot(proj)["buckets"]
                              if x["client"] == "antigravity-cli" and x["role"] == "execute")
                self.assertEqual((bucket["spent"], bucket["reserved"]), (0, 3))

                # Also verify base.py WorkerAdapter.prepare honors task["timeout_seconds"] > worker_profile.timeout_seconds
                adapter = AntigravityCliWorkerAdapter(
                    {
                        "enabled": True,
                        "real_mode": True,
                        "real_preflight_approved": True,
                        "execution_tier": "LOCAL_TRUSTED_OWNER",
                        "executable": str(fake_exe),
                        "executable_sha256": sha,
                        "timeout_seconds": 180,
                    },
                    _DummyBroker(data_root=data_root),
                    proj / ".agenthub_personal" / "state" / "workers",
                )
                with patch.object(_DummyBroker, "prepare", create=True, side_effect=lambda req: {"status": "PREPARED", "state": "PREPARED", "prepared_id": "prep-mock-1", "host_authorized": True, "grant": {"request_sha256": req["request_sha256"]}}):
                    prep = adapter.prepare({
                        "project": str(proj),
                        "task_id": "t-base",
                        "plan_id": "p-base",
                        "step_id": "s-base",
                        "run_id": "r-base",
                        "attempt": 1,
                        "attempt_id": "att-base-1",
                        "client_id": "antigravity-cli",
                        "model": "claude-sonnet-5-5-medium",
                        "role": "execute",
                        "execution_tier": "LOCAL_TRUSTED_OWNER",
                        "budget": {"unit": "launches", "max_launches": 1},
                        "prompt": "Review",
                        "inputs": [],
                        "expected_artifacts": ["outputs/review_report.md"],
                        "timeout_seconds": 240,
                    })
                self.assertEqual(prep["status"], "PREPARED", prep)
                req_json = json.loads((adapter._run_root({
                    "task_id": "t-base", "plan_id": "p-base", "step_id": "s-base",
                    "run_id": "r-base", "attempt_id": "att-base-1", "client_id": "antigravity-cli",
                }) / "request.json").read_text(encoding="utf-8"))
                self.assertEqual(req_json["timeout_seconds"], 240)
                self.assertEqual(req_json["launch_request"]["timeout_seconds"], 240)

            # Verify QuotaState.reconcile_uncertain_reservations + CLI budget reconcile are idempotent
            db_proj = root / "proj_reconcile"
            db_path = db_proj / ".agenthub_personal" / "state" / "quota.sqlite3"
            with QuotaState(db_path) as qs:
                qs.seed_budget("antigravity-cli", "execute", 5)
                r = qs.reserve(
                    client="antigravity-cli",
                    role="execute",
                    entrypoint="cli",
                    project=db_proj.name,
                    operation_kind="model_call",
                    request_key="stuck-uncertain-1",
                )
                rid = r["reservation_id"]
                qs.begin_launch(rid)
                qs.confirm_started(rid)
                qs.uncertain(rid)
                self.assertEqual(qs.snapshot()["buckets"][0]["reserved"], 1)

            rec1 = cli.cmd_budget(SimpleNamespace(
                budget_cmd="reconcile",
                project=str(db_proj),
                provider="antigravity-cli",
                outcome="released",
                evidence="operator cleanup",
                stale_after_seconds=0,
            ))
            self.assertTrue(rec1["ok"])
            # R17-D02: a STARTED launch may already be billable even when the
            # usage response was lost. Bulk "released" must refuse it; only an
            # explicit zero-token reason or a consumed decision can settle it.
            self.assertEqual(rec1["settled"], 0)
            self.assertEqual(rec1["skipped_started"], [rid])
            self.assertEqual(rec1["remaining_reserved"], 1)
            rec2 = cli.cmd_budget(SimpleNamespace(
                budget_cmd="reconcile",
                project=str(db_proj),
                provider="antigravity-cli",
                outcome="released",
                evidence="operator cleanup",
                stale_after_seconds=0,
            ))
            self.assertEqual(rec2["settled"], 0)
            self.assertEqual(rec2["remaining_reserved"], 1)
            with QuotaState(db_path) as qs:
                charged = qs.resolve(rid, "consumed", evidence="started; charge conservatively")
            self.assertTrue(charged["ok"])
            with QuotaState(db_path) as qs:
                self.assertEqual(qs.snapshot()["buckets"][0]["spent"], 1)
                self.assertEqual(qs.snapshot()["buckets"][0]["reserved"], 0)

    def test_data_root_path_conflict_and_headless_mcp_stderr_propagation(self):
        from antigravity_worker.adapter import AntigravityCliWorkerAdapter
        from l01 import bridge

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            proj = root / "proj"
            proj.mkdir()

            # 1. DATA_ROOT_PATH_CONFLICT must NOT be masked as QUICKSTART_REQUIRED
            conflict_msg = (
                "DATA_ROOT_PATH_CONFLICT: AGENTHUB_DATA_DIR=D:/old/data 与 "
                "config/data_root.json=D:/new/data 不一致"
            )
            with patch("agenthub_workers.host_trust._resolve_data_root", side_effect=RuntimeError(conflict_msg)), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value={"installed": False, "pin_ok": False}), \
                    patch.object(cli, "get_provider_override", return_value={}), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA):
                auth_out = cli.cmd_authorize(SimpleNamespace(
                    project=str(proj), provider="antigravity-cli", model="claude-sonnet-5-5-medium",
                ))
                self.assertFalse(auth_out["ok"])
                self.assertEqual(auth_out["reason_code"], "DATA_ROOT_PATH_CONFLICT")
                self.assertIn("Remove-Item Env:AGENTHUB_DATA_DIR", auth_out["reason_detail"])

                wf_out = cli.cmd_workflow_run(SimpleNamespace(
                    project=str(proj),
                    review_only=True,
                    review_artifact="outputs/review_report.md",
                    provider="antigravity-cli",
                    implement_model="gemini-4-hydrogen-medium",
                    review_model="claude-sonnet-5-5-medium",
                    timeout=180,
                ))
                self.assertEqual(wf_out["status"], "BLOCKED")
                self.assertEqual(wf_out["reason_code"], "DATA_ROOT_PATH_CONFLICT")

            # 2. Headless MCP permission denial in stderr surfaces through adapter -> workflow-run
            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()
            adapter = AntigravityCliWorkerAdapter(
                {
                    "enabled": True,
                    "real_mode": True,
                    "real_preflight_approved": True,
                    "execution_tier": "LOCAL_TRUSTED_OWNER",
                    "executable": str(fake_exe),
                    "executable_sha256": sha,
                    "timeout_seconds": 180,
                },
                _DummyBroker(),
                proj / ".agenthub_personal" / "state" / "workers",
            )
            task = {
                "project": str(proj),
                "task_id": "t-mcp",
                "plan_id": "p-mcp",
                "step_id": "s-mcp",
                "run_id": "r-mcp",
                "attempt": 1,
                "attempt_id": "att-mcp-1",
                "client_id": "antigravity-cli",
                "model": "claude-sonnet-5-5-medium",
                "role": "execute",
                "execution_tier": "LOCAL_TRUSTED_OWNER",
                "budget": {"unit": "launches", "max_launches": 1},
                "prompt": "Review",
                "inputs": [],
                "expected_artifacts": ["outputs/review_report.md"],
                "timeout_seconds": 180,
            }
            with patch.object(_DummyBroker, "prepare", create=True, side_effect=lambda req: {"status": "PREPARED", "state": "PREPARED", "prepared_id": "prep-mock-2", "host_authorized": True, "grant": {"request_sha256": req["request_sha256"]}}):
                adapter.prepare(task)
            rr = adapter._run_root(task)
            (rr / "stdout.log").write_text(
                "\n".join([
                    json.dumps({"event": "init", "conversation_id": "conv-mcp-1", "init": {"cwd": str(rr / "work")}}),
                    json.dumps({"event": "result", "result": {"conversation_id": "conv-mcp-1", "status": "SUCCESS", "model": "claude-sonnet-5-5-medium"}}),
                ]) + "\n",
                encoding="utf-8",
            )
            (rr / "stderr.log").write_text(
                'jetski: no output produced — a tool required the "mcp" permission that headless mode cannot prompt for, so it was auto-denied.\n',
                encoding="utf-8",
            )
            env = adapter._ingest_terminal(
                adapter._state_for(task),
                {"exit_code": 0, "stdout_path": str(rr / "stdout.log"), "stderr_path": str(rr / "stderr.log")},
            )
            self.assertEqual(env["status"], "REJECTED")
            self.assertEqual(env["reason_code"], "HEADLESS_TOOL_PERMISSION_DENIED")
            self.assertIn('required the "mcp" permission', env["reason_detail"])

            # And cmd_workflow_run surfaces failed stage reason_code, detail, and stderr_tail
            data_root = root / "data2"
            (proj / "src").mkdir(exist_ok=True)
            (proj / "src" / "x.c").write_text("int x;\n", encoding="utf-8")
            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value={"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch("l01.runtime_probe.valid", return_value=True), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA), \
                    patch.object(bridge, "execute_step", return_value={
                        "status": "REJECTED",
                        "reason_code": "HEADLESS_TOOL_PERMISSION_DENIED",
                        "detail": "headless tool permission denied",
                        "stderr_tail": 'jetski: required the "mcp" permission',
                        "reported_model": "claude-sonnet-5-5-medium",
                    }):
                _provision_trust(data_root)
                trust_policy.add_trust_root(root, providers=["antigravity-cli"], data_root=data_root)
                wf_fail = cli.cmd_workflow_run(SimpleNamespace(
                    project=str(proj),
                    review_only=True,
                    review_prompt_file=None,
                    expected_artifact=None,
                    input=["src/x.c"],
                    from_git_diff=None,
                    review_input=None,
                    review_artifact="outputs/review_report.md",
                    verify_cmd=None,
                    verify_timeout=30,
                    auto_repair=False,
                    provider="antigravity-cli",
                    implement_model="gemini-4-hydrogen-medium",
                    review_model="claude-sonnet-5-5-medium",
                    effort=None,
                    grant_launches=10,
                    hours=8,
                    timeout=180,
                    yes=True,
                    test_harness=True,
                ))
                self.assertEqual(wf_fail["status"], "FAILED")
                self.assertEqual(wf_fail["failed_stage"], "independent_review")
                self.assertEqual(wf_fail["reason_code"], "HEADLESS_TOOL_PERMISSION_DENIED")
                self.assertIn('required the "mcp" permission', wf_fail["stderr_tail"])


if __name__ == "__main__":
    unittest.main()

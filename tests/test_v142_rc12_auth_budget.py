# -*- coding: utf-8 -*-
"""V1.4.2 RC1.2 red/green regressions for the unified authorization gate.

All ledger paths use a private temp directory (see TMPDIR/TEMP/TMP in the
reproduction commands) and never start a real model worker.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
TOKEN_SAVER_DIR = ROOT / "src" / "token_saver"
if str(TOKEN_SAVER_DIR) not in sys.path:
    sys.path.insert(0, str(TOKEN_SAVER_DIR))

from personal import authorization, core, quota  # noqa: E402
from personal.workers import bridge  # noqa: E402
import agenthub_backend  # noqa: E402
try:
    from agenthub_test_support import owner_enable_codex  # noqa: E402
except ModuleNotFoundError:
    from agenthub_test_support import owner_enable_codex  # noqa: E402


def _close_gateways() -> None:
    states = [entry["gateway"].state for entry in quota._GATEWAYS.values()]
    states += list(quota._RESERVATION_STATE.values())
    for state in states:
        try:
            state.close()
        except Exception:
            pass
    quota._GATEWAYS.clear()
    quota._RESERVATION_STATE.clear()


def _bucket(project: Path) -> dict:
    _close_gateways()
    rows = [b for b in quota.snapshot(project)["buckets"]
            if b["client"] == "codex" and b["role"] == "execute"]
    _close_gateways()
    return rows[0]


def _quota_acquire_under_approved_fixture(**kwargs):
    """Isolate ledger behavior from machine-specific installed CLI discovery."""
    with patch.object(authorization, "decide", return_value={
            "allowed": True, "code": "ALLOW", "reason": "synthetic test authorization",
            "client": kwargs.get("client"), "client_family": "codex",
            "entrypoint": kwargs.get("entrypoint"), "role": kwargs.get("role"),
            "model": kwargs.get("model")}):
        return quota.acquire(**kwargs)


class DefaultAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(_close_gateways)

    def test_codex_has_zero_default_budget(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-default-") as tmp:
            p = owner_enable_codex(tmp)
            decision = _quota_acquire_under_approved_fixture(entrypoint="controller", project=p,
                                     client="codex", model="codex-local", role="execute",
                                     origin="controller")
            self.assertFalse(decision["allowed"], decision)
            self.assertEqual(decision["reason_code"], "BUDGET_ZERO")
            _close_gateways()

    def test_missing_model_is_denied_not_defaulted(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-model-") as tmp:
            p = owner_enable_codex(tmp)
            quota.grant(p, "codex", "execute", 1)
            decision = _quota_acquire_under_approved_fixture(entrypoint="controller", project=p,
                                     client="codex", model=None, role="execute",
                                     origin="controller")
            self.assertFalse(decision["allowed"], decision)
            self.assertEqual(decision["reason_code"], "MODEL_NOT_IN_CATALOG")
            _close_gateways()

    def test_policy_denies_unknown_model_in_strict_mode(self):
        decision = authorization.decide(client="codex", entrypoint="controller",
                                        model="made-up-model", strict_model=True)
        self.assertFalse(decision["allowed"], decision)
        self.assertEqual(decision["reason_code"], "MODEL_NOT_IN_CATALOG")

    def test_unknown_model_is_denied(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-unknown-model-") as tmp:
            p = owner_enable_codex(tmp)
            quota.grant(p, "codex", "execute", 1)
            decision = _quota_acquire_under_approved_fixture(entrypoint="controller", project=p,
                                     client="codex", model="not-a-real-model", role="execute",
                                     origin="controller")
            self.assertFalse(decision["allowed"], decision)
            self.assertEqual(decision["reason_code"], "MODEL_NOT_IN_CATALOG")
            _close_gateways()

    def test_load_policy_does_not_backfill_wildcard(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-wildcard-") as tmp:
            policy_file = Path(tmp) / "policy.json"
            policy_file.write_text(json.dumps({"project_allowlist": ["only-this-project"]}),
                                   encoding="utf-8")
            with patch.object(quota, "policy_path", return_value=policy_file):
                loaded = quota.load_policy()
            self.assertEqual(loaded["project_allowlist"], ["only-this-project"])


class UnifiedGateTests(unittest.TestCase):
    def test_global_forbid_overrides_hybrid_allow(self):
        decision = authorization.decide(client="codex", entrypoint="hybrid",
                                        origin="token_saver",
                                        allow_deferred_model=True)
        self.assertFalse(decision["allowed"], decision)
        self.assertEqual(decision["reason_code"], "PROJECT_REQUIRED_FOR_ONLINE")
        selected = agenthub_backend.select_subtask_executor(
            {"id": "impl", "role": "implement", "goal": "Implement parser"},
            {"risk": "low"}, "hybrid", external_workers=["codex", "local"])
        self.assertEqual(selected["agent"], "local")

    def test_config_cannot_remove_a_hard_lock(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-lock-") as tmp:
            policy_file = Path(tmp) / "policy.json"
            policy_file.write_text(json.dumps({"origin_forbid_clients": {"token_saver": []}}),
                                   encoding="utf-8")
            with patch.object(authorization, "POLICY_PATH", policy_file):
                loaded = authorization.load_policy()
            self.assertIn("codex", loaded["origin_forbid_clients"]["token_saver"])

    def test_all_four_entrypoints_share_the_policy(self):
        for entrypoint in ("cli", "controller", "mcp", "panel"):
            decision = authorization.decide(client="never-seen-client",
                                            entrypoint=entrypoint,
                                            allow_deferred_model=True)
            self.assertFalse(decision["allowed"], (entrypoint, decision))
            self.assertEqual(decision["reason_code"], "UNKNOWN_CLIENT")
        with self.assertRaises(PermissionError):
            core.build_steps([{"step_id": "S1", "role": "implement",
                               "agent": "never-seen-client",
                               "expected_artifacts": ["src/a.py"]}])

    def test_antigravity_guard_fails_closed_on_import_error(self):
        import personal

        with tempfile.TemporaryDirectory(prefix="ah-rc12-guard-") as tmp:
            with patch.dict(sys.modules, {"personal.quota": None}):
                saved = personal.__dict__.pop("quota", None)
                try:
                    guard = core._antigravity_guard(Path(tmp),
                                                    {"agent": "antigravity",
                                                     "role": "implement"})
                finally:
                    if saved is not None:
                        personal.quota = saved
            self.assertIsNotNone(guard, "guard must not fail open")
            self.assertTrue(guard.get("blocked"), guard)
            self.assertEqual(guard["blocked"]["status"], "BLOCKED")
            self.assertEqual(guard["blocked"]["reason_code"], "QUOTA_UNAVAILABLE")


class ReservationClassificationTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(_close_gateways)

    def _grant_and_acquire(self, tmp: Path, step_id: str) -> dict:
        owner_enable_codex(tmp)
        quota.grant(tmp, "codex", "execute", 1)
        return _quota_acquire_under_approved_fixture(entrypoint="controller", project=tmp, client="codex",
                             model="codex-local", role="execute", step_id=step_id,
                             origin="controller")

    def test_failed_after_launch_consumes_reservation(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-launched-") as tmp:
            p = Path(tmp)
            decision = self._grant_and_acquire(p, "launched-failure")
            bridge._settle_external_guard(
                {"decision": decision, "project": p, "client": "codex"},
                {"status": "FAILED", "launch_fact": {"sha256": "a" * 64}})
            bucket = _bucket(p)
            self.assertEqual((bucket["reserved"], bucket["spent"]), (0, 1), bucket)

    def test_failed_before_launch_releases_reservation(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-prelaunch-") as tmp:
            p = Path(tmp)
            decision = self._grant_and_acquire(p, "prelaunch-failure")
            bridge._settle_external_guard(
                {"decision": decision, "project": p, "client": "codex"},
                {"status": "FAILED", "launch_fact": None})
            bucket = _bucket(p)
            self.assertEqual((bucket["reserved"], bucket["spent"]), (0, 0), bucket)

    def test_uncertain_survives_gateway_rebuild(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-uncertain-") as tmp:
            p = Path(tmp)
            decision = self._grant_and_acquire(p, "uncertain")
            bridge._settle_external_guard(
                {"decision": decision, "project": p, "client": "codex"},
                {"status": "UNCERTAIN"})
            bucket = _bucket(p)
            self.assertEqual((bucket["reserved"], bucket["spent"]), (1, 0), bucket)

    def test_explicit_manual_reconcile_commits_with_launch_evidence(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-manual-") as tmp:
            p = Path(tmp)
            decision = self._grant_and_acquire(p, "STEP-01")
            core.project_init(p, "manual reconcile")
            state = core.load_state(p)
            step = next(s for s in state["steps"] if s["step_id"] == "STEP-01")
            step["status"] = "UNCERTAIN"
            step["quota_reservation_id"] = decision["reservation_id"]
            state["budget"]["reserved"] = 1
            core.save_state(p, state)
            result = core.reconcile_manual(p, "STEP-01", "operator",
                                           "launch evidence confirmed",
                                           launch_evidence=True)
            self.assertTrue(result["settlement"].get("ok"), result)
            bucket = _bucket(p)
            self.assertEqual((bucket["reserved"], bucket["spent"]), (0, 1), bucket)
            self.assertEqual(core.load_state(p)["steps"][0]["status"], "PENDING")

    def test_abrupt_child_exit_keeps_reservation_after_restart(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-kill-") as tmp:
            p = owner_enable_codex(tmp)
            quota.snapshot(p)
            quota.grant(p, "codex", "execute", 1)
            child = (
                "import os,sys\n"
                "sys.path.insert(0, %r)\n"
                "from personal import quota\n"
                "from personal import authorization\n"
                "from unittest.mock import patch\n"
                "p=%r\n"
                "with patch.object(authorization,'decide',return_value={'allowed':True,'client':'codex','client_family':'codex','entrypoint':'worker','role':'execute','model':'codex-local'}):\n"
                " d=quota.acquire(entrypoint='worker',project=p,client='codex',"
                "model='codex-local',role='execute',step_id='killed',origin='worker')\n"
                "sys.stdout.write(str(d['allowed'])+'\\n');sys.stdout.flush()\n"
                "os._exit(0)\n" % (str(ROOT), str(p))
            )
            env = os.environ.copy()
            env["PYTHONPATH"] = str(ROOT)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", child],
                                  cwd=str(ROOT), env=env, capture_output=True,
                                  text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "True", proc.stdout)
            bucket = _bucket(p)  # gateway rebuilt from disk, as after a restart
            self.assertEqual((bucket["reserved"], bucket["spent"]), (1, 0), bucket)


class SecurityHardeningTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(_close_gateways)

    def test_c003_antigravity_flags_are_a_gate_not_a_suggestion(self):
        ok, denied = core._antigravity_client_flags_ok({
            "enabled": True, "real_mode": True,
            "real_preflight_approved": False})
        self.assertFalse(ok)
        self.assertIn("real_preflight_approved", denied)
        ok2, denied2 = core._antigravity_client_flags_ok({
            "enabled": True, "real_mode": True,
            "real_preflight_approved": True})
        self.assertTrue(ok2, denied2)

    def test_c004_regress_rejects_shell_interpreter_bypass(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-cmd-") as tmp:
            p = Path(tmp)
            core.project_init(p, "command safety")
            state = core.load_state(p)
            step = state["steps"][0]
            step["acceptance_commands"] = ["cmd /c echo PWNED > pwned.txt"]
            core.save_state(p, state)
            result = core.regress_step(p, step["step_id"])
            self.assertEqual(result["status"], "FAILED", result)
            self.assertEqual(result["reason_code"], "LOCAL_REGRESSION_COMMAND_DENIED")
            self.assertFalse((p / "pwned.txt").exists())

    def test_c005_policy_tightening_reaches_existing_db(self):
        from tools.engineering_ops import quota_state

        with tempfile.TemporaryDirectory(prefix="ah-rc12-tighten-") as tmp:
            state = quota_state.QuotaState(str(Path(tmp) / "quota.sqlite3"))
            try:
                state.set_policy_version("v1")
                state.seed_budget("codex", "execute", 1, force=True)
                self.assertEqual(state.budget("codex", "execute")["limit"], 1)
                state.set_policy_version("v2")
                state.seed_budget("codex", "execute", 0, force=True)
                self.assertEqual(state.budget("codex", "execute")["limit"], 0)
            finally:
                state.close()

    def test_c006_manual_stale_sweep_keeps_uncertain_reservation(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-stale-") as tmp:
            p = owner_enable_codex(tmp)
            quota.grant(p, "codex", "execute", 1)
            decision = _quota_acquire_under_approved_fixture(entrypoint="controller", project=p,
                                     client="codex", model="codex-local",
                                     role="execute", step_id="stale",
                                     origin="controller")
            bridge._settle_external_guard(
                {"decision": decision, "project": p, "client": "codex"},
                {"status": "UNCERTAIN"})
            result = quota.reconcile_stale(p, stale_after_seconds=3600)
            self.assertEqual(result["released"], 0, result)
            self.assertEqual(_bucket(p)["reserved"], 1)

    def test_c007_client_gate_cannot_reenable_codex(self):
        from personal.clients import client_gate

        with tempfile.TemporaryDirectory(prefix="ah-rc12-gatecfg-") as tmp:
            config = Path(tmp) / "client_enable.json"
            config.write_text(json.dumps({
                "codex": {"enabled": True, "executable": sys.executable}}),
                encoding="utf-8")
            with patch.object(client_gate, "config_path", return_value=config):
                ok, reason = client_gate.enabled("codex")
            self.assertFalse(ok, reason)
            self.assertEqual(reason, "CLIENT_FORBIDDEN_FOR_ORIGIN")


class ReviewDefectRegressionTests(unittest.TestCase):
    """C-003..C-007 from the independent RC1.1 read-only review."""

    def setUp(self):
        self.addCleanup(_close_gateways)

    def test_c003_config_false_blocks_native_adapter(self):
        self.assertEqual(core._antigravity_config_denied(
            {"enabled": True, "real_mode": True, "real_preflight_approved": True}), [])
        self.assertEqual(core._antigravity_config_denied(
            {"enabled": True, "real_mode": True, "real_preflight_approved": False}),
            ["real_preflight_approved"])
        self.assertEqual(core._antigravity_config_denied(
            {"enabled": False, "real_mode": False, "real_preflight_approved": None}),
            ["enabled", "real_mode", "real_preflight_approved"])

    def test_c004_shell_and_interpreter_are_denied(self):
        with tempfile.TemporaryDirectory(prefix="ah-rc12-c004-") as tmp:
            p = Path(tmp)
            core.project_init(p, "command gate")
            state = core.load_state(p)
            step = state["steps"][0]
            for command in ("cmd /c echo pwned", "python -c print(1)"):
                step["acceptance_commands"] = [command]
                core.save_state(p, state)
                result = core.regress_step(p, step["step_id"])
                self.assertEqual(result["status"], "FAILED", result)
                self.assertEqual(result["reason_code"],
                                 "LOCAL_REGRESSION_COMMAND_DENIED", result)

    def test_c005_seed_budget_tightening_applies_to_rebuilt_gateway(self):
        from tools.engineering_ops import quota_state

        with tempfile.TemporaryDirectory(prefix="ah-rc12-c005-") as tmp:
            db = Path(tmp) / "quota.sqlite3"
            state = quota_state.QuotaState(str(db))
            try:
                state.seed_budget("codex", "execute", 1)
                self.assertEqual(state.budget("codex", "execute")["limit"], 1)
                state.seed_budget("codex", "execute", 0, force=True)
                self.assertEqual(state.budget("codex", "execute")["limit"], 0)
            finally:
                state.close()

    def test_c006_explicit_stale_reconciliation_is_audited(self):
        from tools.engineering_ops import quota_state

        with tempfile.TemporaryDirectory(prefix="ah-rc12-c006-") as tmp:
            p = Path(tmp)
            db = p / ".agenthub_personal" / "state" / "quota.sqlite3"
            state = quota_state.QuotaState(str(db), clock=lambda: 0.0)
            state.seed_budget("codex", "execute", 1)
            reservation = state.reserve(client="codex", role="execute",
                                        entrypoint="worker", project="p",
                                        operation_kind="model_call",
                                        request_key="stale-test")
            state.close()
            report = quota.reconcile_stale(p, stale_after_seconds=0,
                                           release=False)
            self.assertEqual(report["stale"], 1)
            result = quota.reconcile_stale(p, stale_after_seconds=0,
                                           release=True, by="operator")
            self.assertEqual(result["released"], 0)
            state = quota_state.QuotaState(str(db))
            try:
                snapshot = state.snapshot()
                row = next(r for r in snapshot["reservations"]
                           if r["reservation_id"] == reservation["reservation_id"])
                self.assertEqual(row["state"], "RESERVED")
                self.assertEqual(state.budget("codex", "execute")["reserved"], 1)
            finally:
                state.close()

    def test_c007_registry_cannot_reenable_codex_by_local_config(self):
        from personal.clients import client_gate, registry
        from personal.controller import client_adapters

        with tempfile.TemporaryDirectory(prefix="ah-rc12-c007-") as tmp:
            with patch.object(client_gate, "settings",
                              return_value={"enabled": True, "executable": "codex"}):
                ok, reason = client_gate.enabled("codex")
            self.assertFalse(ok)
            self.assertEqual(reason, "CLIENT_FORBIDDEN_FOR_ORIGIN")
            adapter = client_adapters.BuiltinClientAdapter("codex", ())
            self.assertEqual(adapter.health()["status"], "FORBIDDEN_POLICY")
            self.assertFalse(adapter.build_launch_spec("prompt", str(tmp))["ok"])
            self.assertIsNone(registry.build_command("codex", "prompt", str(tmp)))


if __name__ == "__main__":
    unittest.main()

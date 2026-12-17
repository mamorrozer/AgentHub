# -*- coding: utf-8 -*-
"""V1.4.1 integration acceptance tests (local fixtures only).

These encode the seven review findings from the final integration round.  No
test here sends a real model request or uses a real account.
"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

import agenthub_data_root  # noqa: E402
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from personal.workers import bridge, codex_bridge  # noqa: E402


def _sha(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ArtifactBatchCommitTests(unittest.TestCase):
    """Review A: one missing file must not commit an earlier file."""

    def test_missing_second_artifact_leaves_project_untouched(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-a1-") as tmp:
            project = Path(tmp) / "project"
            run_root = Path(tmp) / "run"
            project.mkdir()
            (run_root / "outputs").mkdir(parents=True)
            (run_root / "outputs" / "a.txt").write_text("new-a", encoding="utf-8")
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            before = {"a.txt": _sha(project / "a.txt"), "b.txt": None}
            records = [
                {"path": "a.txt", "sha256": _sha(run_root / "outputs" / "a.txt")},
                {"path": "b.txt"},
            ]
            copied, error = bridge_artifact_sync(project, run_root, records, before)
            self.assertEqual(copied, [])
            self.assertEqual(error, "ARTIFACT_MISSING")
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "old-a")

    def test_commit_failure_rolls_back_the_whole_batch(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-a2-") as tmp:
            project = Path(tmp) / "project"
            run_root = Path(tmp) / "run"
            project.mkdir()
            (run_root / "outputs").mkdir(parents=True)
            (run_root / "outputs" / "a.txt").write_text("new-a", encoding="utf-8")
            (run_root / "outputs" / "b.txt").write_text("new-b", encoding="utf-8")
            (project / "a.txt").write_text("old-a", encoding="utf-8")
            (project / "b.txt").write_text("old-b", encoding="utf-8")
            before = {"a.txt": _sha(project / "a.txt"),
                      "b.txt": _sha(project / "b.txt")}
            records = [
                {"path": "a.txt", "sha256": _sha(run_root / "outputs" / "a.txt")},
                {"path": "b.txt", "sha256": _sha(run_root / "outputs" / "b.txt")},
            ]
            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(src, dst):
                calls["n"] += 1
                # 2 backups, 1 commit, then fail on the second commit.
                if calls["n"] == 4:
                    raise OSError("simulated commit failure")
                return real_replace(src, dst)

            with mock.patch.object(codex_bridge.os, "replace", side_effect=flaky_replace):
                copied, error = bridge_artifact_sync(project, run_root, records, before)
            self.assertEqual(copied, [])
            self.assertEqual(error, "ARTIFACT_COMMIT_FAILED_ROLLED_BACK")
            self.assertEqual((project / "a.txt").read_text(encoding="utf-8"), "old-a")
            self.assertEqual((project / "b.txt").read_text(encoding="utf-8"), "old-b")
            leftovers = list(project.glob("*.task45.*"))
            self.assertEqual(leftovers, [])


def bridge_artifact_sync(project, run_root, records, before):
    return codex_bridge._sync_artifacts(project, run_root, records, before)


class CodexCancelTests(unittest.TestCase):
    """Review B: cancel must reach a real Codex process tree."""

    def test_cancel_kills_the_process_tree_and_reports_cancelled(self):
        from client_integration import bootstrap  # noqa: F401
        from client_integration.broker_bridge import (LAUNCH_REQUEST_SCHEMA,
                                                      Task27HostBrokerBridge)
        from agenthub_workers.broker_port import build_launch_request

        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-b-") as tmp:
            base = Path(tmp)
            work = base / "work"
            work.mkdir()
            os.environ["AGENTHUB_PERSONAL_WORKERS_STATE"] = str(base / "state")
            try:
                broker = Task27HostBrokerBridge(
                    root=base / "broker", state_root=base / "bstate",
                    host_instance_id="AH-TEST-CANCEL-001",
                    consumer_id="AH-TEST")
                request = build_launch_request(
                    {"task_id": "T-CANCEL-1", "leader_task_id": "T-CANCEL-1",
                     "plan_id": "P-CANCEL", "step_id": "S-CANCEL",
                     "run_id": "R-CANCEL-1", "attempt_id": "A-CANCEL-1",
                     "client_id": "codex"},
                    adapter_id="test-adapter",
                    argv=[sys.executable, "-c", "import time; time.sleep(60)"],
                    cwd=str(work), env={}, timeout_seconds=5,
                    prompt_sha256="0" * 64,
                    input_manifest_sha256="1" * 64,
                    budget={"unit": "launches", "max_launches": 1},
                    execution_tier="TEST_ONLY")
                prepared = broker.prepare(request)
                self.assertEqual(prepared.get("state"), "PREPARED", prepared)
                started = broker.start(prepared)
                self.assertTrue(started.get("started"), started)
                pid = int(started["pid"])
                launch_id = started["launch_id"]
                run_root = base / "run"
                run_root.mkdir()
                codex_bridge._register_active(
                    run_id="R-CANCEL-1", project=base, run_root=run_root,
                    launch_id=launch_id, host_instance_id="AH-TEST-CANCEL-001",
                    broker_root=base / "broker", broker_state=base / "bstate",
                    step_id="S-CANCEL", attempt=1, pid=pid)
                with codex_bridge._ACTIVE_LOCK:
                    codex_bridge._ACTIVE_BRIDGES["R-CANCEL-1"] = broker
                result = codex_bridge.cancel("R-CANCEL-1")
                self.assertEqual(result["status"], "CANCELLED", result)
                self.assertTrue(result["tree_empty"], result)
                self.assertFalse(codex_bridge._pid_alive(pid))
            finally:
                os.environ.pop("AGENTHUB_PERSONAL_WORKERS_STATE", None)

    def test_cancel_drains_capture_before_returning(self):
        from client_integration.broker_bridge import CancellableHostBroker
        from types import SimpleNamespace

        # A process can be gone while its pipe readers still own the log files.
        readers = [mock.Mock(), mock.Mock()]
        for reader in readers:
            reader.is_alive.return_value = True
            reader.join.side_effect = lambda timeout, r=reader: setattr(r.is_alive, "return_value", False)
        control = SimpleNamespace(terminate_tree=mock.Mock(), tree_state=lambda: (0, True, "test"),
                                  _stdout_reader=readers[0], _stderr_reader=readers[1])
        host = SimpleNamespace(_controls={"run": control}, store=mock.Mock())
        host.store.get_launch.return_value = {"started": True}
        result = CancellableHostBroker.cancel(host, "run")
        self.assertEqual(result["state"], "CANCELLED")
        self.assertFalse(any(r.is_alive() for r in readers))

    @unittest.skipUnless(os.name == "nt", "Windows inherited output files")
    def test_cancel_waits_for_process_without_pipe_readers(self):
        from client_integration.broker_bridge import CancellableHostBroker
        from types import SimpleNamespace

        control = SimpleNamespace(terminate_tree=mock.Mock(), tree_state=lambda: (0, True, "job"),
                                  spawn=SimpleNamespace(process=123))
        host = SimpleNamespace(_controls={"run": control}, store=mock.Mock())
        host.store.get_launch.return_value = {"started": True}
        with mock.patch("launch_broker.backends.winapi.wait_process", side_effect=[False, True]) as wait:
            result = CancellableHostBroker.cancel(host, "run")
            self.assertEqual(result["state"], "UNKNOWN")
            self.assertIn("run", host._controls)
            self.assertEqual(CancellableHostBroker.cancel(host, "run")["state"], "CANCELLED")
            self.assertEqual(wait.call_args_list, [mock.call(123, 5000)] * 2)

    def test_cancel_does_not_downgrade_unconfirmed_exit_to_a_pid_check(self):
        broker = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                codex_bridge, "_active_root", return_value=Path(tmp)), mock.patch.dict(
                codex_bridge._ACTIVE_BRIDGES, {"run": broker}), mock.patch.object(
                codex_bridge, "_pid_alive", return_value=False) as alive:
            (Path(tmp) / "run.json").write_text(json.dumps(
                dict(status="RUNNING", launch_id="launch", pid=123, run_root=tmp)))
            for reason in ("PROCESS_EXIT_UNCONFIRMED", "OUTPUT_DRAIN_TIMEOUT"):
                broker.cancel.return_value = dict(state="UNKNOWN", status="UNKNOWN", reason_code=reason)
                self.assertEqual(codex_bridge._cancel_codex("run")["reason_code"], reason)
            alive.assert_not_called()

    def test_cancel_unknown_run_is_not_found(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-b2-") as tmp:
            os.environ["AGENTHUB_PERSONAL_WORKERS_STATE"] = tmp
            try:
                self.assertIsNone(codex_bridge.cancel("R-DOES-NOT-EXIST"))
            finally:
                os.environ.pop("AGENTHUB_PERSONAL_WORKERS_STATE", None)


class SinglePackageTests(unittest.TestCase):
    """Review C: exactly one agenthub_workers package, no sys.modules swaps."""

    def test_only_the_distribution_worker_package_is_imported(self):
        import agenthub_workers
        module_path = Path(agenthub_workers.__file__).resolve()
        self.assertTrue(module_path.is_relative_to(ROOT), module_path)
        self.assertNotIn("_legacy", str(module_path))
        copies = [name for name, module in sys.modules.items()
                  if name == "agenthub_workers"
                  or name.startswith("agenthub_workers.")]
        self.assertTrue(copies)
        self.assertEqual(len({id(sys.modules[name]) for name in copies}),
                         len(copies))

    def test_bridge_has_no_adapter_scope_switch(self):
        source = (ROOT / "src" / "personal" / "workers" / "bridge.py").read_text(
            encoding="utf-8")
        self.assertNotIn("_task46_adapter_scope", source)


class BoundedCacheTests(unittest.TestCase):
    """Review D: login/capability/subscription refresh is bounded."""

    def test_policy_change_is_visible_without_a_forced_refresh(self):
        agenthub_data_root.reset_entries()
        with tempfile.TemporaryDirectory(prefix="ah-d-") as tmp:
            project = Path(tmp)
            state_dir = project / ".agenthub_personal"
            state_dir.mkdir()
            policy = {
                "schema": "agenthub.external-workers.config/1",
                "default_project": "agenthub",
                "defaults": {"codex": {"enabled": False,
                                       "subscription_status": "unknown"}},
                "projects": {"agenthub": {
                    "project_id": "p", "preferred_clients": ["codex", "local"],
                    "codex": {"enabled": False,
                              "subscription_status": "unknown"}}},
            }
            path = state_dir / "worker_policy.json"
            path.write_text(json.dumps(policy), encoding="utf-8")
            first = codex_bridge.state(project, refresh=True)
            self.assertFalse(first["gate"]["enabled"])
            policy["projects"]["agenthub"]["codex"].update(
                {"enabled": True, "subscription_status": "available"})
            path.write_text(json.dumps(policy), encoding="utf-8")
            os.utime(path, (time.time() + 5, time.time() + 5))
            second = codex_bridge.state(project)
            self.assertTrue(second["gate"]["enabled"], second["gate"])
            self.assertLessEqual(second["ttl_seconds"], 1800)


class NoLabDependencyTests(unittest.TestCase):
    """Review E: the runtime must not point at lab or a developer absolute path."""

    FORBIDDEN = (r"D:\AgentHub\lab", r"D:\AgentHub\release",  # portability:ignore: the forbidden-marker list itself
                 "task45_external_control_plane",
                 "agenthub_v14_parallel")  # portability:ignore: forbidden-marker list itself

    def test_runtime_sources_are_portable(self):
        offenders = []
        for base in ("src/personal", "tools", "src/agenthub_ext", "src/agenthub_workers",
                     "client_integration/src"):
            for path in (ROOT / base).rglob("*.py"):
                if "__pycache__" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                for marker in self.FORBIDDEN:
                    if marker in text:
                        offenders.append((str(path), marker))
        self.assertEqual(offenders, [], offenders[:10])


class TestRoutingTests(unittest.TestCase):
    """Review G: run-existing vs author-new tests are different routes."""

    def test_fastpath_run_only_is_local_and_authoring_is_model(self):
        from tools.engineering_ops import fastpath

        run_only = fastpath.decide(
            fastpath.Task(task_id="T-RUN", kind="test", run_only=True)).as_dict()
        self.assertEqual(run_only.get("route"), "local", run_only)
        authoring = fastpath.decide(
            fastpath.Task(task_id="T-AUTHOR", kind="test")).as_dict()
        self.assertNotEqual(authoring.get("route"), "local", authoring)

    def test_select_worker_does_not_treat_test_role_as_deterministic(self):
        from personal.controller.execution import select_worker

        caps = {"codex": {"available": True, "verified": True},
                "local": {"available": True, "verified": True}}
        authoring = select_worker("test", allowed={"codex", "local"},
                                  capabilities=caps, evidence={})
        self.assertEqual(authoring["agent"], "codex", authoring)
        running = select_worker("test", allowed={"codex", "local"},
                                capabilities=caps,
                                evidence={"test_mode": "run"})
        self.assertEqual(running["agent"], "local", running)


if __name__ == "__main__":
    unittest.main(verbosity=2)

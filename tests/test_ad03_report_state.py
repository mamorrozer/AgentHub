# -*- coding: utf-8 -*-
"""AD03: report truth and disabled-capability state.

Covers each defect with a forward case, a reverse case and a regression guard:

* BUG-AA02-04 — an online step without execution eligibility is BLOCKED before
  any CLI launch; local steps are untouched; the bridge guard still blocks.
* BUG-AA02-05 — registered / present / verified are three different numbers;
  a missing or tampered file is never counted as trusted.
* BUG-AA02-06 — the product version comes from VERSION.json (never hard-coded)
  and a historical task keeps "not recorded" instead of the current version.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_task_center import artifact_state, model, panel, reports  # noqa: E402

# The personal package resolves one data root per process; tests must not
# switch it mid-run or the fail-closed authorization guard reports a conflict.
os.environ.setdefault("AGENTHUB_DATA_DIR",
                      tempfile.mkdtemp(prefix="ad03-data-"))


def _source(base: Path, task_id: str = "N02-T1") -> SimpleNamespace:
    return SimpleNamespace(
        id="local-n02", label="local", workspace=base, outbox=base / "outbox",
        engineering_root=base / "engineering", inbox=base / "inbox" / "drafts",
        projects={"proj": base / "projects"}, controller_tree=str(ROOT),
        approval_entry="agenthub-admin.cmd", approval_config_arg="",
    )


def _write(path: Path, text: str) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    import hashlib
    return {"name": path.name, "step_id": path.parent.name,
            "rel_path": "artifacts/%s/%s" % (path.parent.name, path.name),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size}


class ArtifactTruthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.task_id = "N02-T1"
        self.source = _source(self.base, self.task_id)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _records(self) -> list:
        out = self.base / "outbox" / self.task_id
        return [_write(out / "artifacts" / "STEP-01" / "a.json", '{"a": 1}'),
                _write(out / "artifacts" / "STEP-02" / "b.json", '{"b": 2}')]

    def test_registered_present_verified_are_distinct(self) -> None:
        records = self._records()
        report = artifact_state.inspect(self.source, self.task_id, records, project_id="proj")
        self.assertEqual(report["registered"], 2)
        self.assertEqual(report["present"], 2)
        self.assertEqual(report["verified"], 2)
        self.assertEqual([i["status"] for i in report["items"]], ["verified", "verified"])

    def test_missing_and_tampered_are_never_trusted(self) -> None:
        records = self._records()
        (self.base / "outbox" / self.task_id / "artifacts" / "STEP-01" / "a.json").unlink()
        (self.base / "outbox" / self.task_id / "artifacts" / "STEP-02" / "b.json"
         ).write_text('{"b": 999}', encoding="utf-8")
        report = artifact_state.inspect(self.source, self.task_id, records, project_id="proj")
        self.assertEqual(report["registered"], 2)
        self.assertEqual(report["present"], 1)
        self.assertEqual(report["verified"], 0)
        self.assertEqual(report["missing"], 1)
        self.assertEqual(report["mismatch"], 1)
        self.assertEqual({i["status"] for i in report["items"]}, {"missing", "mismatch"})

    def test_same_record_from_ledger_and_result_is_counted_once(self) -> None:
        records = self._records()
        duplicated = records + [dict(item) for item in records]
        report = artifact_state.inspect(self.source, self.task_id, duplicated, project_id="proj")
        self.assertEqual(report["registered"], 2)
        self.assertEqual(report["verified"], 2)

    def test_report_line_separates_the_three_numbers(self) -> None:
        task = {"artifact_count": 2, "artifact_present_count": 2,
                "artifact_verified_count": 2, "artifact_missing_count": 0,
                "artifact_mismatch_count": 0}
        line = reports.artifact_line(task)
        self.assertIn("登记 2", line)
        self.assertIn("存在 2", line)
        self.assertIn("校验通过 2", line)
        task.update(artifact_present_count=1, artifact_verified_count=1,
                    artifact_missing_count=1)
        self.assertIn("缺失 1", reports.artifact_line(task))


class ProductVersionTests(unittest.TestCase):
    def test_runtime_version_reads_the_manifest_instead_of_a_constant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            version = "9.9.9-ad03"
            (Path(tmp) / "VERSION.json").write_text(json.dumps({
                "schema": "agenthub.release/1", "product": "AgentHub",
                "version": version, "build_id": "b-ad03", "channel": "test",
                "baseline_id": "v-old"}), encoding="utf-8")
            saved = os.environ.pop("AGENTHUB_ROOT", None)
            try:
                got = panel.runtime_version(tmp)
            finally:
                if saved is not None:
                    os.environ["AGENTHUB_ROOT"] = saved
        self.assertEqual(got["state"], "ok")
        self.assertEqual(got["version"], version)
        self.assertEqual(got["baseline_id"], "v-old")
        self.assertNotEqual(got["version"], "0.4.1")

    def test_missing_manifest_is_unavailable_and_invents_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            saved = os.environ.pop("AGENTHUB_ROOT", None)
            try:
                got = panel.runtime_version(tmp)
            finally:
                if saved is not None:
                    os.environ["AGENTHUB_ROOT"] = saved
        self.assertEqual(got["state"], "unavailable")
        self.assertNotIn("version", got)

    def test_historical_task_without_a_recorded_version_is_not_backfilled(self) -> None:
        block = model._task_version_block({"task_id": "N02-T1"}, None, None)
        self.assertEqual(block["state"], "not_recorded")
        self.assertIsNone(block["version"])
        self.assertIn("不按当前安装版本回填", block["note"])
        recorded = model._task_version_block(
            {"runtime_version": {"version": "0.3.0-dev", "build_id": "b-old",
                                 "channel": "dev"}}, None, None)
        self.assertEqual(recorded["state"], "recorded")
        self.assertEqual(recorded["version"], "0.3.0-dev")

    def test_report_header_shows_product_version_not_baseline(self) -> None:
        collection = {
            "generated_at": "2026-12-04T00:00:00Z",
            "runtime": {"version": "0.4.0-preview", "build_id": "b1",
                        "channel": "dev", "baseline_id": "v0.3.0-dev"},
            "counts": {}, "group_labels": {}, "tasks": [], "total": 0,
            "artifact_summary": {}, "sources": [], "panel": {},
        }
        text = reports.concise(None, collection)
        first = [line for line in text.splitlines() if line.startswith("运行版本")][0]
        self.assertIn("0.4.0-preview", first)
        self.assertNotIn("v0.3.0-dev /", first)
        self.assertIn("基线标识：v0.3.0-dev", text)


def _project(tmp: Path, *, enabled: bool, verified: bool) -> Path:
    project = tmp / "project"
    project.mkdir(parents=True)
    policy_dir = project / ".agenthub_personal"
    policy_dir.mkdir(parents=True)
    key = "guard-project"
    document = {
        "schema": "agenthub.external-workers.config/1",
        "default_project": key,
        "projects": {key: {
            "project_id": str(project),
            "preferred_clients": ["codex", "local"],
            "codex": {"enabled": enabled, "installed": True,
                      "executable": sys.executable, "auth_status": "ready",
                      "subscription_status": "available",
                      "billing_source": "test-fixture", "verified": verified,
                      "default_model": "codex-local", "models": ["codex-local"]},
            "local": {"enabled": True},
        }},
    }
    (policy_dir / "worker_policy.json").write_text(
        json.dumps(document, ensure_ascii=False), encoding="utf-8")
    return project


class OnlinePreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        from personal import core
        self.core = core
        from personal.controller import controller
        self.controller = controller

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _state(self, agent: str) -> dict:
        return {"steps": [{"step_id": "STEP-01", "status": "PENDING", "agent": agent,
                           "role": "implement", "depends_on": [], "attempt": 0}]}

    def test_unverified_online_step_is_blocked_before_launch(self) -> None:
        project = _project(self.root, enabled=True, verified=False)
        state = self._state("codex")
        report = self.controller.preflight_online_steps(project, state)
        step = state["steps"][0]
        self.assertEqual(step["status"], "BLOCKED")
        self.assertIn(step["reason_code"], {"RUNTIME_UNVERIFIED", "RUNTIME_NOT_INSTALLED"})
        self.assertIn("未启动任何进程", step["reason_detail"])
        self.assertEqual(step["attempt"], 0)
        self.assertEqual(len(report["blocked"]), 1)

    def test_disabled_online_step_is_blocked_with_disabled_reason(self) -> None:
        project = _project(self.root, enabled=False, verified=False)
        state = self._state("codex")
        report = self.controller.preflight_online_steps(project, state)
        self.assertEqual(state["steps"][0]["status"], "BLOCKED")
        self.assertEqual(state["steps"][0]["reason_code"], "CLIENT_DISABLED")
        self.assertEqual(report["blocked"][0]["agent"], "codex")

    def test_local_step_is_never_gated_by_the_online_preflight(self) -> None:
        project = _project(self.root, enabled=False, verified=False)
        state = self._state("local")
        report = self.controller.preflight_online_steps(project, state)
        self.assertEqual(state["steps"][0]["status"], "PENDING")
        self.assertEqual(report["blocked"], [])

    def test_bridge_guard_still_blocks_unverified_codex(self) -> None:
        from personal.workers import bridge
        project = _project(self.root, enabled=True, verified=False)
        guard = bridge._begin_external_guard({
            "agent": "codex", "project": str(project), "model": "codex-local",
            "role": "implement", "entrypoint": "controller"})
        self.assertIsNotNone(guard)
        self.assertEqual(guard["blocked"]["status"], "BLOCKED")
        self.assertIn(guard["blocked"]["reason_code"],
                      {"RUNTIME_UNVERIFIED", "RUNTIME_NOT_INSTALLED"})


class DispatchPreflightTests(unittest.TestCase):
    """End-to-end: dispatch_batch must not spawn a runner for a blocked step."""

    def test_blocked_dag_returns_finished_without_a_runner_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            from personal import core
            from personal.controller import controller
            project = _project(root, enabled=True, verified=False)
            core.project_init(project, "AD03 preflight")
            created = controller.task_create(project, [{
                "step_id": "STEP-01", "title": "Implement parser",
                "role": "implement", "agent": "codex",
                "expected_artifacts": ["src/parser.py"], "depends_on": [],
            }], replace=True)
            self.assertTrue(created["ok"], created)
            dispatched = controller.dispatch_batch(project, wait=True, timeout=5)
            state = core.load_state(project)
            logs = list((project / ".agenthub_personal" / "controller").glob("*.log"))
        self.assertTrue(dispatched["ok"], dispatched)
        self.assertTrue(dispatched["wait"]["finished"])
        self.assertEqual(state["steps"][0]["status"], "BLOCKED")
        self.assertEqual(state["steps"][0]["attempt"], 0)
        self.assertEqual(logs, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

# -*- coding: utf-8 -*-
"""Shared harness for R17-E05 real-process async tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable


def migrate_root(root: Path) -> None:
    (root / "data_root.meta.json").write_text(json.dumps({
        "schema": "agenthub.data-root/1", "product": "AgentHub",
        "data_root_id": "e05-synthetic", "version": "0.4.1-preview",
        "build_id": "v041-e05-unit"}))
    with patch.object(sys, "path", [str(ROOT / "tools" / "af05_migration"), *sys.path]):
        from ahmig import upgrade
        result = upgrade({"mode": "apply", "data_root": str(root),
                          "app_root": str(ROOT)})
    assert result["ok"], result


class E05Case:
    project_id = "e05"

    def setup(self):
        from n02 import config, store

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("AGENTHUB_DATA_DIR", None)
        migrate_root(self.root)
        self.project = self.root / "project"
        (self.project / "files").mkdir(parents=True)
        (self.project / "project.json").write_text(json.dumps({
            "schema": "agenthub.n02.project/1", "project_id": self.project_id}))
        (self.project / "files/input.txt").write_text("hello async\n")
        (self.project / "files/second.txt").write_text("second input\n")
        os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
        os.environ["AGENTHUB_ASYNC_EXECUTION"] = "synthetic"
        os.environ["AGENTHUB_JOB_MODE"] = "queued"
        os.environ["AGENTHUB_JOB_CALLER"] = "leader-session-1"
        os.environ["AGENTHUB_JOB_ROLE"] = "LEADER"
        os.environ["AGENTHUB_JOB_SESSION"] = "session-1"
        with patch.object(config, "data_root", return_value=self.root):
            self.config = config.Config({
                "schema": config.SCHEMA, "python": PYTHON,
                "projects": {self.project_id: {"root": str(self.project)}}})
        self.store = store.open_store(self.config.ledger)
        self.addCleanup(self.store.close)
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps({
            "schema": config.SCHEMA, "python": PYTHON,
            "projects": {self.project_id: {"root": str(self.project)}}}))
        os.environ["AGENTHUB_N02_CONFIG"] = str(self.config_path)
        os.environ["AGENTHUB_JOB_DATA_ROOT"] = str(self.root)
        self.plans = self.root / "var/async_jobs/plans.sqlite3"

    def service(self, *, role="LEADER", session="session-1", caller=None,
                parent=None):
        from agenthub_orchestration.async_jobs import AsyncJobService
        return AsyncJobService(
            self.config, self.store, caller or ("leader-" + session),
            role=role, session_id=session, parent_job_id=parent)

    def job(self, units, key, **overrides):
        key = str(key)
        if len(key) < 8:
            key = key + "-e05"
        value = {"project_id": self.project_id, "goal": "async test",
                 "execution_tier": "SYNTHETIC", "deadline_seconds": 120,
                 "idempotency_key": key, "units": units}
        value.update(overrides)
        return value

    def unit(self, unit_id="u1", *, artifacts=("out.txt",), inputs=("input.txt",),
             mode="ok", timeout=20, depends_on=None, worker="synthetic",
             prompt=None, model=None):
        value = {"unit_id": unit_id, "worker": worker,
                 "prompt": prompt or ("prompt " + unit_id),
                 "inputs": list(inputs), "expected_artifacts": list(artifacts),
                 "timeout_seconds": timeout, "runner_mode": mode,
                 "depends_on": list(depends_on or [])}
        if model is not None:
            value["model"] = model
        return value

    def env(self, **extra):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + str(ROOT)
        env["AGENTHUB_DATA_ROOT_MODE"] = "test"
        env.pop("AGENTHUB_DATA_DIR", None)
        env["AGENTHUB_N02_CONFIG"] = str(self.config_path)
        env["AGENTHUB_JOB_DATA_ROOT"] = str(self.root)
        env["AGENTHUB_TEST_DATA_ROOT"] = str(self.root / "test-runtime")
        env["AGENTHUB_JOB_MODE"] = "queued"
        env["AGENTHUB_ASYNC_EXECUTION"] = "synthetic"
        env.update({key: str(value) for key, value in extra.items()})
        return env

    def supervisor(self, *, serve=False, lease=2, timeout=120):
        action = "async-serve" if serve else "async-once"
        argv = self.supervisor_argv(action, lease)
        if serve:
            return subprocess.Popen(argv, cwd=str(ROOT), env=self.env(),
                                    stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
        return subprocess.run(argv, cwd=str(ROOT), env=self.env(),
                              capture_output=True, text=True, timeout=timeout)

    def supervisor_argv(self, action="async-once", lease=2):
        return [PYTHON, "-m", "engine.execution_supervisor", action,
                "--root", str(self.root), "--plans", str(self.plans),
                "--n02-config", str(self.config_path), "--lease", str(lease)]

    def wait(self, task_id, states, seconds=45):
        deadline = time.time() + seconds
        last = None
        while time.time() < deadline:
            last = self.service().status(task_id)
            if last["state"] in states:
                return last
            time.sleep(.15)
        raise AssertionError("job %s stayed %s, wanted %s: %s"
                             % (task_id, (last or {}).get("state"), states, last))

    def mcp_process(self, module, env=None):
        return subprocess.Popen([PYTHON, "-m", module], cwd=str(ROOT),
                                env=dict(env or self.env(), PYTHONIOENCODING="utf-8"), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", bufsize=1)

    def rpc(self, proc, method, params=None, req_id=1):
        message = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            message["params"] = params
        proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        assert line, "MCP process closed: %s" % proc.stderr.read()
        response = json.loads(line)
        assert response.get("id") == req_id, response
        return response

    def stop(self, proc):
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def task_rows(root: Path):
    from n02 import store
    with closing(store.TaskStore(root / "var/n02.db", read_only=True)) as db:
        return db.list_tasks(limit=200)["tasks"]
"""K03 transport adapters under the same Worker lifecycle as K01/K02.

K03 supplies argv planning and stdout classification, not a spawn.  This
adapter is deliberately thin: it maps K03's plan/parse into the production
base contract, copies adapter-declared files into `outputs/`, and leaves
authorization/quota/broker to the L01 bridge.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from agenthub_workers.base import CliWorkerAdapter
from agenthub_workers.manifest import normalize_expected_artifacts


class K03Blocked(ValueError):
    def __init__(self, code, detail):
        super().__init__("%s: %s" % (code, detail))
        self.code = code
        self.detail = detail

MODULES = {
    "doubao": ("k03a_doubao.adapter", "CLI_PRINT_JSON", "json"),
    "workbuddy": ("k03b_workbuddy.adapter", "CLI_STREAM_JSON", "stream-json"),
    "opencode": ("k03c_opencode.adapter", "CLI_JSON_EVENTS", "stream-json"),
}


class K03WorkerAdapter(CliWorkerAdapter):
    adapter_id = "k03-worker-adapter"

    def __init__(self, config, broker, state_root, client_id=None):
        self.client_id = client_id or config.get("client_id") or "doubao"
        self._plan = None
        super().__init__(config, broker, state_root)
        self.supported = True

    def _module(self):
        name = MODULES[self.client_id][0]
        return __import__(name, fromlist=["adapter"])

    def build_argv(self, task, work_dir, session_id=None):
        module = self._module()
        task = dict(task)
        for name in ("permission_mode", "output_format", "model", "effort"):
            if task.get(name) is None and self.config.get(name) is not None:
                task[name] = self.config[name]
        job = dict(self.config.get("k03_job") or {})
        job.setdefault("requires", ("cli", "structured_events"))
        job.setdefault("writes_files", bool(task.get("expected_artifacts")))
        plan = module.plan(
            task, cwd=str(work_dir), executable=self.config["executable"],
            job=job, state_root=self.state_root,
        )
        self._plan = plan
        if plan.get("blocked"):
            raise K03Blocked(plan.get("reason_code") or "K03_BLOCKED",
                             plan.get("reason_detail") or "K03 transport blocked")
        argv = list((plan.get("request") or {}).get("argv") or [])
        if not argv:
            raise K03Blocked("K03_EMPTY_ARGV", "K03 plan returned no argv")
        prefix = [str(item) for item in (self.config.get("argv_prefix") or [])]
        if prefix:
            argv = [argv[0]] + prefix + argv[1:]
        return argv

    def build_command(self, task, work_dir, session_id=None):
        return self.build_argv(task, work_dir, session_id)

    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        if exit_code not in (None, 0):
            return {"ok": False, "reason_code": "PROCESS_EXITED_NONZERO",
                    "detail": "exit code %s" % exit_code, "session_id": None,
                    "usage": None, "text": None}
        module = self._module()
        fmt = MODULES[self.client_id][2]
        parsed = module.parse_stdout(
            stdout_text or "", output_format=fmt,
            expected_session=task.get("session_id"),
            expected_model=task.get("model") or self.config.get("model"),
        )
        parsed.setdefault("ok", False)
        if parsed.get("ok"):
            body = parsed.get("text") or ""
            (self._run_root(task) / "client_message.txt").write_text(
                body, encoding="utf-8")
        return parsed

    def _ingest_terminal(self, state, response):
        """K03 writes into `work/`; publish the declared files to `outputs/` first."""
        document = state.get()
        task = self._task_from_state(document)
        expected = normalize_expected_artifacts(document["request"]["expected_artifacts"])
        work = self._run_root(task) / "work"
        outputs = self._run_root(task) / "outputs"
        outputs.mkdir(parents=True, exist_ok=True)
        for entry in expected:
            relative = entry["path"]
            source = (work / relative).resolve()
            if not source.is_relative_to(work.resolve()) or not source.is_file():
                continue
            target = (outputs / relative).resolve()
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        return super()._ingest_terminal(state, response)

    def capabilities(self):
        return {
            "cli": "ADVERTISED", "structured_events": "ADVERTISED",
            "session_resume": "ADVERTISED", "file_write": "ADVERTISED",
            "cancel": "ADVERTISED",
            "execution_verified": False,
        }


__all__ = ["K03WorkerAdapter", "MODULES"]


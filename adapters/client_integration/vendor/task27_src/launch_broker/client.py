"""Client helpers for the Host Broker (in-process and JSON-line subprocess)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


class LocalHostClient:
    """In-process adapter; used by the offline test suite."""

    def __init__(self, host):
        self.host = host

    def verify(self, grant_signed, request):
        return self.host.verify(grant_signed, request)

    def authorize(self, grant_signed, request):
        return self.host.authorize(grant_signed, request)

    def launch(self, grant_signed, request):
        return self.host.launch(grant_signed, request)

    def monitor(self, launch_id):
        return self.host.monitor(launch_id)

    def reattach(self, launch_id):
        return self.host.reattach(launch_id)

    def recover(self):
        return self.host.recover()

    def status(self, launch_id):
        return self.host.status(launch_id)


class HostServiceProcess:
    """Starts ``python -m launch_broker.host_service`` and talks JSON lines."""

    def __init__(self, *, db: str, host_key_file: str, authority_key_file: str,
                 host_instance_id: str, consumer_id: str, backend: str,
                 work_root: str, journal_path: str | None = None,
                 account: str | None = None, uid: int | None = None,
                 gid: int | None = None, job_kill_on_close: bool = True,
                 extra_args: list[str] | None = None,
                 src_root: str | None = None):
        self.src_root = src_root or str(Path(__file__).resolve().parents[1])
        args = [sys.executable, "-B", "-m", "launch_broker.host_service",
                "--db", db, "--host-key", host_key_file,
                "--authority-key", authority_key_file,
                "--host-instance", host_instance_id, "--consumer", consumer_id,
                "--backend", backend, "--work-root", work_root]
        if journal_path:
            args += ["--journal", journal_path]
        if account:
            args += ["--account", account]
        if uid is not None:
            args += ["--uid", str(uid)]
        if gid is not None:
            args += ["--gid", str(gid)]
        if not job_kill_on_close:
            args += ["--no-job-kill-on-close"]
        if extra_args:
            args += list(extra_args)
        env = dict(os.environ)
        env["PYTHONPATH"] = self.src_root
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8",
            cwd=self.src_root, env=env)
        self._next = 0

    def call(self, op: str, **params) -> dict:
        self._next += 1
        request = {"v": 1, "op": op, "id": self._next, "params": params}
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(request, sort_keys=True) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError(f"host service exited: {self.proc.stderr.read()}")
        return json.loads(line)

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

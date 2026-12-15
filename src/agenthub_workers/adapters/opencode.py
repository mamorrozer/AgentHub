"""OpenCode CLI adapter.

Transport: official non-interactive ``opencode run --format json`` JSONL.
The client is a real approved CLI, but TASK 28 does not run it.  The synthetic
fixture below uses the exact same argv shape and only substitutes the
executable prefix.
"""

from __future__ import annotations

from ..base import CliWorkerAdapter
from ..commands import build_opencode_argv
from ..parsers import parse_opencode_stream


class OpenCodeWorkerAdapter(CliWorkerAdapter):
    adapter_id = "opencode-cli-adapter"
    client_id = "opencode-cli"
    client_kind = "stdio-jsonl"
    auto_dispatch_candidate = True
    supported = True

    def build_argv(self, task, work_dir, session_id):
        return build_opencode_argv(
            self.config, cwd=work_dir, prompt=task["prompt"],
            session_id=session_id, task_id=task["task_id"],
        )

    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        return parse_opencode_stream(
            stdout_text,
            expected_session=task.get("session_id"),
            expected_model=self.config.get("model"),
        )

    def capabilities(self):
        result = super().capabilities()
        result.update({
            "client_family": "OpenCode",
            "command_family": "opencode run --format json",
            "real_preconditions": [
                "absolute opencode executable with SHA-256 pin",
                "approved model and quota",
                "read/write scope limited to the run work and outputs directories",
            ],
            "real_client_status": "NOT_VERIFIED",
        })
        return result

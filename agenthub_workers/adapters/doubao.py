"""Doubao CLI adapter (TASK46: text-only runs verify structured output).

Transport: the official non-interactive CLI JSON result object used by the
existing RC1 integration.  The adapter does not read CLI config, tokens,
cookies or account files; the Host broker launches under the existing user
identity only after an approved launch grant.
"""

from __future__ import annotations

import json

from ..base import CliWorkerAdapter
from ..commands import build_doubao_argv
from ..parsers import parse_doubao_stdout
from ._artifact_sync import ArtifactSyncMixin
from .codex import validate_schema


class DoubaoWorkerAdapter(ArtifactSyncMixin, CliWorkerAdapter):
    adapter_id = "doubao-cli-adapter"
    client_id = "doubao-cli"
    client_kind = "stdio-json"
    auto_dispatch_candidate = True
    supported = True

    def build_argv(self, task, work_dir, session_id):
        return build_doubao_argv(
            self.config, cwd=work_dir, prompt=task["prompt"],
            session_id=session_id,
        )

    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        result = parse_doubao_stdout(
            stdout_text,
            expected_session=task.get("session_id"),
            expected_model=self.config.get("model"),
            expected_task_id=task["task_id"],
        )
        schema = self.config.get("output_schema")
        if result.get("ok") and isinstance(schema, dict):
            try:
                document = json.loads(result["text"])
            except ValueError:
                document = None
            if document is None:
                result.update({"ok": False, "reason_code": "OUTPUT_SCHEMA_INVALID",
                               "detail": "result text is not JSON"})
            else:
                valid, detail = validate_schema(document, schema)
                if not valid:
                    result.update({"ok": False, "reason_code": "OUTPUT_SCHEMA_INVALID",
                                   "detail": detail})
                else:
                    result["client_report"]["structured_output"] = document
        self._write_client_report(task, result)
        return result

    def capabilities(self):
        result = super().capabilities()
        result.update({
            "client_family": "Doubao CLI",
            "command_family": "doubao -p ... --output-format json",
            "real_preconditions": [
                "absolute doubao executable with SHA-256 pin",
                "approved model/effort and account quota",
                "one launch per attempt; 75 second timeout",
            ],
            "real_client_status": "NOT_VERIFIED",
        })
        return result

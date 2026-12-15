"""Copy client-produced files from the work directory into outputs/.

The baseline verifies artifacts only under ``<run>/outputs`` while the client's
working directory is ``<run>/work``.  This mixin bridges the two without
weakening verification: it only copies paths that were *declared* as expected
artifacts, refuses links and escaping paths, and never invents content.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil

_SENSITIVE = ("auth", "credential", "token", "cookie", "secret", "password",
              ".env", "id_rsa")


def _safe_relative(relative):
    path = Path(relative.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts:
        return None
    lowered = relative.lower().replace("\\", "/")
    if any(marker in lowered for marker in _SENSITIVE):
        return None
    return path


def sync_declared_outputs(run_root, expected):
    run_root = Path(run_root)
    work = run_root / "work"
    outputs = run_root / "outputs"
    outputs.mkdir(parents=True, exist_ok=True)
    copied = []
    for entry in expected or []:
        relative = entry.get("path") if isinstance(entry, dict) else entry
        if not isinstance(relative, str):
            continue
        rel = _safe_relative(relative)
        if rel is None:
            continue
        source = work / rel
        target = outputs / rel
        if target.exists() or not source.is_file() or source.is_symlink():
            continue
        try:
            resolved = source.resolve()
            if not resolved.is_relative_to(work.resolve()):
                continue
        except OSError:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        copied.append(relative)
    return copied


class ArtifactSyncMixin:
    """Adapter mixin: sync declared artifacts before terminal verification."""

    def _sync_outputs_from_state(self, state):
        try:
            document = state.get()
            expected = (document.get("request") or {}).get("expected_artifacts") or []
            return sync_declared_outputs(self._run_root(self._task_from_state(document)), expected)
        except (AttributeError, OSError, ValueError):
            return []

    def _ingest_terminal(self, state, response):
        self._sync_outputs_from_state(state)
        return super()._ingest_terminal(state, response)

    def collect_artifacts(self, task):
        try:
            expected = [entry for entry in self._state_for(task).get()["request"]["expected_artifacts"]]
        except (KeyError, FileNotFoundError, OSError):
            expected = []
        sync_declared_outputs(self._run_root(task), expected)
        return super().collect_artifacts(task)

    def _write_client_report(self, task, parsed):
        """Record the client's structured answer as a verifiable artifact.

        This is the *worker's* report about what the client returned (session,
        model, usage, text).  It is not a substitute for a client artifact and
        only exists so text-only tasks still have something to verify.
        """
        if not isinstance(parsed, dict) or not parsed.get("ok"):
            return None
        run_root = self._run_root(task)
        path = run_root / "outputs" / "client_report.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "agenthub.client-report/1",
            "task_id": task["task_id"],
            "run_id": task["run_id"],
            "attempt_id": task["attempt_id"],
            "client_id": task["client_id"],
            "session_id": parsed.get("session_id"),
            "model_id": parsed.get("model_id"),
            "usage": parsed.get("usage"),
            "stop_reason": parsed.get("stop_reason"),
            "text": parsed.get("text"),
            "client_report": parsed.get("client_report"),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

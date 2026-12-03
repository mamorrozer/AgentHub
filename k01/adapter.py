"""DeepSeek Worker Adapter (Claude Code CLI transport; explicit vendor model)."""

from __future__ import annotations

import json
from pathlib import Path

from . import bootstrap

bootstrap.install()

from agenthub_workers.base import CliWorkerAdapter, OPERATIONS  # noqa: E402
from agenthub_workers.ids import IdentityError, attempt_key, validate_task  # noqa: E402
from agenthub_workers.manifest import (  # noqa: E402
    ManifestError, collect_artifacts, normalize_expected_artifacts,
    write_artifact_manifest,
)
from agenthub_workers.state import WorkerState  # noqa: E402
from agenthub_workers.storage import (  # noqa: E402
    atomic_write_json, path_lock, read_json, utc_now,
)
from agenthub_workers.stdio import read_text  # noqa: E402

from . import argv as argv_module  # noqa: E402
from . import config as config_module  # noqa: E402
from . import delivery, discovery, leaf_guard, stream  # noqa: E402
from .broker import host_passthrough_supported  # noqa: E402
from .policy import AuthorityBridge, save_decision  # noqa: E402


class DeepSeekWorkerAdapter(CliWorkerAdapter):
    adapter_id = "deepseek-worker-adapter"
    client_id = "deepseek"
    client_kind = "stdio-jsonl"
    auto_dispatch_candidate = True
    supported = True

    # ---------------------------------------------------------------- setup
    def __init__(self, config, broker, state_root, *, adapter_id=None, client_id=None):
        config = dict(config or {})
        if "real_mode" not in config:
            config["real_mode"] = config.get("test_only") is not True
        env_config = config.get("env") if isinstance(config.get("env"), dict) else {}
        if "env_extra" not in config and isinstance(env_config.get("extras"), dict):
            config["env_extra"] = env_config["extras"]
        if "env_allowlist" not in config and isinstance(env_config.get("allowlist"), list):
            config["env_allowlist"] = env_config["allowlist"]
        super().__init__(config, broker, state_root, adapter_id=adapter_id,
                         client_id=client_id)
        self.config["profile"] = self.config.get("profile") or "PERSONAL_LOCAL"
        self._leases = {}
        self._discovery_document = None
        self._authority = None
        self.project = Path(str(self.config.get("project") or "")).resolve() \
            if self.config.get("project") else None

    # ------------------------------------------------------------- helpers
    @property
    def mode(self):
        return "test" if self.test_only else "real"

    def _config_problems(self):
        problems = list(config_module.validate(self.config, mode=self.mode))
        project = self.config.get("project")
        if not isinstance(project, str) or not project:
            problems.append(("PROJECT_REQUIRED", "config.project must be an absolute directory"))
        else:
            path = Path(project)
            if not path.is_absolute():
                problems.append(("PROJECT_REQUIRED", "config.project must be absolute"))
            elif not path.is_dir():
                problems.append(("PROJECT_REQUIRED", "config.project does not exist"))
        if self.config.get("output_schema") is None and self.config.get(
                "require_structured_output") is True:
            problems.append(("CONFIG_INVALID", "require_structured_output needs output_schema"))
        if self.test_only is False and self.config.get("session", {}).get("persist") is False:
            problems.append(("CONFIG_INVALID", "real worker requires session persistence for resume"))
        return problems

    def _discover(self, *, force=False):
        if self._discovery_document is not None and not force:
            return self._discovery_document
        document = discovery.discover(self.config, state_root=self.state_root, force=force)
        self._discovery_document = document
        return document

    def _ensure_authority(self, discovery_document=None):
        if self._authority is None:
            self._authority = AuthorityBridge(
                self.config, project=self.project, state_root=self.state_root,
                core_root=bootstrap.installed_root(), discovery=discovery_document or {})
        return self._authority

    def _lease_for(self, task, document):
        key = attempt_key(task)
        lease = self._leases.get(key)
        if lease is None and self._authority is not None:
            lease = self._authority.reopen_lease(key)
            if lease is not None:
                self._leases[key] = lease
        return lease

    def _lease_evidence(self, task, **values):
        payload = {"attempt_key": attempt_key(task), "at": utc_now(),
                   "run_id": task["run_id"], "attempt_id": task["attempt_id"]}
        payload.update(values)
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)[:2000]

    # ---------------------------------------------------------------- gate
    def _preflight(self):
        problems = self._config_problems()
        if problems:
            return {"ok": False, "reason_code": problems[0][0], "detail": problems[0][1],
                    "problems": problems}
        document = self._discover()
        if not document.get("ok"):
            return {"ok": False, "reason_code": document.get("reason_code") or "CLI_CAPABILITY_MISMATCH",
                    "detail": document.get("detail")}
        names = (self.config.get("credential_env") or {}).get("names") or []
        if names and not host_passthrough_supported(self._broker):
            return {"ok": False, "reason_code": "CREDENTIAL_PASSTHROUGH_UNAVAILABLE",
                    "detail": "configured credentials need a Host broker with env passthrough"}
        return super()._preflight()

    def doctor(self):
        problems = self._config_problems()
        document = None
        try:
            document = self._discover(force=bool(self.config.get("discovery", {}).get("force")))
            if not document.get("ok"):
                problems.append((document.get("reason_code") or "CLI_CAPABILITY_MISMATCH",
                                 document.get("detail") or "capability discovery failed"))
        except Exception as exc:  # noqa: BLE001 - doctor must never crash
            problems.append(("CLI_DISCOVERY_FAILED", str(exc)))
        names = (self.config.get("credential_env") or {}).get("names") or []
        if names and not host_passthrough_supported(self._broker):
            problems.append(("CREDENTIAL_PASSTHROUGH_UNAVAILABLE",
                             "Host broker cannot materialize credentialed env names"))
        base = super().doctor()
        base["data"]["gates"] = {
            "billing": self.config.get("billing"),
            "authorization": {key: value for key, value in
                              (self.config.get("authorization") or {}).items()},
            "budget": self.config.get("budget"),
            "config_fingerprint": config_module.fingerprint(self.config),
            "problems": [{"code": code, "detail": detail} for code, detail in problems],
        }
        base["data"]["discovery"] = _discovery_public(document) if document else None
        base["data"]["model_request"] = "NONE"
        if problems:
            base["status"] = "BLOCKED"
            base["reason_code"] = problems[0][0]
            base["reason_detail"] = problems[0][1]
        elif base.get("status") in {"SUPPORTED", "SUPPORTED_TEST_ONLY"}:
            base["data"]["model_budget"] = self._ensure_authority(document).snapshot()
        return base

    def capabilities(self):
        caps = super().capabilities()
        document = self._discovery_document or {}
        caps.update({
            "client_family": "Claude Code CLI (stdio stream-json)",
            "model_provider": str((self.config.get("vendor") or {}).get("model_provider") or "UNKNOWN"),
            "vendor_profile": str((self.config.get("vendor") or {}).get("name") or "UNKNOWN"),
            "official_interfaces": [
                "claude -p --output-format stream-json --verbose",
                "claude --session-id / --resume",
                "claude --json-schema",
                "claude --permission-mode / --allowedTools / --tools",
                "claude --strict-mcp-config / --mcp-config",
                "claude --settings / --setting-sources",
            ],
            "cli_version": document.get("version") or "UNKNOWN",
            "flags_verified": sorted(name for name, value in (document.get("flags") or {}).items()
                                     if value),
            "unsupported_flags": sorted(name for name, value in (document.get("flags") or {}).items()
                                        if not value),
            "structured_output": True,
            "streaming": True,
            "session_resume": True,
            "token_usage": "result.usage + result.modelUsage",
            "cancel_semantics": "Host broker terminates the process tree",
            "artifact_delivery": "stage-verify-publish-reverify",
            "leaf_mode": bool(self.config.get("leaf_mode")),
            "authorization_engine": (self.config.get("authorization") or {}).get("mode", "bridge"),
            "budget_unit": "model_requests",
            "requires": [
                "explicit vendor model", "billing confirmed", "authorization verified",
                "project declared in worker policy", "positive model-request budget",
                "absolute executable with SHA-256 pin",
            ],
            "operations": {name: self.supported for name in OPERATIONS},
        })
        return caps

    # -------------------------------------------------------------- prepare
    def prepare(self, task):
        if not isinstance(task, dict):
            return super().prepare(task)
        try:
            validate_task(task)
            state = self._state_for(task)
        except (IdentityError, ValueError):
            return super().prepare(task)
        if state.path.is_file():
            return super().prepare(task)

        task = dict(task)
        original_session = task.get("session_id")
        if not original_session:
            task["session_id"] = argv_module.new_session_id()
        task["_k01_resume"] = bool(original_session)

        problems = self._config_problems()
        if problems:
            return self._blocked(task, problems[0][0], problems[0][1])
        document = self._discover()
        if not document.get("ok"):
            return self._blocked(task, document.get("reason_code") or "CLI_CAPABILITY_MISMATCH",
                                 document.get("detail"))
        names = (self.config.get("credential_env") or {}).get("names") or []
        if names and not host_passthrough_supported(self._broker):
            return self._blocked(task, "CREDENTIAL_PASSTHROUGH_UNAVAILABLE",
                                "Host broker cannot materialize credentialed env names")

        authority = self._ensure_authority(document)
        decision = authority.acquire(task, attempt_key=attempt_key(task))
        save_decision(self._run_root(task) / "authorization.json",
                      decision.get("policy") or decision)
        if not decision.get("allowed"):
            return self._blocked(task, str(decision.get("code") or "AUTHORIZATION_DENIED"),
                                 str(decision.get("reason") or "authorization denied"))
        key = attempt_key(task)
        self._leases[key] = decision.get("lease")
        result = super().prepare(task)
        if result.get("status") != "PREPARED":
            lease = self._leases.pop(key, None)
            if lease is not None:
                lease.release(reason="PREPARE_FAILED",
                              evidence=self._lease_evidence(task, stage="prepare"))
        return result

    def _blocked(self, task, code, detail):
        state = self._state_for(task)
        state.create(self.adapter_id)
        state.transition("BLOCKED", code, detail=detail)
        return self._envelope_for_state("prepare", state, status="BLOCKED",
                                        reason_code=code, detail=detail)

    def build_argv(self, task, work_dir, session_id):
        document = self._discover()
        if not document.get("ok"):
            raise argv_module.RequestError(
                document.get("reason_code") or "CLI_CAPABILITY_MISMATCH",
                document.get("detail") or "capability discovery failed")
        prompt = leaf_guard.build_system_prompt(
            self.config, work_dir=work_dir,
            expected_artifacts=task.get("expected_artifacts") or [])
        built, _files = argv_module.build_claude_argv(
            self.config, task, work_dir, session_id,
            run_root=self._run_root(task), discovery=document,
            leaf_prompt=prompt, is_resume=bool(task.get("_k01_resume")))
        return built

    # ---------------------------------------------------------------- start
    def start(self, task):
        try:
            validate_task(task)
            state = self._state_for(task)
        except (IdentityError, ValueError):
            return super().start(task)
        with path_lock(state.path):
            try:
                document = state.get()
            except FileNotFoundError:
                return super().start(task)
            lease = self._lease_for(task, document)
            if lease is not None and document["status"] == "PREPARED":
                begin = lease.begin(evidence=self._lease_evidence(task, stage="begin_launch"))
                if not begin.get("ok"):
                    state.transition("BLOCKED", begin.get("code") or "BUDGET_STATE_INVALID",
                                     detail="budget lifecycle refused the launch")
                    return self._envelope_for_state("start", state, status="BLOCKED",
                                                    reason_code="BUDGET_STATE_INVALID")
            result = super().start(task)
            try:
                document = state.get()
            except FileNotFoundError:
                return result
            if lease is not None:
                self._settle_after_start(task, lease, document)
            return result

    def _settle_after_start(self, task, lease, document):
        status = document["status"]
        launch = document.get("launch") or {}
        evidence = self._lease_evidence(task, stage="start", launch_id=launch.get("launch_id"),
                                  pid=launch.get("pid"))
        if status == "RUNNING":
            lease.confirm(evidence=evidence)
            return
        if status == "UNCERTAIN":
            lease.uncertain(evidence=evidence)
            return
        if status in {"FAILED", "BLOCKED", "REJECTED"}:
            code = str(document.get("reason_code") or "")
            not_started = code in {
                "PROCESS_NOT_STARTED", "LAUNCH_BROKER_REFUSED", "LAUNCH_BROKER_UNAVAILABLE",
                "PREPARED_SPEC_CHANGED", "CREDENTIAL_UNAVAILABLE", "EVIDENCE_OPEN_FAILED",
                "PROCESS_CREATE_FAILED", "BUDGET_STATE_INVALID",
            }
            if not_started:
                lease.resolve("not_started", evidence=evidence)
            else:
                lease.uncertain(evidence=evidence)

    # ----------------------------------------------------------------- poll
    def poll(self, task):
        result = super().poll(task)
        try:
            state = self._state_for(task)
            document = state.get()
        except FileNotFoundError:
            return result
        lease = self._lease_for(task, document)
        if lease is not None:
            self._settle_terminal(task, lease, document)
        if result.get("status") == "RUNNING":
            progress = self._progress(task, document)
            if progress:
                result.setdefault("data", {})["progress"] = progress
        return result

    def _settle_terminal(self, task, lease, document):
        status = document["status"]
        evidence = self._lease_evidence(task, stage="terminal", status=status,
                                  reason=document.get("reason_code"))
        if status in {"RESULT_READY", "FAILED", "REJECTED", "CANCELLED"}:
            report = document.get("client_report") or {}
            lease.consume(evidence=evidence, usage=report.get("usage"),
                          session_id=document.get("session_id"),
                          observed_model=report.get("reported_model"))
        elif status in {"TIMEOUT", "UNCERTAIN"}:
            lease.uncertain(evidence=evidence)

    def cancel(self, task):
        result = super().cancel(task)
        try:
            state = self._state_for(task)
            document = state.get()
        except FileNotFoundError:
            return result
        lease = self._lease_for(task, document)
        if lease is not None and document["status"] in {"CANCELLED", "UNCERTAIN", "FAILED"}:
            self._settle_terminal(task, lease, document)
        return result

    def reconcile(self, task, *, actor=None, note=None):
        result = super().reconcile(task, actor=actor, note=note)
        try:
            state = self._state_for(task)
            document = state.get()
        except FileNotFoundError:
            return result
        lease = self._lease_for(task, document)
        if lease is not None and document["status"] in {
                "RESULT_READY", "FAILED", "REJECTED", "CANCELLED", "TIMEOUT", "UNCERTAIN"}:
            self._settle_terminal(task, lease, document)
        return result

    def _progress(self, task, document):
        stdout_path = self._check_evidence_path(document.get("stdout_path"))
        if stdout_path is None:
            candidates = [document.get("prepared"),
                          (document.get("data") or {}).get("prepared")]
            for prepared in candidates:
                if isinstance(prepared, dict) and prepared.get("evidence_dir"):
                    stdout_path = self._check_evidence_path(
                        str(Path(prepared["evidence_dir"]) / "stdout.log"))
                    if stdout_path is not None:
                        break
        if stdout_path is None or not stdout_path.is_file():
            return None
        try:
            if stdout_path.stat().st_size > 8 * 1024 * 1024:
                return {"truncated": True}
            text = stdout_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        summary = stream.scan_progress(text)
        path = self._run_root(task) / "stream_progress.json"
        previous = read_json(path) or {}
        if summary.get("events", 0) != previous.get("events"):
            atomic_write_json(path, {**summary, "updated_at": utc_now(),
                                     "observed_events": summary.get("events", 0)})
            state = self._state_for(task)
            state.event("CLIENT_PROGRESS", summary)
        return summary

    # --------------------------------------------------------------- parsing
    def parse_stdout(self, stdout_text, stderr_text, exit_code, task):
        work_dir = self._run_root(task) / "work"
        parsed = stream.parse_stream(
            stdout_text, stderr_text, exit_code, task, config=self.config,
            work_dir=work_dir, discovery=self._discovery_document)
        path = self._run_root(task) / "client_stream.json"
        atomic_write_json(path, {
            "schema": "agenthub.k01.client-stream/1",
            "task_id": task["task_id"], "run_id": task["run_id"],
            "attempt_id": task["attempt_id"],
            "ok": parsed.get("ok"), "reason_code": parsed.get("reason_code"),
            "detail": parsed.get("detail"), "session_id": parsed.get("session_id"),
            "model_id": parsed.get("model_id"), "usage": parsed.get("usage"),
            "stop_reason": parsed.get("stop_reason"),
            "event_count": parsed.get("event_count"),
            "tool_names": (parsed.get("client_report") or {}).get("tool_names"),
            "violations": parsed.get("violations"),
            "text_preview": (parsed.get("text") or "")[:2000],
            "captured_at": utc_now(),
        })
        return parsed

    # -------------------------------------------------------- terminal ingest
    def _ingest_terminal(self, state, response):
        document = state.get()
        task = self._task_from_state(document)
        exit_code = response.get("exit_code")
        if exit_code not in (None, 0):
            state.transition("FAILED", "PROCESS_EXITED_NONZERO",
                             detail="client exit code %s" % exit_code,
                             client_report={"exit_code": exit_code},
                             client_terminal=True, replay_allowed=False,
                             next_attempt_required=True)
            state.event("PROCESS_EXIT", {"exit_code": exit_code})
            return self._envelope_for_state("poll", state)

        stdout_path = self._stdout_path(document, response)
        stderr_path = self._stderr_path(document, response)
        stdout_text = read_text(stdout_path)
        stderr_text = read_text(stderr_path)
        parsed = self.parse_stdout(stdout_text, stderr_text, exit_code, task)
        state.update(stdout_path=str(stdout_path) if stdout_path else None,
                     stderr_path=str(stderr_path) if stderr_path else None,
                     session_id=parsed.get("session_id") or document.get("session_id"),
                     client_report=parsed.get("client_report"),
                     model_usage=parsed.get("usage"),
                     client_terminal=True)

        if not parsed.get("ok"):
            state.transition("REJECTED", parsed.get("reason_code") or "CLIENT_FAILED",
                             detail=parsed.get("detail"),
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("poll", state)

        expected = document["request"]["expected_artifacts"]
        published = delivery.stage_and_publish(
            self._run_root(task), expected, task, work_dir=self._run_root(task) / "work")
        state.update(artifacts=published)
        state.event("ARTIFACTS_PUBLISHED", {
            "verified": published.get("verified"),
            "published": published.get("published"),
            "reason": published.get("reason"),
        })
        if not published.get("verified"):
            state.transition("REJECTED", published.get("reason") or "ARTIFACT_MISSING",
                             detail="declared artifact delivery failed; client success is not accepted",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("poll", state)

        independent = delivery.verify_published(self._run_root(task), expected, task)
        if not independent.get("verified"):
            state.transition("REJECTED", independent.get("reason") or "ARTIFACT_MISSING",
                             detail="independent re-verification of the published tree failed",
                             replay_allowed=False, next_attempt_required=True)
            return self._envelope_for_state("poll", state)

        manifest = write_artifact_manifest(self._run_root(task), task, independent)
        state.transition("RESULT_READY", "OK", replay_allowed=False,
                         next_attempt_required=False, artifact_manifest=manifest.name,
                         artifacts=independent)
        state.event("ARTIFACTS_VERIFIED", {
            "count": len(independent["artifacts"]),
            "delivery": "atomic_stage_publish",
        })
        return self._envelope_for_state("poll", state)

    def _task_from_state(self, document):
        task = super()._task_from_state(document)
        request = document.get("request") or {}
        task["session_id"] = request.get("session_id")
        task["role"] = request.get("role") or "execute"
        task["real_mode"] = self.real_mode
        return task

    # -------------------------------------------------------------- artifacts
    def collect_artifacts(self, task):
        result = super().collect_artifacts(task)
        try:
            state = self._state_for(task)
            document = state.get()
        except FileNotFoundError:
            return result
        lease = self._lease_for(task, document)
        if lease is not None and document["status"] in {"RESULT_READY", "FAILED", "REJECTED"}:
            self._settle_terminal(task, lease, document)
        return result


def _discovery_public(document):
    if not document:
        return None
    return {
        "ok": document.get("ok"),
        "reason_code": document.get("reason_code"),
        "client_family": document.get("client_family"),
        "version": document.get("version"),
        "executable": document.get("executable"),
        "executable_sha256": document.get("executable_sha256"),
        "missing_required": document.get("missing_required"),
        "choices": document.get("choices"),
        "cache_hit": document.get("cache_hit"),
        "probed_at": document.get("probed_at"),
        "model_request": "NONE",
    }


def _remaining_seconds(default_timeout):
    # A single attempt budget is enforced by the broker wall clock; this only
    # rejects an obviously expired configuration value.
    try:
        return int(default_timeout) - 0
    except (TypeError, ValueError):
        return 0


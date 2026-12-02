"""Local client integration contract and official, bounded CLI runners."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from adapters.cli_output import parse_cli_output
from dispatch_authority import DispatchAuthority, authorize_process_start
from supervision import ProcessSupervisor

SUPPORTED, UNSUPPORTED, NOT_VERIFIED, BLOCKED, MANUAL_REQUIRED = (
    "SUPPORTED", "UNSUPPORTED", "NOT_VERIFIED", "BLOCKED", "MANUAL_REQUIRED",
)
OPERATIONS = (
    "discover", "health_check", "capabilities", "launch", "poll",
    "cancel", "get_result", "resume", "reconcile",
)
MODELS = {"doubao-cli": "seed-lite-7b", "opencode-cli": "opencode/mimo-v2.6-flash-free"}
MAX_OUTPUT = 2 * 1024 * 1024
QUOTA = re.compile(r"free usage limit reached|quota exceeded|insufficient_quota|credits exhausted", re.I)
SESSION = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
CLIENT_ENV_NAMES = {
    "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
}
OPENCODE_CONFIG = {
    "permission": {"*": "deny"},
    "agent": {"ah_synthetic": {"mode": "primary", "description": "Tool-free synthetic QA",
                               "permission": {"*": "deny"}}},
    "mcp": {},
    "plugin": [],
    "autoupdate": False,
    "share": "disabled",
}


def sha256_file(path):
    with Path(path).open("rb") as source:
        file_digest = getattr(hashlib, "file_digest", None)
        if callable(file_digest):
            return file_digest(source, "sha256").hexdigest()
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(65536), b""):
            digest.update(chunk)
        return digest.hexdigest()


def read_output(path):
    with Path(path).open("rb") as source:
        content = source.read(MAX_OUTPUT + 1)
    if len(content) > MAX_OUTPUT:
        raise ValueError("Output exceeds the parsing limit")
    return content.decode("utf-8-sig", errors="replace")


def parse_opencode(text):
    events = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            return {"ok": False, "reason": "OPENCODE_INVALID_JSONL"}
        if not isinstance(event, dict):
            return {"ok": False, "reason": "OPENCODE_INVALID_EVENT"}
        events.append(event)
    if any(e.get("type") == "error" for e in events):
        return {"ok": False, "reason": "OPENCODE_ERROR_EVENT"}
    if any(e.get("type") in {"tool_use", "tool_call"} for e in events):
        return {"ok": False, "reason": "UNEXPECTED_TOOL_EVENT"}
    sessions = {e["sessionID"] for e in events
                if isinstance(e.get("sessionID"), str) and SESSION.fullmatch(e["sessionID"])}
    steps = [e for e in events if e.get("type") == "step_start"]
    parts = [e.get("part") for e in events if e.get("type") == "text"]
    final = events[-1] if events else {}
    part = final.get("part")
    if (len(sessions) != 1 or not steps or final.get("type") != "step_finish"
            or final.get("sessionID") not in sessions or not isinstance(part, dict)
            or part.get("reason") != "stop" or not parts
            or any(not isinstance(p, dict) or not isinstance(p.get("text"), str) for p in parts)
            or any(e.get("sessionID") not in sessions for e in events)):
        return {"ok": False, "reason": "OPENCODE_MISSING_TERMINAL_EVIDENCE"}
    observed = set()
    for event in steps:
        meta = event.get("part")
        if isinstance(meta, dict) and isinstance(meta.get("providerID"), str) and isinstance(meta.get("modelID"), str):
            observed.add(meta["providerID"] + "/" + meta["modelID"])
    if len(observed) > 1:
        return {"ok": False, "reason": "OPENCODE_MODEL_CHANGED"}
    return {"ok": True, "session_id": next(iter(sessions)),
            "text": "".join(p["text"] for p in parts),
            "observed_model": next(iter(observed), None), "usage": part.get("tokens"),
            "terminal": "step_finish:stop"}


def parse_doubao(stdout, stderr, exit_code):
    result = parse_cli_output(stdout, stderr, exit_code)
    final = result.get("final_json") or {}
    session = result.get("session_id")
    if (exit_code != 0 or final.get("type") != "result" or final.get("subtype") != "success"
            or result.get("is_error") is not False or not isinstance(session, str)
            or not SESSION.fullmatch(session) or result.get("tool_call_count")
            or result.get("tool_calls_truncated") or not isinstance(result.get("result_content"), str)):
        return {"ok": False, "reason": "DOUBAO_MISSING_SAFE_TERMINAL"}
    observed = final.get("model_id") or final.get("model")
    return {"ok": True, "session_id": session, "text": result["result_content"],
            "observed_model": observed if isinstance(observed, str) else None,
            "usage": result.get("provider_usage"), "terminal": "result:success"}


def client_env():
    return {name: value for name, value in os.environ.items() if name.upper() in CLIENT_ENV_NAMES}


def load_open_code_env(data_dir, config=None):
    """Client-specific scope and tool denial. The Windows user remains the same."""
    env = client_env()
    for kind in ("CONFIG", "DATA", "STATE", "CACHE"):
        directory = data_dir / kind.lower()
        directory.mkdir(parents=True, exist_ok=True)
        env[f"XDG_{kind}_HOME"] = str(directory)
    env.update({
        "OPENCODE_CONFIG_CONTENT": json.dumps(OPENCODE_CONFIG if config is None else config),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_LSP_DOWNLOAD": "true",
    })
    return env


class ClientAdapter:
    def __init__(self, client_id):
        self.client_id = client_id
        self.launch_limit = 1

    def discover(self):
        return {"status": NOT_VERIFIED}

    def health_check(self):
        return {"status": NOT_VERIFIED}

    def capabilities(self):
        support = {method: UNSUPPORTED for method in OPERATIONS}
        support.update(discover=NOT_VERIFIED, health_check=NOT_VERIFIED,
                       capabilities=SUPPORTED, poll=SUPPORTED, cancel=SUPPORTED,
                       get_result=SUPPORTED, reconcile=SUPPORTED)
        for method in OPERATIONS:
            implementation = getattr(type(self), method, None)
            base = getattr(ClientAdapter, method, None)
            if callable(implementation) and implementation is not base:
                support[method] = NOT_VERIFIED
        return {"client": self.client_id, "status": self.health_check()["status"],
                "support": support,
                "models": [], "session": NOT_VERIFIED, "concurrency_limit": 1,
                "permission_boundary": "Unverified", "cost": "Unknown"}

    def launch(self, task, run_dir, session_id=None):
        return {"state": BLOCKED, "reason": "CAPABILITY_UNSUPPORTED"}

    def poll(self, run_dir):
        paths = ("supervisor-attempt.json", "launch.json", "stdout.jsonl", "stderr.log", "outcome.json")
        return {"status": SUPPORTED, "evidence": [name for name in paths if (run_dir / name).is_file()]}

    def cancel(self, run_dir):
        ProcessSupervisor(run_dir).request_cancel()
        return {"status": SUPPORTED, "reason": "CANCELLATION_REQUESTED"}

    def get_result(self, run_dir, expected_sha):
        with (run_dir / "result.json").open("rb") as stream:
            content = stream.read(MAX_OUTPUT + 1)
        if len(content) > MAX_OUTPUT or hashlib.sha256(content).hexdigest() != expected_sha:
            raise ValueError("Result changed or exceeds its size limit")
        return json.loads(content)

    def resume(self, task, run_dir, session_id):
        return {"state": BLOCKED, "reason": "SESSION_RESUME_UNSUPPORTED"}

    def reconcile(self, run_dir, hashes):
        try:
            return bool(hashes) and all(
                name in {"supervisor-attempt.json", "launch.json", "stdout.jsonl",
                         "stderr.log", "outcome.json", "result.json"}
                and not (run_dir / name).is_symlink() and sha256_file(run_dir / name) == expected
                for name, expected in hashes.items()
            )
        except (OSError, TypeError, ValueError):
            return False


class ManualClient(ClientAdapter):
    def __init__(self, client_id, instruction, entry=None, path=None, programmatic=None):
        super().__init__(client_id)
        self.instruction = instruction
        self.entry = entry
        self.path = path
        self.programmatic = programmatic

    def discover(self):
        found = (Path(self.path).is_file() if self.path else bool(self.entry and shutil.which(self.entry)))
        return {"status": SUPPORTED if found else NOT_VERIFIED, "installed": found}

    def health_check(self):
        return {"status": MANUAL_REQUIRED, "instruction": self.instruction}

    def capabilities(self):
        result = super().capabilities()
        result["support"].update(discover=self.discover()["status"], health_check=SUPPORTED,
                                 capabilities=SUPPORTED, launch=MANUAL_REQUIRED, resume=MANUAL_REQUIRED)
        result["permission_boundary"] = "Interactive client policy"
        result["cost"] = "Current client selection"
        if self.programmatic:
            result["programmatic"] = self.programmatic
        return result

    def launch(self, task, run_dir, session_id=None):
        return {"state": MANUAL_REQUIRED, "reason": self.instruction}


class CliClient(ClientAdapter):
    """Opt-in native executable. CLI evidence never implies MCP submission."""

    requires_dispatch_authority = True

    def __init__(self, client_id, config):
        super().__init__(client_id)
        self.config = config
        self.client_version = config.get("version")
        self.executable = Path(config.get("executable") or ".")
        self.model = MODELS[client_id]
        limit = config.get("max_launches", 1)
        if type(limit) is not int or not 1 <= limit <= (2 if client_id == "doubao-cli" else 4):
            raise ValueError("Invalid client launch limit")
        self.launch_limit = limit
        self._dispatch_authority_database = None

    def _bind_dispatch_authority(self, authority):
        if type(authority) is not DispatchAuthority:
            raise ValueError("CliClient requires a concrete Leader DispatchAuthority")
        path = os.path.realpath(authority.database)
        if (self._dispatch_authority_database is not None
                and self._dispatch_authority_database != path):
            raise ValueError("CliClient authority database is already bound")
        self._dispatch_authority_database = path

    def discover(self):
        exists = self.executable.is_absolute() and self.executable.is_file()
        return {"status": SUPPORTED if exists else NOT_VERIFIED,
                "installed": exists, "version": self.config.get("version") if exists else None}

    def health_check(self):
        if self.config.get("enabled") is not True:
            return {"status": BLOCKED, "reason": "LOCAL_PROFILE_DISABLED"}
        if not self.discover()["installed"]:
            return {"status": BLOCKED, "reason": "NATIVE_BINARY_UNAVAILABLE"}
        expected = self.config.get("sha256")
        try:
            matched = (isinstance(expected, str) and self.executable.suffix.lower() == ".exe"
                       and not self.executable.is_symlink()
                       and sha256_file(self.executable) == expected.casefold())
        except OSError:
            matched = False
        if not matched:
            return {"status": BLOCKED, "reason": "BINARY_PIN_MISMATCH"}
        if self.config.get("preflight_approved") is not True:
            return {"status": BLOCKED, "reason": "PREFLIGHT_NOT_APPROVED"}
        return {"status": SUPPORTED, "quota": NOT_VERIFIED}

    def capabilities(self):
        result = super().capabilities()
        readiness = result["status"]
        result.update(models=[self.model], cost="low" if self.client_id == "doubao-cli" else "free",
                      permission_boundary=("ask_always; no OS sandbox" if self.client_id == "doubao-cli"
                                           else "deny-all client policy; no OS sandbox"))
        result["support"].update(discover=SUPPORTED, health_check=SUPPORTED, capabilities=SUPPORTED,
                                 launch=NOT_VERIFIED if readiness == SUPPORTED else BLOCKED,
                                 poll=SUPPORTED, cancel=SUPPORTED, get_result=SUPPORTED,
                                 resume=NOT_VERIFIED if readiness == SUPPORTED else BLOCKED,
                                 reconcile=SUPPORTED)
        return result

    def argv(self, prompt, work_dir, session_id=None):
        binary = str(self.executable)
        if self.client_id == "doubao-cli":
            resume = ["--resume", session_id] if session_id else []
            return [binary, "-C", str(work_dir), *resume, "-p", prompt, "--model", self.model,
                    "--effort", "low", "--permission-mode", "ask_always", "--output-format", "json"]
        resume = ["--session", session_id] if session_id else []
        return [binary, "--pure", "--print-logs", "--log-level", "WARN",
                "run", "--dir", str(work_dir), "--agent", "ah_synthetic", *resume,
                "--format", "json", "--model", self.model, "--title", "AgentHub synthetic QA",
                "--", prompt]

    def launch(self, task, run_dir, session_id=None):
        authority = task.get("dispatch_authority")
        if (type(authority) is not DispatchAuthority
                or self._dispatch_authority_database is None
                or os.path.realpath(authority.database) != self._dispatch_authority_database
                or any(not isinstance(task.get(key), str) or not task[key].strip()
                       for key in ("plan_id", "step_id", "attempt_id", "run_id"))):
            return {"state": BLOCKED, "reason": "LEADER_AUTHORITY_REQUIRED",
                    "budget": "RELEASED", "origin": "NO_LAUNCH"}
        health = self.health_check()
        if health["status"] != SUPPORTED:
            return {"state": BLOCKED, "reason": health["reason"], "budget": "RELEASED"}
        run_dir = run_dir.resolve()
        state_dir = run_dir.parents[1]
        work_dir = state_dir / "work" / (task.get("resume_run_id") or run_dir.name)
        work_dir.mkdir(parents=True, exist_ok=bool(session_id))
        if work_dir.is_symlink() or not work_dir.resolve().is_relative_to(state_dir / "work"):
            return {"state": BLOCKED, "reason": "CLIENT_WORK_SCOPE_INVALID", "budget": "RELEASED"}
        timeout = self.config.get("timeout_seconds", 75)
        if type(timeout) is not int or not 1 <= timeout <= 180:
            return {"state": BLOCKED, "reason": "TIMEOUT_INVALID", "budget": "RELEASED"}
        run_id = task.get("run_id") or run_dir.name
        attempt_id = task.get("attempt_id")
        supervisor = ProcessSupervisor(run_dir, timeout=timeout, run_id=run_id,
                                       attempt_id=attempt_id)
        env = (load_open_code_env(state_dir / "client-data")
               if self.client_id == "opencode-cli" else client_env())
        env["AH_DISPATCHER_RUN_ID"] = run_id
        if attempt_id:
            env["AH_DISPATCHER_ATTEMPT_ID"] = attempt_id
        prompt = ("Synthetic software QA. Return only JSON. Do not use tools, files, network actions "
                  "or shell commands. Do not request permission.\n" + task["prompt"])
        def checked_authority():
            if (hashlib.sha256(prompt.encode("utf-8")).hexdigest() != task.get("prompt_sha256")
                    or session_id != task.get("session_id")):
                raise ValueError("actual CLI prompt/session does not match the authoritative request")
            receipt = authorize_process_start(authority, task, client_id=self.client_id,
                                               model_id=self.model)
            expected = {"plan_id": task.get("plan_id"), "step_id": task.get("step_id"),
                        "attempt_id": attempt_id, "run_id": run_id,
                        "state": "START_GRANTED"}
            if not isinstance(receipt, dict) or any(receipt.get(k) != v for k, v in expected.items()):
                raise RuntimeError("Leader launch authority receipt does not match the task tuple")
            return receipt
        pid, outcome = supervisor.launch(self.argv(prompt, work_dir, session_id), cwd=work_dir,
                                         env=env, run_id=run_id, attempt_id=attempt_id,
                                         before_spawn=checked_authority)
        if outcome.get("reason") == "OS_ISOLATION_UNAVAILABLE":
            return {"state": BLOCKED, "reason": "OS_ISOLATION_UNAVAILABLE",
                    "budget": "RELEASED", "origin": "NO_LAUNCH"}
        budget = "CONFIRMED" if pid else "UNCERTAIN"
        metadata = {"pid": pid, "run_id": run_id, "attempt_id": attempt_id,
            "client_id": self.client_id, "model_requested": self.model, "effort_requested": (
            "low" if self.client_id == "doubao-cli" else None), "budget": budget,
            "origin": "REAL_CLI" if pid else "NO_LAUNCH", "exit_code": outcome.get("exit_code")}
        paths = [Path(path) for path in (supervisor.stdout_path, supervisor.stderr_path,
                                        supervisor.launch_path, supervisor.outcome_path,
                                        supervisor.attempt_path)]
        hashes = {p.name: sha256_file(p) for p in paths if p.is_file()}
        metadata["artifacts"] = hashes
        if not pid and outcome.get("reason") == "CANCELLED_BEFORE_START":
            return {**metadata, "state": "CANCELLED", "budget": "RELEASED",
                    "reason": "CANCELLED_BEFORE_START"}
        if outcome.get("reason") == "CANCELLED":
            return {**metadata, "state": "CANCELLED", "reason": "CANCELLED"}
        stdout, stderr = (read_output(path) for path in paths[:2])
        if QUOTA.search(stderr) or (outcome.get("exit_code") != 0 and QUOTA.search(stdout)):
            return {**metadata, "state": BLOCKED, "reason": "BLOCKED_QUOTA"}
        if outcome.get("reason") != "EXITED" or outcome.get("exit_code") != 0:
            return {**metadata, "state": "UNCERTAIN", "reason": outcome.get("reason")}
        expected_launch = outcome.get("launch_sha256")
        if not expected_launch or hashes.get("launch.json") != expected_launch:
            return {**metadata, "state": "UNCERTAIN", "reason": "LAUNCH_EVIDENCE_MISSING"}
        parsed = (parse_opencode(stdout) if self.client_id == "opencode-cli"
                  else parse_doubao(stdout, stderr, outcome.get("exit_code")))
        if not parsed["ok"]:
            return {**metadata, "state": "UNCERTAIN", "reason": parsed["reason"]}
        if parsed["observed_model"] and parsed["observed_model"] != self.model:
            return {**metadata, "state": "UNCERTAIN", "reason": "MODEL_MISMATCH"}
        if session_id and parsed["session_id"] != session_id:
            return {**metadata, "state": "UNCERTAIN", "reason": "SESSION_MISMATCH"}
        try:
            artifact = json.loads(parsed["text"])
        except ValueError:
            return {**metadata, "state": "UNCERTAIN", "reason": "MODEL_RESULT_INVALID_JSON"}
        if not isinstance(artifact, dict) or artifact.get("task_id") != task["task_id"]:
            return {**metadata, "state": "UNCERTAIN", "reason": "MODEL_RESULT_TASK_MISMATCH"}
        path = run_dir / "result.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump(artifact, stream, ensure_ascii=False, allow_nan=False, indent=2)
        hashes[path.name] = sha256_file(path)
        return {**metadata, "state": "RESULT_READY", "session_id": parsed["session_id"],
                "model_reported": parsed["observed_model"], "provider_usage": parsed["usage"],
                "terminal": parsed["terminal"]}

    def resume(self, task, run_dir, session_id):
        if not isinstance(session_id, str) or not SESSION.fullmatch(session_id):
            return {"state": BLOCKED, "reason": "SESSION_ID_INVALID", "budget": "RELEASED"}
        return self.launch(task, run_dir, session_id)


def registry(config, *, adapter_injections=None):
    """Build the default client registry with explicit per-name injections.

    Injections are process-local adapter objects. Keeping credentials behind
    an adapter's bearer provider avoids adding token fields to profile files.
    """
    adapters = {
        "codex": ManualClient("codex", "Continue in the active Codex Leader chat.", "codex"),
        "doubao-cli": CliClient("doubao-cli", config.get("doubao-cli", {})),
        "opencode-cli": CliClient("opencode-cli", config.get("opencode-cli", {})),
        "doubao-desktop": ManualClient("doubao-desktop", "Open Doubao and choose Work Tasks.",
                                       path=config.get("doubao-desktop", {}).get("executable"),
                                       programmatic={"status": NOT_VERIFIED,
                                                     "reason": "NO_VERIFIED_DESKTOP_START_OR_RESUME"}),
        "workbuddy-gui": ManualClient("workbuddy-gui", "Open an authorized WorkBuddy desktop chat.",
                                       path=config.get("workbuddy-gui", {}).get("executable"),
                                       programmatic={"status": BLOCKED,
                                                     "reason": "AUTHORIZED_LOCAL_ASSISTANT_API_REQUIRED"}),
    }
    if adapter_injections is not None:
        if not isinstance(adapter_injections, dict):
            raise TypeError("adapter_injections must be a mapping of client names to adapter objects")
        adapters.update(adapter_injections)
    return adapters

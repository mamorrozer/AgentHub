"""Capability matrix for the TASK 28 worker adapter delivery."""

from __future__ import annotations

from .storage import utc_now

SCHEMA = "agenthub.adapter-capability-matrix/1"
OPERATIONS = (
    "doctor", "prepare", "start", "poll", "cancel", "reconcile",
    "collect_artifacts", "cleanup",
)


def _ops(value):
    return {name: value for name in OPERATIONS}


def _operations(**values):
    return {name: values.get(name, "SUPPORTED_TEST_ONLY") for name in OPERATIONS}


OPEN_CODE = {
    "priority": 1,
    "client_id": "opencode-cli",
    "adapter_id": "opencode-cli-adapter",
    "client_family": "OpenCode CLI",
    "transport": "stdio-jsonl",
    "auto_dispatch_candidate": True,
    "auto_dispatch_condition": "real preflight, executable pin, model quota and Host launch grant",
    "test_only_verified": True,
    "real_client_status": "NOT_RUN / NOT_VERIFIED",
    "blocker": "REAL_PREFLIGHT_NOT_RUN",
    "operations": _ops("SUPPORTED_TEST_ONLY"),
    "real_prerequisites": [
        "official opencode executable at an absolute path",
        "SHA-256 pin and version recorded",
        "approved model and verified free/quota status",
        "agent and permission profile limited to the run workspace",
        "Host Launch Broker grant issued and verified",
    ],
    "budget": {"unit": "launches", "max_launches": 1, "timeout_seconds": 75,
               "retry": "FORBIDDEN"},
    "expected_artifacts": ["outputs/artifact.json", "stdout.log", "stderr.log",
                            "artifacts.json", "launch outcome"],
    "authorization_scope": [
        "run work directory read/write",
        "output directory read/write",
        "no credential file read by AgentHub",
        "no GUI, MCP or event-platform action",
    ],
    "command_template": "opencode --pure --print-logs --log-level WARN run --dir <work> --agent <agent> [--session <id>] --format json --model <model> --title <title> -- <prompt>",
}

DOUBAO = {
    "priority": 2,
    "client_id": "doubao-cli",
    "adapter_id": "doubao-cli-adapter",
    "client_family": "Doubao CLI",
    "transport": "stdio-json",
    "auto_dispatch_candidate": True,
    "auto_dispatch_condition": "real preflight, executable pin, approved model/effort and Host launch grant",
    "test_only_verified": True,
    "real_client_status": "NOT_RUN / NOT_VERIFIED",
    "blocker": "REAL_PREFLIGHT_NOT_RUN",
    "operations": _ops("SUPPORTED_TEST_ONLY"),
    "real_prerequisites": [
        "official doubao executable at an absolute path",
        "SHA-256 pin and version recorded",
        "approved seed-lite-7b/low request and quota",
        "one launch per attempt; 75 second timeout",
        "Host Launch Broker grant issued and verified",
    ],
    "budget": {"unit": "launches", "max_launches": 1, "timeout_seconds": 75,
               "retry": "FORBIDDEN"},
    "expected_artifacts": ["outputs/artifact.json", "stdout.log", "stderr.log",
                            "artifacts.json", "launch outcome"],
    "authorization_scope": [
        "run work directory read/write",
        "output directory read/write",
        "no token/cookie/config read by AgentHub",
        "no GUI, MCP or event-platform action",
    ],
    "command_template": "doubao -C <work> [--resume <id>] -p <prompt> --model seed-lite-7b --effort low --permission-mode ask_always --output-format json",
}

WORKBUDDY_ACP = {
    "priority": 3,
    "client_id": "workbuddy-acp",
    "adapter_id": "workbuddy-acp-adapter",
    "client_family": "WorkBuddy ACP",
    "transport": "stdio-jsonrpc-unverified",
    "auto_dispatch_candidate": False,
    "auto_dispatch_condition": "never in this task",
    "test_only_verified": True,
    "real_client_status": "NOT_RUN / ACP_INITIALIZE_UNPROVEN",
    "blocker": "ACP_INITIALIZE_UNPROVEN",
    "operations": {
        "doctor": "BLOCKED",
        "prepare": "BLOCKED",
        "start": "BLOCKED",
        "poll": "BLOCKED",
        "cancel": "BLOCKED",
        "reconcile": "BLOCKED",
        "collect_artifacts": "BLOCKED",
        "cleanup": "LOCAL_ONLY",
    },
    "real_prerequisites": [
        "official ACP launch command and protocol version documented",
        "real initialize response with capabilities and serverInfo captured",
        "session/new and session/cancel behaviour verified",
        "MCP tool inventory and scope approved",
        "not satisfied by historical config, CLI help or wb-shim",
    ],
    "budget": {"unit": "launches", "max_launches": 0, "timeout_seconds": 0,
               "retry": "FORBIDDEN"},
    "expected_artifacts": [],
    "authorization_scope": ["no process", "no GUI", "no MCP", "no account credential"],
    "command_template": "BLOCKED — no confirmed official ACP launch command; do not infer one from config files",
}

WORKBUDDY_MANUAL = {
    "priority": 4,
    "client_id": "workbuddy-manual",
    "adapter_id": "workbuddy-manual-adapter",
    "client_family": "WorkBuddy human handoff",
    "transport": "manual-handoff",
    "auto_dispatch_candidate": False,
    "auto_dispatch_condition": "human operator only",
    "test_only_verified": True,
    "real_client_status": "NOT_RUN / MANUAL_ONLY",
    "blocker": "NO_VERIFIED_TERMINAL_SESSION_CONTRACT",
    "operations": {
        "doctor": "MANUAL_REQUIRED",
        "prepare": "MANUAL_REQUIRED",
        "start": "MANUAL_REQUIRED",
        "poll": "MANUAL_REQUIRED",
        "cancel": "MANUAL_REQUIRED",
        "reconcile": "LIMITED_TO_HANDOFF",
        "collect_artifacts": "LIMITED_TO_HANDOFF",
        "cleanup": "LOCAL_ONLY",
    },
    "real_prerequisites": [
        "human operator accepts the handoff request",
        "artifact files placed under outputs/",
        "operator writes handoff/RECEIPT.json with action reviewed|cancelled",
    ],
    "budget": {"unit": "manual_handoffs", "max_handoffs": 1, "timeout_seconds": 0,
               "retry": "FORBIDDEN"},
    "expected_artifacts": ["outputs/artifact.json", "handoff/RECEIPT.json",
                            "artifacts.json"],
    "authorization_scope": ["human filesystem handoff only", "no API", "no GUI automation"],
    "command_template": "NO COMMAND — create handoff/REQUEST.json and wait for a human receipt",
}

CODEX = {
    "priority": 99,
    "client_id": "codex",
    "adapter_id": "codex-exec-adapter",
    "client_family": "Codex CLI",
    "transport": "stdio-jsonl",
    "auto_dispatch_candidate": False,
    "auto_dispatch_condition": "explicit client_id=codex and owner-approved provider profile; never auto-route",
    "test_only_verified": True,
    "real_client_status": "NOT_RUN / NOT_VERIFIED",
    "blocker": "LOCAL_OWNER_TRUST_AND_PROVIDER_PIN_REQUIRED",
    "operations": _ops("SUPPORTED_TEST_ONLY"),
    "real_prerequisites": [
        "explicit Codex task selection; no automatic fallback routing",
        "enabled project profile with explicit model and reasoning effort",
        "verified executable version and SHA-256 pin",
        "LOCAL_TRUSTED_OWNER trust and one-launch TTY authorization",
        "authorized project directory and explicit user budget",
    ],
    "budget": {"unit": "launches", "max_launches": 1, "timeout_seconds": 300,
               "retry": "FORBIDDEN"},
    "expected_artifacts": ["outputs/artifact.json", "stdout.log", "stderr.log",
                            "artifacts.json", "launch fact"],
    "authorization_scope": ["explicit project allowlist", "no CLI login credential read or copy"],
    "command_template": "codex exec --json --sandbox workspace-write -C <isolated work> -m <model> -c model_reasoning_effort=<effort> -- <prompt>",
}


def capability_matrix():
    return {
        "schema": SCHEMA,
        "created_at": utc_now(),
        "task": "TASK 28 MULTI-AGENT WORKER ADAPTERS",
        "status": "TEST_ONLY",
        "adapter_operations": list(OPERATIONS),
        "clients": [OPEN_CODE, DOUBAO, WORKBUDDY_ACP, WORKBUDDY_MANUAL, CODEX],
        "other_approved_clients": [],
        "other_approved_clients_note": (
            "No further client has a documented, approved non-interactive interface in "
            "RC1/TASK 10 records; none was invented for this task."
        ),
        "broker_boundary": {
            "required": "Host Launch Broker with is_host_broker=True",
            "methods": ["doctor", "prepare", "start", "poll", "cancel",
                        "reconcile", "cleanup"],
            "adapter_direct_process": False,
            "real_launch_fact_required": True,
        },
        "test_only": True,
        "production_eligible": False,
    }


def matrix_markdown(document=None):
    document = document or capability_matrix()
    lines = [
        "# Adapter capability matrix",
        "",
        "Status: **TEST_ONLY / NOT PRODUCTION**.",
        "",
        "| Priority | Client | Auto dispatch | Real client | Blocker |",
        "|---:|---|---|---|---|",
    ]
    for client in document["clients"]:
        lines.append("| %s | `%s` | %s | %s | %s |" % (
            client["priority"], client["client_id"],
            "YES (conditional)" if client["auto_dispatch_candidate"] else "NO",
            client["real_client_status"], client["blocker"],
        ))
    lines += ["", "## Operation support", "",
              "| Client | " + " | ".join(OPERATIONS) + " |",
              "|---|" + "|".join(["---"] * len(OPERATIONS)) + "|"]
    for client in document["clients"]:
        lines.append("| `%s` | %s |" % (
            client["client_id"],
            " | ".join(client["operations"][name] for name in OPERATIONS),
        ))
    lines += [
        "",
        "`SUPPORTED_TEST_ONLY` means the lifecycle was exercised only against a",
        "controlled synthetic STDIO client through the synthetic Host broker. It",
        "does not mean a real OpenCode or Doubao model request succeeded.",
        "",
        "## Guardrails",
        "",
        "- Codex is explicitly supported when selected by client_id and enabled in the owner-reviewed project profile.",
        "  It has no automatic fallback or routing path.",
        "- WorkBuddy ACP remains `BLOCKED` until a real initialize response is",
        "  captured; the synthetic ACP handshake proves framing only.",
        "- Adapters cannot spawn a process; `agenthub_workers` has no process or",
        "  network imports. The Host broker owns every launch.",
        "- No token, cookie, API key, private key or account file was read.",
    ]
    return "\n".join(lines) + "\n"

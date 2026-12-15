# -*- coding: utf-8 -*-
"""V08: client-facing metadata for the Controller MCP tools.

Why this module exists
----------------------
The v0.4.0 tool list exposed correct names and JSON types but almost no
semantics: no parameter descriptions, no read-only/write hints, no side-effect
warnings, no error names, no examples.  A first-time user (or an LLM client)
therefore could not tell

* whether ``project`` is a short name, a relative path or an absolute path,
* which calls change state or start processes,
* what ``attempt`` means for execution evidence,
* that ``create_task`` with a ``goal`` replaces the existing DAG by default.

This module only *describes* the existing behaviour.  It does not change any
handler, default or return value; ``apply()`` merges the descriptions into the
tool definitions produced by ``mcp_server`` / ``task45_tools``.
"""
from __future__ import annotations

from typing import Any

PROJECT_DESC = (
    "Project directory. Prefer an absolute path such as "
    "'<DATA_ROOT>/projects/demo'. A bare name (e.g. 'demo') is resolved "
    "relative to the AgentHub program root, NOT the data root - that is the "
    "known v0.4.0 identity limitation tracked as Issue #1 / U07. Paths returned "
    "by agenthub_list_projects ('projects/<name>') are data-root relative and "
    "are not accepted here; join them with AGENTHUB_DATA_DIR first."
)

TOOLS: dict[str, dict[str, Any]] = {
    "agenthub_list_projects": {
        "title": "List projects (read-only)",
        "description": (
            "Read-only. Lists initialized projects found under "
            "<AGENTHUB_DATA_DIR>/projects with status counts. Returns "
            "{schema, projects[], total}. Each item has a data-root-relative "
            "'path' ('projects/<name>'), display_name, goal, counts, "
            "registered flag. Side effects: none. Errors: none - an empty data "
            "root returns projects: []. Join 'path' with AGENTHUB_DATA_DIR "
            "before passing it to another tool."
        ),
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_read_project": {
        "title": "Read one project (read-only)",
        "description": (
            "Read-only. Returns the project goal, per-status counts and the "
            "budget ledger for one project. With with_handoff=true it also "
            "returns the compact TASK41 handoff. Returns {ok, project, goal, "
            "counts, budget}. If the directory has no state.json it returns "
            "{ok:false, status:'NOT_INITIALIZED', project, hint} - the path "
            "echoed in the response shows where the server actually looked. "
            "Side effects: none."
        ),
        "params": {
            "project": PROJECT_DESC,
            "with_handoff": "true also returns the compact worker handoff contract. Default false.",
        },
        "examples": [
            {"arguments": {"project": "<DATA_ROOT>/projects/demo"},
             "description": "Read a project by absolute path"},
        ],
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_create_task": {
        "title": "Create/replace task steps (writes state)",
        "description": (
            "State-changing. Creates the step DAG for a project from explicit "
            "'specs' or from a natural-language 'goal'. NOTE: with a 'goal' the "
            "default is replace=true, so existing steps and their history are "
            "replaced; pass replace=false to merge into an existing DAG. "
            "Returns {ok, steps:[...]} or {ok:false, error:{code,message}} "
            "inside an MCP isError result. Common codes: MISSING_ARGUMENT, "
            "PROJECT_NOT_INITIALIZED, PROJECT_NOT_AUTHORIZED (the project is "
            "not listed in .agenthub_personal/worker_policy.json), "
            "CAPABILITY_MISSING (e.g. agent='local' declared for role "
            "'implement'; Local may only run text/file_write/run/review). "
            "Side effects: writes state.json and memory; never launches a "
            "worker."
        ),
        "params": {
            "project": PROJECT_DESC,
            "goal": "Natural-language goal. Used to build the DAG when 'specs' is absent.",
            "specs": (
                "Explicit steps: [{step_id, title, role, agent, depends_on[], "
                "expected_artifacts[], prompt?, timeout_seconds?}]. role is a "
                "capability key such as requirements|implement|tests|verify|review|summarize. "
                "agent must have the capability: local=text/file_write/run/review "
                "(no code), codex/doubao/opencode/antigravity=code."
            ),
            "mode": "Planning depth hint: fast|balanced|deep. Default balanced.",
            "constraints": "Free-form constraints recorded with the plan (list of strings).",
            "replace": "true replaces existing steps; false merges into the existing DAG. The goal-only path defaults to true.",
            "auto_assign": "true lets the router pick agents for steps that omit 'agent'. Default false.",
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True,
                        "idempotentHint": False, "openWorldHint": False},
        "examples": [
            {"arguments": {"project": "<DATA_ROOT>/projects/demo",
                            "goal": "Ship a README section with tested examples"},
             "description": "Goal-only plan (replaces existing steps)"},
        ],
    },
    "agenthub_dispatch_batch": {
        "title": "Dispatch ready steps (starts local processes)",
        "description": (
            "State-changing AND process-launching. Starts one local worker "
            "process per ready step (and per project when 'projects' is used). "
            "wait=true blocks until the run finishes or 'timeout' seconds pass; "
            "wait=false returns immediately with a run_id you can poll with "
            "agenthub_get_status. This tool is the only one that executes work; "
            "it does not call an online model unless a step's agent is an "
            "online client AND that client is enabled/authorized/budgeted. "
            "Returns {ok, project, run_id, finished, status, summary} when "
            "waited. Errors: PROJECT_NOT_INITIALIZED, PROJECT_NOT_AUTHORIZED, "
            "MISSING_ARGUMENT when neither project nor projects is given."
        ),
        "params": {
            "project": PROJECT_DESC + " Use this for a single project.",
            "projects": "List of project paths for a concurrent multi-project dispatch.",
            "step_ids": "Subset of step ids to dispatch; default all ready steps.",
            "wait": "true = block until finished (default true for a single project, false for multi-project).",
            "timeout": "Seconds to wait when wait=true (default 120). The run continues after a timeout.",
            "max_concurrent_projects": "Upper bound for parallel projects (default 3).",
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": True},
        "examples": [
            {"arguments": {"project": "<DATA_ROOT>/projects/demo", "wait": True, "timeout": 300},
             "description": "Run every ready Local step and wait"},
        ],
    },
    "agenthub_get_status": {
        "title": "Status (read-only)",
        "description": (
            "Read-only. Returns running flag, per-status counts, attention "
            "items and the budget ledger. brief=true trims the response. "
            "Safe to poll every few seconds while a dispatch is running. "
            "Returns {ok, project, running, counts, all_completed, budget, "
            "attention?}. Unknown project: {ok:false,status:'NOT_INITIALIZED'}."
        ),
        "params": {
            "project": PROJECT_DESC,
            "brief": "true returns counts/budget only (smaller payload). Default false.",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_get_artifacts": {
        "title": "Artifacts + hashes (read-only)",
        "description": (
            "Read-only. Lists expected artifacts for the project (or one step), "
            "recomputes SHA-256 and reports verified/missing. include_content=true "
            "adds a bounded text preview (max_chars, default 800) - binary "
            "files are skipped. Returns {ok, artifacts:[{path, sha256, "
            "verified, content?}], counts}. Side effects: none."
        ),
        "params": {
            "project": PROJECT_DESC,
            "step_id": "Limit to one step id, e.g. STEP-04.",
            "include_content": "true adds a text preview of each artifact.",
            "max_chars": "Preview budget per artifact when include_content=true (default 800).",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_cancel": {
        "title": "Cancel run (destructive)",
        "description": (
            "State-changing. Kills the active dispatch process tree (graceful "
            "first, then forced after 'grace' seconds). Running steps become "
            "UNCERTAIN and are never auto-replayed. Returns {ok, killed_process, "
            "running, counts}. Cancelling an idle/completed project is a no-op "
            "and returns ok:true with killed_process:false."
        ),
        "params": {
            "project": PROJECT_DESC,
            "grace": "Seconds to wait before force-killing the process tree (default 10).",
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": True,
                        "idempotentHint": True, "openWorldHint": False},
    },
    "agenthub_resume": {
        "title": "Resume (process-launching)",
        "description": (
            "State-changing. Re-opens paused/blocked/cancelled steps and starts "
            "a new dispatch run for the ready ones. UNCERTAIN steps are never "
            "replayed; reconcile them first with agenthub_reconcile. "
            "reopen_cancelled=true also reopens CANCELLED steps (default true). "
            "wait=false (default) returns {ok, run, handoffs, reopened, "
            "uncertain_not_replayed} immediately. On an already-completed "
            "project it starts a run with no ready steps; status stays "
            "running=false."
        ),
        "params": {
            "project": PROJECT_DESC,
            "reopen_cancelled": "true also reopens CANCELLED steps. Default true.",
            "wait": "true blocks until the resumed run finishes. Default false.",
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": True},
    },
    "agenthub_reconcile": {
        "title": "Reconcile UNCERTAIN (writes state)",
        "description": (
            "State-changing. Records a human decision for an UNCERTAIN step so "
            "it can be resumed. by identifies the operator, reason is stored "
            "verbatim in the ledger. Does not execute anything. Returns "
            "{ok, step, reconciled} or {ok:false,error}."
        ),
        "params": {
            "project": PROJECT_DESC,
            "step_id": "Step to reconcile, e.g. STEP-02.",
            "by": "Operator identity recorded in the ledger (default 'local-user').",
            "reason": "Why the step should be treated as reconciled (required, stored verbatim).",
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": False, "openWorldHint": False},
    },
    "agenthub_summarize": {
        "title": "Delivery summary (read-only)",
        "description": (
            "Read-only. Aggregates completion, verified artifacts, telemetry "
            "(model_requests, local_launches, duration) and honest token "
            "status ('UNKNOWN' when the client did not report usage). Returns "
            "{ok, schema, project, counts, all_completed, failed[], uncertain[], "
            "artifacts_verified, artifacts_total, telemetry, agent_stats}. "
            "Side effects: none."
        ),
        "params": {"project": PROJECT_DESC},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_sessions": {
        "title": "Session index (read-only)",
        "description": (
            "Read-only. Returns the per-client resume index stored under "
            ".agenthub_personal/sessions: client, session_id, last_step, "
            "updated_at. Use it to hand a project back to the same client "
            "session. Side effects: none."
        ),
        "params": {"project": PROJECT_DESC},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_memory_handoff": {
        "title": "Worker handoff (read-only)",
        "description": (
            "Read-only. Builds the compact handoff contract for one step: task "
            "id, file references, memory summary, acceptance hints, bounded by "
            "max_chars. Returns {ok, schema, task_id, files[], memory, ...}. "
            "Side effects: none."
        ),
        "params": {
            "project": PROJECT_DESC,
            "step_id": "Step to build the handoff for.",
            "max_chars": "Bounded size of the handoff text (default 2400).",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_client_capabilities": {
        "title": "Clients and budgets (read-only)",
        "description": (
            "Read-only. Lists external worker adapters with capability "
            "declaration and health. include_models=true adds the model "
            "catalog and the verified/installed/auth state per client. "
            "IMPORTANT: 'available' does not mean authenticated or budgeted; "
            "online dispatch additionally requires the client policy enabled, "
            "a verified model, a subscription or budget reservation. Returns "
            "{schema, clients[], models?, policy}. No network calls."
        ),
        "params": {
            "include_models": "true also returns the model catalog and adapter extension status.",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_project_init": {
        "title": "Initialize project (WRITES FILES)",
        "description": (
            "State-changing AND file-writing. Initializes Controller state for "
            "a project. If 'project' points at an existing code repository it "
            "writes INTO that repository: .agenthub_personal/ (state.json, "
            "worker_policy.json, memory/, state/quota.sqlite3, events.jsonl), "
            ".agents/mcp_config.json, .mcp.json, inputs/goal.md, "
            "inputs/contract.md, results/, runs/. Those inputs/*.md files later "
            "make the S03 console import refuse with E_IMPORT_CONFLICT, so "
            "prefer initializing a copy under the data root, or import first. "
            "Also seeds a default 6-step Local plan. Omit 'project' to create "
            "<AGENTHUB_PROJECTS_ROOT or runtime/projects>/<goal-slug>. "
            "Returns {ok, already_initialized, project}. Never calls a model."
        ),
        "params": {
            "project": PROJECT_DESC + " When omitted, a directory is generated from the goal.",
            "goal": "Project goal; also written to inputs/goal.md.",
            "workspace": "Explicit workspace/state directory; overrides the generated path.",
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False,
                        "idempotentHint": True, "openWorldHint": False},
        "examples": [
            {"arguments": {"project": "<DATA_ROOT>/projects/demo",
                            "goal": "Add a discount-order regression test"},
             "description": "Safe: new directory under the data root"},
        ],
    },
    "agenthub_project_locate": {
        "title": "Locate project (read-only)",
        "description": (
            "Read-only. Case-insensitive substring match over the project list "
            "on display name, goal and the data-root-relative 'path'. "
            "Matching a full absolute path returns 0 because list rows store "
            "'projects/<name>' (known Issue #1). Returns {count, projects[]}. "
            "Side effects: none."
        ),
        "params": {
            "query": "Name fragment, goal keyword, or 'projects/<name>' - not an absolute path.",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_get_status_batch": {
        "title": "Batch status (read-only)",
        "description": (
            "Read-only. Returns compact status for several projects at once: "
            "{projects:[{project, ok, running, counts}], total}. Missing "
            "projects are reported per entry instead of failing the whole "
            "call. Side effects: none."
        ),
        "params": {
            "projects": "List of project paths (absolute paths recommended).",
            "brief": "true trims each entry to counts/running. Default true.",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_read_memory": {
        "title": "Project memory (read-only)",
        "description": (
            "Read-only. Reads bounded project memory records via the MemoryHook. "
            "query is a substring filter over record text; limit caps the "
            "number of records. Returns {ok, records[], total}. Empty match "
            "returns records: []. Side effects: none."
        ),
        "params": {
            "project": PROJECT_DESC,
            "query": "Substring filter (e.g. 'goal' or a step id). Empty = most recent.",
            "limit": "Maximum records to return (default 20).",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "agenthub_get_execution_evidence": {
        "title": "Execution evidence (read-only)",
        "description": (
            "Read-only. Reads the bounded evidence record for one step attempt: "
            "state, outcome fact, launch fact, artifact hashes, and optional "
            "stdout/stderr tails (max_chars). attempt is 1-based: the first "
            "attempt is attempt=1 (attempt=0 returns 'not found'). kind is one "
            "of summary|stdout|stderr|codex_message. Full logs "
            "are never returned by default. Returns {ok, ...} or "
            "{ok:false,error:'execution evidence not found'}. Side effects: none."
        ),
        "params": {
            "project": PROJECT_DESC,
            "step_id": "Step id as stored in state.json, e.g. STEP-04.",
            "attempt": "1-based attempt number (1 = first attempt). Required.",
            "kind": "summary|stdout|stderr|codex_message. Default summary.",
            "max_chars": "Bound for log/message previews (default 800).",
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "examples": [
            {"arguments": {"project": "<DATA_ROOT>/projects/demo",
                            "step_id": "STEP-04", "attempt": 1, "kind": "summary"},
             "description": "Read the first Local verification attempt"},
        ],
    },
}


def apply(definitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge descriptions/annotations into existing tool definitions."""
    out: list[dict[str, Any]] = []
    for definition in definitions:
        name = definition.get("name")
        meta = TOOLS.get(name)
        if not meta:
            out.append(definition)
            continue
        tool = dict(definition)
        tool["title"] = meta["title"]
        tool["description"] = meta["description"]
        annotations = dict(meta.get("annotations") or {})
        if annotations:
            tool["annotations"] = annotations
        schema = dict(tool.get("inputSchema") or {})
        properties = dict(schema.get("properties") or {})
        for key, text in (meta.get("params") or {}).items():
            prop = dict(properties.get(key) or {})
            prop["description"] = text
            properties[key] = prop
        if properties:
            schema["properties"] = properties
        tool["inputSchema"] = schema
        if meta.get("examples"):
            tool["examples"] = meta["examples"]
        out.append(tool)
    return out


__all__ = ["apply", "TOOLS"]

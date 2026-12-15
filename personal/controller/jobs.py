"""Controller MCP adapter. Only the trusted host chooses scope and execution mode."""
import os
from contextlib import closing
from pathlib import Path

PREFIX = "agenthub_job_"
OPS = {
    "submit": "Reserve an approved deterministic N02 task exactly once.",
    "status": "Read the durable task and attempt status.",
    "collect": "Return the verified export and artifact references.",
    "verify": "Recheck export bytes against the N02 ledger.",
    "cancel": "Cancel queued work or record a running cancellation request.",
    "reconcile": "Inspect uncertain work and fence an expired Engine lease without replay.",
}


def definitions():
    result = []
    for op, description in OPS.items():
        key = "task_id" if op == "submit" else "job_id"
        result.append({"name": PREFIX + op, "description": description,
                       "inputSchema": {"type": "object", "required": [key],
                                       "properties": {key: {"type": "string"}},
                                       "additionalProperties": False}})
    return result


def call(name, args):
    from agenthub_workers.ids import require_id
    from src.n02 import config, store
    from agenthub_orchestration.jobs import Runtime

    op = name[len(PREFIX):]
    key = "task_id" if op == "submit" else "job_id"
    mode = os.environ.get("AGENTHUB_JOB_MODE")
    path = Path(os.environ.get("AGENTHUB_N02_CONFIG", ""))
    if mode not in ("local", "queued") or not path.is_absolute():
        return {"ok": False, "code": "HOST_DISABLED"}
    if op not in OPS or set(args) != {key}:
        return {"ok": False, "code": "INPUT_INVALID"}
    require_id(args[key], key)
    cfg = config.load(path)
    if not cfg.ledger.is_file():
        return {"ok": False, "code": "NO_LEDGER"}
    with closing(store.TaskStore(cfg.ledger, read_only=op in ("status", "collect", "verify"))) as db:
        runtime = Runtime(cfg, db, os.environ.get("AGENTHUB_JOB_CALLER", ""))
        if op == "submit":
            return runtime.submit(args[key], inline=mode == "local")
        return runtime.operation(op, args[key])

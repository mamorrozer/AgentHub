"""Controller MCP adapter. Only the trusted host chooses scope and execution mode.

The implementation lives in :mod:`agenthub_orchestration.mcp_jobs` so the
Controller (``agenthub_job_*``) and Worker (``ah_job_*``) entries share one
semantic surface.  This module keeps the historical prefix and the legacy
deterministic N02 ``task_id`` submit path.
"""
from agenthub_orchestration import mcp_jobs

PREFIX = "agenthub_job_"
OPS = {op: mcp_jobs._DESCRIPTIONS[op] for op in mcp_jobs.OPS}


def definitions():
    return mcp_jobs.definitions(PREFIX, include_legacy=True)


def call(name, args):
    return mcp_jobs.call(name, args, prefix=PREFIX,
                         default_role="LEADER", allow_legacy=True)

"""Trusted fixed L0 software pilot handler; dispatched by the existing PlanRunner.

This is a correctness check, not an OS sandbox or an independent Agent review.
Only the bundled synthetic project is suitable before OS isolation is verified.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from plan_handlers import HandlerFailure, sha256_file, write_json


def software_project_check(plan, step, artifact_dir):
    # Input hashes establish identity, not trust. Running the supplied tests
    # would execute project code as the Leader on the host. No verified OS
    # sandbox backend exists, so even the synthetic pilot must fail closed.
    raise HandlerFailure("OS_ISOLATION_UNAVAILABLE",
                         "project-supplied Python execution requires verified OS isolation")

def register():
    """Register one bundled handler, never import names from project configuration."""
    import plan_model
    from plan_handlers import LOCAL_HANDLER_FUNCTIONS
    if "software_project_check" not in plan_model.LOCAL_HANDLERS:
        plan_model.LOCAL_HANDLERS += ("software_project_check",)
    if "software_project_check/v1" not in plan_model.LOCAL_OUTPUT_SCHEMAS:
        plan_model.LOCAL_OUTPUT_SCHEMAS += ("software_project_check/v1",)
    LOCAL_HANDLER_FUNCTIONS["software_project_check"] = software_project_check

# -*- coding: utf-8 -*-
"""Shared state-serialization patch for every N02/N04 entry point.

N04 originally installed this fix privately in ``n04_workflows.runtime``.  N02
then created a second path (its workflow adapter) which could have installed a
different variant.  N04.1 moves the fix here so both entries call exactly the
same function:

* ``core.save_state``              — cross-process lock + atomic replace;
* ``core.append_event``            — append under the same lock;
* ``core._apply_result``           — read-modify-write under the same lock;
* ``ControllerBudget.try_reserve`` — the initial read is moved under the lock
  (L04's ``mutate_state`` already locks the write, but the pre-read did not).

No scheduler, queue, ledger or budget semantics change.  The patch is
idempotent and marks the patched objects with ``_n041_runtime_patch``.
"""
from __future__ import annotations

PATCH_VERSION = "n041.runtime-patch/1"

_STATE = {"installed": False, "facts": None}


def install() -> dict:
    if _STATE["installed"]:
        return dict(_STATE["facts"])

    try:
        from l04_collab import budget, state  # noqa: WPS433
        from personal import core  # noqa: WPS433
    except Exception as exc:  # noqa: BLE001 - entry point must bootstrap first
        raise RuntimeError(
            "runtime patch requires the AgentHub tree on sys.path; call "
            "n04_workflows.runtime.bootstrap() first: %s" % exc)

    patched = []

    # L04's helper replaces core.write_json with an atomic replace.  It is safe
    # to call repeatedly; the function itself is idempotent.
    if state.harden_core_writes():
        patched.append("core.write_json=atomic")

    if not getattr(core, "_n041_save_state", False):
        original_save = core.save_state

        def save_state(project, doc, _original=original_save):
            with state.state_lock(project):
                return _original(project, doc)

        core.save_state = save_state
        core._n041_save_state = True
        patched.append("core.save_state=locked+atomic")

    if not getattr(core, "_n041_append_event", False):
        original_append = core.append_event

        def append_event(project, event, _original=original_append):
            with state.state_lock(project):
                return _original(project, event)

        core.append_event = append_event
        core._n041_append_event = True
        patched.append("core.append_event=locked")

    if hasattr(core, "_apply_result") and not getattr(core, "_n041_apply_result", False):
        original_apply = core._apply_result

        def apply_result(project, step, result, reserved, _original=original_apply):
            # Keep one lock order everywhere: core._LOCK (in-process RLock)
            # first, the cross-process file lock second.  _apply_result itself
            # takes core._LOCK and save_state takes the file lock; taking the
            # file lock outside core._LOCK would invert that order and deadlock
            # a parallel DAG worker against the scheduler.
            with core._LOCK:
                with state.state_lock(project):
                    return _original(project, step, result, reserved)

        core._apply_result = apply_result
        core._n041_apply_result = True
        patched.append("core._apply_result=locked")

    if not getattr(budget.ControllerBudget, "_n041_serialised", False):
        original_try = budget.ControllerBudget.try_reserve

        def try_reserve(self, step_id, **kwargs):
            with state.state_lock(self.project):
                return original_try(self, step_id, **kwargs)

        budget.ControllerBudget.try_reserve = try_reserve
        budget.ControllerBudget._n041_serialised = True
        patched.append("ControllerBudget.try_reserve=locked-read")

    _STATE["facts"] = {
        "schema": PATCH_VERSION,
        "installed": True,
        "patches": patched,
        "lock": "l04_collab.state.state_lock",
        "scope": "N02 workflow + N04 direct CLI + in-process Controller entries",
    }
    _STATE["installed"] = True
    return dict(_STATE["facts"])


def facts() -> dict:
    if _STATE["installed"]:
        return dict(_STATE["facts"])
    return {"schema": PATCH_VERSION, "installed": False, "patches": []}

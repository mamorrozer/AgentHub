"""L0/L1/L2/L3 model routing with hard safety and budget gates.

Invariants:
  * deterministic tasks -> L0, no model is launched;
  * L1 prefers the low-cost Doubao profile;
  * if the preferred model is unavailable -> NEEDS_ROUTE_DECISION, NEVER an
    automatic escalation to L3;
  * P0/P1 and sensitive categories -> L3 with mandatory human approval;
  * requires_gui -> WorkBuddy GUI adapter (MANUAL_REQUIRED);
  * explicit model preference is honoured but safety/budget checks still apply.
"""

from __future__ import annotations

from adapters.doubao_cli import DoubaoAdapter
from adapters.opencode_cli import OpenCodeAdapter
from adapters.workbuddy_gui import WorkBuddyGuiAdapter
from config import (
    get_profile,
    load_models,
    load_routes,
    resolve_agent_id,
)
from policy import normalize_budget

L0_ADAPTER = "local-deterministic"
L3_ADAPTER = "manual"


class Router:
    def __init__(self, models_cfg=None, routes_cfg=None, adapters=None):
        self.models = models_cfg or load_models()
        self.routes = routes_cfg or load_routes()
        self.adapters = adapters or {
            "doubao-cli": DoubaoAdapter(),
            "opencode-cli": OpenCodeAdapter(),
            "workbuddy-gui": WorkBuddyGuiAdapter(),
        }
        self.rules = self.routes.get("rules", {})
        self.profile_for_level = self.routes.get("route_to_profile", {})

    def _decision(self, *, route_level, adapter_id, profile=None, profile_name=None,
                  decision="ROUTE", launch_model=False, requires_human_approval=False,
                  status="UNKNOWN", reason="", agent_id=None, budget=None,
                  execution_mode=None):
        return {
            "route_level": route_level,
            "adapter_id": adapter_id,
            "profile_name": profile_name,
            "model_id": profile.get("model_id") if profile else None,
            "agent_id": agent_id,
            "decision": decision,
            "launch_model": launch_model,
            "requires_human_approval": requires_human_approval,
            "capability_status": status,
            "reason": reason,
            "budget": budget,
            "execution_mode": execution_mode,
        }

    def _is_l3(self, task):
        flags = self.rules.get("l3_flags", [])
        risks = set(self.rules.get("l3_risk_levels", ["P0", "P1"]))
        explicit = str(task.get("route_level", "")).upper() == "L3"
        risk_hit = str(task.get("risk_level", "")).upper() in risks
        flag_hit = any(bool(task.get(flag)) for flag in flags)
        # 'requirement_conflict' may also arrive as a truthy task_type marker.
        type_hit = str(task.get("task_type", "")) == "requirement_conflict"
        return explicit or risk_hit or flag_hit or type_hit

    def _profile_for_preference(self, preference):
        if not preference:
            return None
        profiles = self.models.get("profiles", {})
        if preference in profiles:
            return preference
        # Accept explicit model_id lookups only when unique and verified.
        matches = [
            name for name, prof in profiles.items()
            if prof.get("model_id") == preference and prof.get("enabled")
        ]
        return matches[0] if len(matches) == 1 else None

    def route(self, task):
        """Return a route decision dict. Raises BudgetError/IdentityError on bad input."""
        budget = normalize_budget(task.get("budget"))

        # 1) GUI tasks always go to the GUI adapter, never through an API fake.
        if task.get("requires_gui"):
            profile_name = self.profile_for_level.get("GUI", "workbuddy-gui")
            profile = get_profile(self.models, profile_name)
            agent_id = resolve_agent_id(task, profile)
            return self._decision(
                route_level="L3" if self._is_l3(task) else str(task.get("route_level") or "L1").upper(),
                adapter_id=profile["adapter"],
                profile=profile,
                profile_name=profile_name,
                decision="ROUTE",
                launch_model=False,
                requires_human_approval=True,
                status="MANUAL_REQUIRED",
                reason="requires_gui -> WorkBuddy GUI (manual, no programmatic API)",
                agent_id=agent_id,
                budget=budget,
            )

        # 2) L3 safety gate takes priority over any model preference.
        if self._is_l3(task):
            profile_name = self._profile_for_preference(task.get("model_preference"))
            if profile_name is None:
                profile_name = self.profile_for_level.get("L3", "codex-manual")
            profile = get_profile(self.models, profile_name)
            agent_id = resolve_agent_id(task, profile)
            return self._decision(
                route_level="L3",
                adapter_id=profile["adapter"],
                profile=profile,
                profile_name=profile_name,
                decision="ROUTE",
                launch_model=False,
                requires_human_approval=True,
                status="MANUAL_REQUIRED",
                reason="P0/P1 or sensitive category -> L3, manual approval mandatory",
                agent_id=agent_id,
                budget=budget,
            )

        # 3) Deterministic tasks -> L0, no model process started.
        deterministic = set(self.rules.get("deterministic_types", []))
        if str(task.get("task_type", "")) in deterministic:
            return self._decision(
                route_level="L0",
                adapter_id=L0_ADAPTER,
                decision="ROUTE",
                launch_model=False,
                requires_human_approval=False,
                status="READY",
                reason="deterministic task handled locally; no model launch",
                agent_id=task.get("agent_id"),
                budget=budget,
            )

        # 4) Explicit preference (still subject to the safety gates above).
        preferred = self._profile_for_preference(task.get("model_preference"))

        # 5) L1 selection: low-cost Doubao; never auto-fall back to L3.
        l1_types = set(self.rules.get("l1_types", []))
        is_l1 = (
            preferred is not None and self.models["profiles"][preferred].get("route_level") == "L1"
        ) or str(task.get("route_level", "")).upper() == "L1" or str(task.get("task_type", "")) in l1_types
        if is_l1:
            profile_name = preferred or self.profile_for_level.get("L1", "doubao-low")
            profile = get_profile(self.models, profile_name)
            agent_id = resolve_agent_id(task, profile)
            doubao = self.adapters.get("doubao-cli")
            readiness = {"status": "BLOCKED"}
            if doubao is not None:
                if hasattr(doubao, "readiness_for"):
                    readiness = doubao.readiness_for(task, budget=budget)
                else:
                    readiness = {"status": doubao.capability_status}
            blocked = (
                doubao is None
                or readiness.get("status") == "BLOCKED"
                or not profile.get("enabled", False)
            )
            if blocked:
                return self._decision(
                    route_level="L1",
                    adapter_id=profile["adapter"],
                    profile=profile,
                    profile_name=profile_name,
                    decision="NEEDS_ROUTE_DECISION",
                    launch_model=False,
                    status="BLOCKED",
                    reason="L1 Doubao gate BLOCKED (mode readiness / canary / profile); "
                           "no automatic fallback to L3",
                    agent_id=agent_id,
                    budget=budget,
                    execution_mode=readiness.get("execution_mode"),
                )
            return self._decision(
                route_level="L1",
                adapter_id=profile["adapter"],
                profile=profile,
                profile_name=profile_name,
                decision="ROUTE",
                launch_model=False,
                requires_human_approval=False,
                status=readiness.get("status"),
                reason="L1 low-cost Doubao selected (%s)"
                       % (readiness.get("execution_mode") or "NATIVE_MCP_WORKER"),
                agent_id=agent_id,
                budget=budget,
                execution_mode=readiness.get("execution_mode"),
            )

        # 6) L2 selection: OpenCode; unavailable -> NEEDS_ROUTE_DECISION (no L3 fallback).
        l2_types = set(self.rules.get("l2_types", []))
        is_l2 = (
            preferred is not None and self.models["profiles"][preferred].get("route_level") == "L2"
        ) or str(task.get("route_level", "")).upper() == "L2" or str(task.get("task_type", "")) in l2_types
        if is_l2:
            profile_name = preferred or self.profile_for_level.get("L2", "opencode-available")
            profile = get_profile(self.models, profile_name)
            agent_id = resolve_agent_id(task, profile)
            opencode = self.adapters.get("opencode-cli")
            unavailable = (
                opencode is None
                or opencode.capability_status in ("UNKNOWN", "BLOCKED", "MANUAL_REQUIRED")
                or not profile.get("enabled", False)
            )
            if unavailable:
                return self._decision(
                    route_level="L2",
                    adapter_id=profile["adapter"],
                    profile=profile,
                profile_name=profile_name,
                    decision="NEEDS_ROUTE_DECISION",
                    launch_model=False,
                    status="UNKNOWN",
                    reason="L2 OpenCode availability UNKNOWN / disabled; "
                           "no automatic fallback to L3",
                    agent_id=agent_id,
                    budget=budget,
                )
            return self._decision(
                route_level="L2",
                adapter_id=profile["adapter"],
                profile=profile,
                profile_name=profile_name,
                decision="ROUTE",
                launch_model=False,
                status=opencode.capability_status,
                reason="L2 OpenCode selected",
                agent_id=agent_id,
                budget=budget,
            )

        # 7) Unknown task shape -> request an explicit decision rather than guessing.
        return self._decision(
            route_level=str(task.get("route_level") or "UNKNOWN").upper(),
            adapter_id="unresolved",
            decision="NEEDS_ROUTE_DECISION",
            launch_model=False,
            status="UNKNOWN",
            reason="no routing rule matched; explicit route decision required",
            agent_id=task.get("agent_id"),
            budget=budget,
        )

# -*- coding: utf-8 -*-
"""Unit tests for R17-A02 Agent Runtime <-> Model Service resource binding."""
from __future__ import annotations

import copy
import unittest
from pathlib import Path

from agenthub_ext import registry as ext_registry
from agenthub_model_router import policy as policy_mod
from agenthub_model_router import resource_binding as rb

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-12-15T00:00:00Z"


def _verified_service(**overrides):
    base = {
        "channel_id": "doubao-cli",
        "model_id": "seed-lite-7b",
        "client_id": "doubao",
        "execution_agent": "doubao",
        "channel_kind": "CLI",
        "capabilities": ["text", "code"],
        "auth": {"state": "VERIFIED"},
        "quota": {
            "source": "FREE_TIER",
            "sharing": "INDEPENDENT",
            "remaining": 100,
            "limit": 100,
            "unit": "requests",
        },
        "price": {"model": "ZERO_WEIGHT", "verified": True},
        "execution": {
            "verified": True,
            "auto_executable": True,
            "scope": "HOST_BROKER_E2E",
            "evidence": ["evidence/doubao/run1/stdout.json"],
        },
        "availability": "AVAILABLE",
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merged = dict(base[key])
            merged.update(value)
            base[key] = merged
        else:
            base[key] = value
    return base


def _verified_clients():
    return {
        "clients": {
            "doubao-cli": {
                "adapter_kind": "doubao-cli",
                "execution_form": "agent_runtime",
                "supports_agent_file_edit": True,
                "enabled": True,
                "real_mode": True,
                "real_preflight_approved": True,
                "model": "seed-lite-7b",
                "real_status": "VERIFIED_REAL_REQUEST",
            },
            "codex": {
                "adapter_kind": "codex",
                "execution_form": "agent_runtime",
                "supports_agent_file_edit": True,
                "enabled": True,
                "real_mode": False,
                "real_preflight_approved": False,
                "model": "gpt-6.1-sol",
                "real_status": "NOT_RUN",
            },
            "antigravity-cli": {
                "adapter_kind": "antigravity-cli",
                "execution_form": "agent_runtime",
                "supports_agent_file_edit": True,
                "enabled": False,
                "real_mode": False,
                "real_preflight_approved": False,
                "model": "gemini-4-hydrogen-medium",
                "real_status": "NOT_RUN",
            },
            "workbuddy-acp": {
                "adapter_kind": "workbuddy-acp",
                "enabled": False,
                "real_mode": False,
                "real_status": "NOT_PROVEN",
                "handoff": "workbuddy-manual",
            },
            "workbuddy-manual": {
                "adapter_kind": "workbuddy-manual",
                "enabled": True,
                "real_mode": False,
                "real_status": "MANUAL_HANDOFF",
                "handoff": "operator-receipt",
            },
        }
    }


def _verified_quota_policy():
    return {
        "model_catalog": {
            "doubao": ["seed-lite-7b", "client-default"],
            "codex": ["gpt-6.1-sol", "client-default"],
            "antigravity-cli": ["gemini-4-hydrogen-medium"],
            "workbuddy": ["wb-model"],
        },
        "budgets": {
            "doubao": {"execute": 5, "plan": 5, "review": 5},
            "codex": {"execute": 0, "plan": 0, "review": 0},
            "antigravity-cli": {"execute": 0, "plan": 0, "review": 0},
            "workbuddy": {"execute": 0, "plan": 0, "review": 0},
        },
    }


def _registry_matrix(*, doubao_logged_in=True, workbuddy_installed=True):
    discovery = {
        "generated_at": NOW,
        "clients": {
            "codex": {
                "installed": True,
                "auth": {"status": "LOGGED_IN"},
                "models": ["gpt-6.1-sol"],
            },
            "workbuddy": {
                "installed": workbuddy_installed,
                "headless": False,
                "models": [],
            },
            "doubao": {
                "installed": True,
                "auth": {"status": "LOGGED_IN" if doubao_logged_in else "NOT_LOGGED_IN"},
                "models": ["seed-lite-7b"],
            },
        },
    }
    return ext_registry.build(discovery=discovery)


class ResourceBindingTests(unittest.TestCase):
    def test_normal_verified_binding_and_task45_export(self):
        matrix = _registry_matrix(doubao_logged_in=True)
        for reg in (matrix, ext_registry.to_task45(matrix)):
            res = rb.build_bindings(
                catalog=[_verified_service()],
                registry=reg,
                clients=_verified_clients(),
                quota_policy=_verified_quota_policy(),
                now=NOW,
            )
            self.assertEqual(res["schema"], rb.SCHEMA)
            self.assertEqual(len(res["bindings"]), 1)
            self.assertEqual(res["invalid"], [])
            b = res["bindings"][0]
            self.assertEqual(b["model_service"]["service_id"], "doubao-cli/seed-lite-7b")
            self.assertEqual(b["agent_runtime"]["client_id"], "doubao")
            self.assertEqual(b["agent_runtime"]["adapter_id"], "doubao-cli")
            for level in rb.LEVELS:
                self.assertEqual(b["levels"][level]["state"], rb.YES, level)
                self.assertTrue(b["levels"][level]["ok"], level)
            self.assertEqual(b["reasons"], [])
            exp = rb.explain(res, "doubao-cli/seed-lite-7b")
            self.assertTrue(exp["found"])
            self.assertEqual(exp["state"], rb.YES)

    def test_unknown_client_fails_closed_as_unknown(self):
        svc = _verified_service(client_id="ghost-client", channel_id="ghost-client")
        res = rb.build_bindings(
            catalog=[svc],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b = res["bindings"][0]
        self.assertEqual(b["levels"]["discoverable"]["state"], rb.UNKNOWN)
        self.assertIn("RUNTIME_UNKNOWN", b["levels"]["discoverable"]["reasons"])
        self.assertEqual(b["levels"]["selectable"]["state"], rb.UNKNOWN)
        self.assertIn("ADAPTER_MISSING", b["levels"]["selectable"]["reasons"])
        self.assertIn("CLIENT_MODEL_LIST_MISSING", b["levels"]["selectable"]["reasons"])
        self.assertEqual(b["levels"]["executable"]["state"], rb.UNKNOWN)
        self.assertIn("BUDGET_UNKNOWN", b["levels"]["executable"]["reasons"])
        self.assertIn("REGISTRY_RECORD_MISSING", b["levels"]["executable"]["reasons"])
        self.assertEqual(b["levels"]["execution_verified"]["state"], rb.UNKNOWN)

    def test_unknown_channel_fails_closed_as_unknown(self):
        svc = _verified_service(client_id="doubao", channel_id="mystery-proxy")
        res = rb.build_bindings(
            catalog=[svc],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b = res["bindings"][0]
        self.assertEqual(b["levels"]["discoverable"]["state"], rb.UNKNOWN)
        self.assertIn("CHANNEL_UNKNOWN", b["levels"]["discoverable"]["reasons"])
        self.assertEqual(b["levels"]["selectable"]["state"], rb.UNKNOWN)
        self.assertEqual(b["levels"]["executable"]["state"], rb.UNKNOWN)
        self.assertEqual(b["levels"]["execution_verified"]["state"], rb.UNKNOWN)

    def test_channel_client_conflict_fails_closed_as_no(self):
        # 1. Single service declaring another client's channel
        svc_cross = _verified_service(client_id="doubao", channel_id="antigravity-cli")
        res_cross = rb.build_bindings(
            catalog=[svc_cross],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b = res_cross["bindings"][0]
        self.assertEqual(b["levels"]["discoverable"]["state"], rb.NO)
        self.assertIn("CHANNEL_CLIENT_CONFLICT", b["levels"]["discoverable"]["reasons"])

        # 2. Two services sharing the same channel_id with different client_ids
        s1 = _verified_service(client_id="doubao", channel_id="shared-ch", model_id="m1")
        s2 = _verified_service(client_id="codex", channel_id="shared-ch", model_id="m2")
        res_dup = rb.build_bindings(
            catalog=[s1, s2],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        for item in res_dup["bindings"]:
            self.assertEqual(item["levels"]["discoverable"]["state"], rb.NO)
            self.assertIn("CHANNEL_CLIENT_CONFLICT", item["levels"]["discoverable"]["reasons"])
            self.assertEqual(item["levels"]["executable"]["state"], rb.NO)

    def test_duplicate_service_id_and_adapter_ambiguity_and_explain(self):
        # Duplicate service_id
        s1 = _verified_service()
        s2 = _verified_service()
        res_dup = rb.build_bindings(
            catalog=[s1, s2],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        self.assertEqual(len(res_dup["bindings"]), 2)
        self.assertEqual(
            [b["binding_key"] for b in res_dup["bindings"]],
            ["doubao-cli/seed-lite-7b#0", "doubao-cli/seed-lite-7b#1"],
        )
        for b in res_dup["bindings"]:
            self.assertEqual(b["levels"]["discoverable"]["state"], rb.NO)
            self.assertIn("DUPLICATE_SERVICE_ID", b["levels"]["discoverable"]["reasons"])
            self.assertEqual(b["levels"]["executable"]["state"], rb.NO)

        # Ambiguous adapters for the same client + model
        clients = _verified_clients()
        clients["clients"]["doubao-cli-b"] = dict(clients["clients"]["doubao-cli"])
        res_amb = rb.build_bindings(
            catalog=[_verified_service()],
            registry=_registry_matrix(),
            clients=clients,
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b_amb = res_amb["bindings"][0]
        self.assertEqual(b_amb["levels"]["discoverable"]["state"], rb.YES)
        self.assertEqual(b_amb["levels"]["selectable"]["state"], rb.NO)
        self.assertIn("ADAPTER_AMBIGUOUS", b_amb["levels"]["selectable"]["reasons"])
        self.assertEqual(b_amb["levels"]["executable"]["state"], rb.NO)

        # Duplicate registry records for the same client
        dup_reg = [
            {"client_id": "doubao", "plane": "code_execution", "availability": "AVAILABLE"},
            {"client_id": "doubao", "plane": "code_execution", "availability": "AVAILABLE"},
        ]
        res_reg_dup = rb.build_bindings(
            catalog=[_verified_service()],
            registry=dup_reg,
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        self.assertEqual(res_reg_dup["bindings"][0]["levels"]["discoverable"]["state"], rb.NO)
        self.assertIn("REGISTRY_CLIENT_DUPLICATE", res_reg_dup["bindings"][0]["reasons"])

        # explain() unknown model and ambiguous model across channels
        m1 = _verified_service(client_id="doubao", channel_id="doubao-cli", model_id="shared-m")
        m2 = _verified_service(client_id="codex", channel_id="codex-cli", model_id="shared-m")
        res_multi = rb.build_bindings(
            catalog=[m1, m2],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        exp_amb = rb.explain(res_multi, "shared-m")
        self.assertFalse(exp_amb["found"])
        self.assertEqual(exp_amb["state"], rb.UNKNOWN)
        self.assertIn("MODEL_AMBIGUOUS", exp_amb["reasons"])
        exp_unk = rb.explain(res_multi, "does-not-exist")
        self.assertFalse(exp_unk["found"])
        self.assertEqual(exp_unk["state"], rb.UNKNOWN)
        self.assertIn("MODEL_UNKNOWN", exp_unk["reasons"])

    def test_unverified_execution_distinguishes_four_levels(self):
        # Discoverable=YES, Selectable=YES, Executable=YES, ExecutionVerified=UNKNOWN
        svc = _verified_service(execution={"verified": False, "auto_executable": True, "scope": "NOT_RUN"})
        res = rb.build_bindings(
            catalog=[svc],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b = res["bindings"][0]
        self.assertEqual(b["levels"]["discoverable"]["state"], rb.YES)
        self.assertEqual(b["levels"]["selectable"]["state"], rb.YES)
        self.assertEqual(b["levels"]["executable"]["state"], rb.YES)
        self.assertEqual(b["levels"]["execution_verified"]["state"], rb.UNKNOWN)
        self.assertIn("EXECUTION_NOT_VERIFIED", b["levels"]["execution_verified"]["reasons"])

        # Runtime side also unverified
        clients = _verified_clients()
        clients["clients"]["doubao-cli"]["real_status"] = "NOT_RUN"
        reg = [{"client_id": "doubao", "plane": "code_execution",
                "availability": "AVAILABLE", "verified": {"execute": False}}]
        res2 = rb.build_bindings(
            catalog=[_verified_service()],
            registry=reg,
            clients=clients,
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b2 = res2["bindings"][0]
        self.assertEqual(b2["levels"]["executable"]["state"], rb.YES)
        self.assertEqual(b2["levels"]["execution_verified"]["state"], rb.UNKNOWN)
        self.assertIn("RUNTIME_EXECUTION_NOT_VERIFIED", b2["levels"]["execution_verified"]["reasons"])

    def test_unknown_and_exhausted_quota_fail_closed(self):
        # Unknown quota -> discoverable=YES, selectable=YES, executable=UNKNOWN
        svc_unk = _verified_service(quota={"source": "UNKNOWN", "remaining": None, "limit": None})
        res_unk = rb.build_bindings(
            catalog=[svc_unk],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b_unk = res_unk["bindings"][0]
        self.assertEqual(b_unk["levels"]["discoverable"]["state"], rb.YES)
        self.assertEqual(b_unk["levels"]["selectable"]["state"], rb.YES)
        self.assertEqual(b_unk["levels"]["executable"]["state"], rb.UNKNOWN)
        self.assertIn("QUOTA_UNKNOWN", b_unk["levels"]["executable"]["reasons"])
        self.assertEqual(b_unk["levels"]["execution_verified"]["state"], rb.UNKNOWN)

        # Exhausted quota -> executable=NO
        svc_zero = _verified_service(quota={"source": "FREE_TIER", "remaining": 0, "limit": 100})
        res_zero = rb.build_bindings(
            catalog=[svc_zero],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        self.assertEqual(res_zero["bindings"][0]["levels"]["executable"]["state"], rb.NO)
        self.assertIn("QUOTA_EXHAUSTED", res_zero["bindings"][0]["reasons"])

        # Expired quota -> executable=NO
        svc_exp = _verified_service(quota={
            "source": "SUBSCRIPTION", "remaining": 50, "limit": 100,
            "expires_at": "2026-12-01T00:00:00Z",
        })
        res_exp = rb.build_bindings(
            catalog=[svc_exp],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        self.assertEqual(res_exp["bindings"][0]["levels"]["executable"]["state"], rb.NO)
        self.assertIn("QUOTA_EXPIRED", res_exp["bindings"][0]["reasons"])

    def test_workbuddy_cn_desktop_app_never_implies_cli_or_acp_executable(self):
        # Desktop app present, no proven CLI/ACP
        wb_registry = [
            {
                "client_id": "workbuddy",
                "plane": "code_execution",
                "availability": "MANUAL_REQUIRED",
                "verified": {"execute": False, "acp_handshake": False},
                "desktop_app_installed": True,
            },
            {
                "client_id": "workbuddy-cn",
                "plane": "code_execution",
                "availability": "UNKNOWN",
                "verified": {"execute": False, "acp_handshake": False},
                "desktop_app_installed": True,
            },
        ]
        runtimes = {r["runtime_id"]: r for r in rb.runtime_view(
            registry=wb_registry, clients=_verified_clients()
        )}
        self.assertEqual(runtimes["workbuddy"]["auto_execution"], "MANUAL_REQUIRED")
        self.assertEqual(runtimes["workbuddy-cn"]["auto_execution"], rb.UNKNOWN)
        self.assertEqual(runtimes["workbuddy-acp"]["auto_execution"], rb.NO)
        self.assertEqual(runtimes["workbuddy-manual"]["auto_execution"], "MANUAL_REQUIRED")

        svc_wb_cn = _verified_service(
            client_id="workbuddy-cn",
            channel_id="workbuddy-cn",
            model_id="wb-model",
            execution={"verified": False, "auto_executable": False},
        )
        res = rb.build_bindings(
            catalog=[svc_wb_cn],
            registry=wb_registry,
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        b = res["bindings"][0]
        self.assertNotEqual(b["levels"]["executable"]["state"], rb.YES)
        self.assertNotEqual(b["levels"]["execution_verified"]["state"], rb.YES)

    def test_model_cannot_be_agent_and_secrets_rejected(self):
        # Model ID used as client_id
        s1 = _verified_service(client_id="seed-lite-7b", channel_id="seed-lite-7b", model_id="seed-lite-7b")
        res = rb.build_bindings(
            catalog=[s1],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        self.assertEqual(res["bindings"][0]["levels"]["discoverable"]["state"], rb.NO)
        self.assertIn("MODEL_USED_AS_AGENT", res["bindings"][0]["reasons"])

        # Secret-bearing entry fails closed into invalid
        s_secret = _verified_service(api_key="sk-should-never-pass")
        res_sec = rb.build_bindings(
            catalog=[s_secret],
            registry=_registry_matrix(),
            clients=_verified_clients(),
            quota_policy=_verified_quota_policy(),
            now=NOW,
        )
        self.assertEqual(res_sec["bindings"], [])
        self.assertEqual(len(res_sec["invalid"]), 1)
        self.assertEqual(res_sec["invalid"][0]["reasons"], ["SERVICE_INVALID"])

    def test_bundled_repo_declarations_fail_closed_and_stable_order(self):
        inputs = rb.load_inputs(ROOT)
        snapshot = copy.deepcopy(inputs)
        pol = policy_mod.load(root=ROOT)

        res1 = rb.build_bindings(
            catalog=inputs["catalog"],
            registry=inputs["registry"],
            clients=inputs["clients"],
            quota_policy=inputs["quota_policy"],
            policy=pol,
            now=NOW,
        )
        # Reversed input order produces identical stable output
        reversed_services = list(reversed(inputs["catalog"]["services"]))
        res2 = rb.build_bindings(
            catalog=reversed_services,
            registry=inputs["registry"],
            clients=inputs["clients"],
            quota_policy=inputs["quota_policy"],
            policy=pol,
            now=NOW,
        )
        self.assertEqual(res1, res2)
        # Side-effect free: inputs were not mutated
        self.assertEqual(inputs, snapshot)

        by_id = {b["binding_key"]: b for b in res1["bindings"]}
        self.assertEqual(
            list(by_id.keys()),
            sorted(by_id.keys()),
        )
        self.assertEqual(len(by_id), 7)
        # R17-E02 adds DeepSeek and Doubao declarations. They stay blocked.
        for sid in ("deepseek-cli/deepseek-flash", "doubao-cli/seed-lite-7b"):
            b = by_id[sid]
            self.assertEqual(b["levels"]["discoverable"]["state"], rb.YES)
            self.assertEqual(b["levels"]["executable"]["state"], rb.NO)
        # None of the bundled services are executable or execution_verified
        self.assertEqual(res1["counts"]["executable"][rb.YES], 0)
        self.assertEqual(res1["counts"]["execution_verified"][rb.YES], 0)

        # Codex is explicit-only and blocked from execution
        codex_b = by_id["codex-cli/gpt-6.1-sol"]
        self.assertEqual(codex_b["levels"]["discoverable"]["state"], rb.YES)
        self.assertEqual(codex_b["levels"]["selectable"]["state"], rb.YES)
        self.assertIn("EXPLICIT_ONLY_CLIENT", codex_b["levels"]["selectable"]["reasons"])
        self.assertEqual(codex_b["levels"]["executable"]["state"], rb.NO)
        self.assertIn("BUDGET_ZERO", codex_b["reasons"])
        self.assertIn("QUOTA_UNKNOWN", codex_b["reasons"])
        self.assertIn("REGISTRY_RECORD_MISSING", codex_b["reasons"])

        # Antigravity unbound models stay UNKNOWN at selectable
        for sid in ("antigravity-cli/gemini-4-neon-high", "antigravity-cli/gemini-4-carbon-medium"):
            b = by_id[sid]
            self.assertEqual(b["levels"]["discoverable"]["state"], rb.YES)
            self.assertEqual(b["levels"]["selectable"]["state"], rb.UNKNOWN)
            self.assertIn("ADAPTER_MODEL_UNBOUND", b["levels"]["selectable"]["reasons"])

        # Antigravity bound-but-disabled models are NO at selectable
        for sid in ("antigravity-cli/gemini-4-hydrogen-medium", "antigravity-cli/gemini-4-neon-medium"):
            b = by_id[sid]
            self.assertEqual(b["levels"]["discoverable"]["state"], rb.YES)
            self.assertEqual(b["levels"]["selectable"]["state"], rb.NO)
            self.assertIn("ADAPTER_DISABLED", b["levels"]["selectable"]["reasons"])


if __name__ == "__main__":
    unittest.main()

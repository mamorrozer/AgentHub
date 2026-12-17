"""R17-A12 cross-layer acceptance suite (synthetic, offline, fail-closed).

Every executable case is bound to a logical contract in ``tests/a12/contracts.py``.
Cases whose contract is only planned for B01/B02/B03 are skipped with an explicit
``待接入`` marker and recorded as PENDING, never PASS.
"""

from __future__ import annotations

import json
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests.a12 import contracts, fakes, harness
from tests.a12.harness import A12CaseMixin, Isolation, case, evidence_dir, isolated_git_repo


def _worker_task(task: dict) -> dict:
    """Project an Agent Task Contract into the worker adapter task shape."""
    ident = task["identity"]
    payload = task["payload"]
    return {
        "task_id": ident["task_id"],
        "leader_task_id": ident["leader_task_id"],
        "plan_id": ident["plan_id"],
        "step_id": ident["step_id"],
        "run_id": ident["run_id"],
        "attempt_id": ident["attempt_id"],
        "client_id": ident["client_id"],
        "prompt": payload["prompt"],
        "inputs": list(payload.get("inputs") or []),
        "expected_artifacts": list(payload.get("expected_artifacts") or []),
        "budget": dict(task.get("budget") or {}),
    }


from tests.e05_harness import E05Case


class A12AcceptanceTests(A12CaseMixin, unittest.TestCase, E05Case):
    def setUp(self):
        case_dir = evidence_dir() / self.id().replace(".", "_")
        if self._testMethodName.startswith(("test_013_", "test_014_")):
            # Migrated N02 roots must be external even when evidence is in-tree.
            import tempfile
            external = self.enterContext(tempfile.TemporaryDirectory())
            case_dir = Path(external)
        self.isolation = self.enterContext(Isolation(case_dir))

    def _assert_no_model_execution(self, result: dict) -> None:
        self.assertIn(result["data"].get("model_request"), (None, "NONE"))
        self.assertEqual(result["usage"]["state"], "UNKNOWN")
        self.assertIsNone(result["usage"]["total_tokens"])
        self.assertFalse(result["verification"]["execution_verified"])

    def _ledger(self, name: str, max_launches: int):
        ledger_cls = contracts.require(self, "budget.ledger")
        root = self.isolation.data / name
        root.mkdir(parents=True, exist_ok=True)
        return ledger_cls(root, max_launches=max_launches)

    def _plane(self, *, registry=None, catalog=None, tasks=None, broker=None):
        plane_cls = contracts.require(self, "orchestration.plane")
        return plane_cls(
            agent_registry=fakes.FakeAgentRegistry(registry or []),
            model_catalog=fakes.FakeModelCatalog(catalog or []),
            task_center=fakes.FakeTaskCenter(tasks or []),
            launch_broker=broker or fakes.ScriptedBroker(),
        )

    def _router(self, plane):
        cls = contracts.require(self, "orchestration.router")
        return cls(plane)

    # ------------------------------------------------------------------ A12-001
    @case("A12-001", "同一任务经轻量/完整治理入口的授权判断一致",
          "orchestration.router + injectable SharedControlPlane ports")
    def test_001_layer_parity(self):
        router_cls = contracts.require(self, "orchestration.router")
        provider = fakes.SyntheticProvider()
        scenarios = [
            ("permission_unknown", {"permission_state": "UNKNOWN"},
             {}, {}, "BLOCKED", "PERMISSION_UNKNOWN"),
            ("permission_denied", {"permission_state": "DENIED"},
             {}, {}, "BLOCKED", "PERMISSION_DENIED"),
            ("identity_unknown", {"identity_state": "UNKNOWN"},
             {}, {}, "BLOCKED", "IDENTITY_UNKNOWN"),
            ("quota_unknown", {"quota_state": "UNKNOWN"},
             {}, {}, "BLOCKED", "QUOTA_UNKNOWN"),
            ("model_unknown", {}, [fakes.agent_record("codex")],
             [], "BLOCKED", "MODEL_UNKNOWN"),
            ("catalog_auth_unverified", {}, [fakes.agent_record("codex")],
             [fakes.catalog_record("codex", "gpt-6.1-sol", auth_state="UNVERIFIED")],
             "BLOCKED", "PERMISSION_UNKNOWN"),
            ("workbuddy_cn_manual", {},
             [fakes.agent_record("workbuddy", availability="MANUAL_REQUIRED",
                                 blockers=["WORKBUDDY_CN_UNVERIFIED"])],
             [fakes.catalog_record("workbuddy", "workbuddy-cn")],
             "MANUAL_REQUIRED", "MANUAL_ONLY"),
            ("admitted_codex", {},
             [fakes.agent_record("codex")],
             [fakes.catalog_record("codex", "gpt-6.1-sol")],
             "PREPARED", "OK"),
        ]
        observed = []
        for name, authority_overrides, registry, catalog, expected_status, expected_code in scenarios:
            with self.subTest(scenario=name):
                decisions = {}
                for layer in ("LIGHTWEIGHT_INVOKE", "FULL_GOVERNANCE"):
                    task = fakes.make_task(layer=layer, operation="prepare", **authority_overrides)
                    if name == "workbuddy_cn_manual":
                        task["target"]["client_id"] = "workbuddy"
                        task["identity"]["client_id"] = "workbuddy"
                        task["target"]["model_id"] = "workbuddy-cn"
                    plane = self._plane(registry=registry, catalog=catalog)
                    decisions[layer] = router_cls(plane).evaluate(task)

                def normalize(result):
                    return (result.get("status"), result.get("reason_code"),
                            (result.get("data") or {}).get("model_request"),
                            result.get("replay_allowed"), result.get("reconcile_required"))

                lightweight = normalize(decisions["LIGHTWEIGHT_INVOKE"])
                governance = normalize(decisions["FULL_GOVERNANCE"])
                self.assertEqual(lightweight, governance)
                self.assertEqual(lightweight[0], expected_status)
                self.assertEqual(lightweight[1], expected_code)
                # Contract-level rejections do not emit a model_request field;
                # gates that reach the control plane must explicitly emit NONE.
                self.assertIn(lightweight[2], (None, "NONE"))
                self.assertFalse(bool(lightweight[3]))
                self.assertFalse(lightweight[4])
                observed.append({"scenario": name, "normalized": lightweight})

        self.assertTrue(provider.zero_calls())
        self.a12_detail({"scenarios": observed, "provider_calls": len(provider.calls)})

    # ------------------------------------------------------------------ A12-002
    @case("A12-002", "Local-first 零模型调用",
          "tools.engineering_ops.fastpath.decide + OrchestrationRouter")
    def test_002_local_first_zero_model_calls(self):
        decide = contracts.require(self, "routing.fastpath_decide")
        task_cls = contracts.require(self, "routing.fastpath_task")
        provider = fakes.SyntheticProvider()

        deterministic = decide(task_cls(task_id="fmt", kind="format", budget_calls_left=1))
        self.assertEqual(deterministic.route, "local")
        self.assertEqual(deterministic.model_calls, 0)
        run_only = decide(task_cls(task_id="tests", kind="test", run_only=True))
        self.assertEqual(run_only.route, "local")
        self.assertEqual(run_only.model_calls, 0)
        # A "read" tag must not promote a fix to a zero-model route.
        tagged_fix = decide(task_cls(task_id="fix", kind="fix", tags=["read"]))
        self.assertEqual(tagged_fix.model_calls, 1)

        task = fakes.make_task(client_id="local", model_id=None, operation="prepare")
        result = self._router(self._plane()).evaluate(task)
        self.assertEqual(result["status"], "PREPARED")
        self.assertEqual(result["data"]["model_request"], "NONE")
        self.assertEqual(result["usage"]["state"], "UNKNOWN")
        self.assertFalse(result["verification"]["execution_verified"])
        self.assertTrue(provider.zero_calls())
        self.a12_detail({"routes": [deterministic.as_dict(), run_only.as_dict(),
                                    tagged_fix.as_dict()],
                         "provider_calls": len(provider.calls)})

    # ------------------------------------------------------------------ A12-003
    @case("A12-003", "WorkBuddy CN 未验证时保持人工交接",
          "OrchestrationRouter MANUAL_REQUIRED + WorkBuddyManualAdapter")
    def test_003_workbuddy_cn_manual_handoff(self):
        adapter_cls = contracts.require(self, "manual.adapter")
        task = fakes.make_task(layer="FULL_GOVERNANCE", client_id="workbuddy",
                               model_id="workbuddy-cn", operation="prepare")
        task["target"]["client_id"] = "workbuddy"
        task["identity"]["client_id"] = "workbuddy"
        plane = self._plane(
            registry=[fakes.agent_record("workbuddy", availability="MANUAL_REQUIRED",
                                         blockers=["WORKBUDDY_CN_UNVERIFIED"])],
            catalog=[fakes.catalog_record("workbuddy", "workbuddy-cn")],
        )
        decision = self._router(plane).evaluate(task)
        self.assertEqual(decision["status"], "MANUAL_REQUIRED")
        self.assertEqual(decision["reason_code"], "MANUAL_ONLY")
        self._assert_no_model_execution(decision)

        broker = fakes.ScriptedBroker()
        adapter = adapter_cls({"test_only": True}, broker, self.isolation.data / "manual-state")
        worker_task = _worker_task(task)
        prepared = adapter.prepare(worker_task)
        started = adapter.start(worker_task)
        polled = adapter.poll(worker_task)
        request_path = Path(adapter._run_root(worker_task)) / "handoff" / "REQUEST.json"
        self.assertTrue(request_path.is_file())
        self.assertIn(prepared["status"], ("PREPARED", "IDEMPOTENT"))
        self.assertEqual(started["status"], "MANUAL_REQUIRED")
        self.assertEqual(polled["status"], "MANUAL_REQUIRED")
        self.assertEqual(adapter.auto_dispatch_candidate, False)
        self.assertNotIn("start", [e["op"] for e in broker.events])
        self.a12_detail({"decision": decision["status"], "reason": decision["reason_code"],
                         "request_path": harness.display_path(request_path),
                         "adapter_start": started["status"], "adapter_poll": polled["status"]})

    # ------------------------------------------------------------------ A12-004
    @case("A12-004", "权限/模型/额度未知时 fail-closed",
          "agenthub_orchestration.contracts._validate_authority + control plane gates")
    def test_004_unknown_authority_fail_closed(self):
        validate_task = contracts.require(self, "orchestration.validate_task")
        router_cls = contracts.require(self, "orchestration.router")
        expectations = [
            ({"permission_state": "UNKNOWN"}, "PERMISSION_UNKNOWN"),
            ({"identity_state": "UNKNOWN"}, "IDENTITY_UNKNOWN"),
            ({"quota_state": "UNKNOWN"}, "QUOTA_UNKNOWN"),
        ]
        observed = []
        for overrides, reason_code in expectations:
            with self.subTest(overrides=overrides):
                task = fakes.make_task(operation="prepare", **overrides)
                with self.assertRaises(contracts.resolve("contract.validation_error")) as ctx:
                    validate_task(task)
                self.assertEqual(ctx.exception.reason_code, reason_code)
                decision = router_cls(self._plane(registry=[fakes.agent_record("codex")],
                                                  catalog=[fakes.catalog_record("codex", "gpt-6.1-sol")])).evaluate(task)
                self.assertEqual(decision["status"], "BLOCKED")
                self.assertEqual(decision["reason_code"], reason_code)
                self._assert_no_model_execution(decision)
                observed.append({"override": overrides, "reason": reason_code})
        self.a12_detail({"cases": observed})

    # ------------------------------------------------------------------ A12-005
    @case("A12-005", "调用方伪造 VERIFIED 不能取得执行资格（准入路径）",
          "trusted registry/catalog ports override caller-supplied VERIFIED")
    def test_005_forged_verified_cannot_execute(self):
        router_cls = contracts.require(self, "orchestration.router")
        task = fakes.make_task(operation="start", permission_state="VERIFIED",
                               identity_state="VERIFIED", quota_state="VERIFIED")
        plane = self._plane(
            registry=[fakes.agent_record("codex", availability="MANUAL_REQUIRED",
                                         blockers=["FORGED_VERIFIED_REJECTED"])],
            catalog=[fakes.catalog_record("codex", "gpt-6.1-sol")],
        )
        decision = router_cls(plane).evaluate(task)
        self.assertEqual(decision["status"], "MANUAL_REQUIRED")
        self.assertEqual(decision["reason_code"], "MANUAL_ONLY")
        self._assert_no_model_execution(decision)
        self.assertNotIn("admitted", decision.get("data") or {})
        self.a12_detail({"decision": decision["status"], "reason": decision["reason_code"]})

    @case("A12-005B", "结果侧伪造 execution_verified 必须被拒绝",
          "agenthub_orchestration.contracts.make_result_contract/validate_result_contract")
    def test_005b_result_verification_cannot_be_forged(self):
        make_result = contracts.require(self, "orchestration.make_result")
        error_cls = contracts.require(self, "contract.validation_error")
        forged = {
            "execution_verified": True,
            "auto_executable": True,
            "production_eligible": True,
            "evidence_tier": "REAL_VERIFIED",
        }
        # Caller-controlled test_only/evidence can currently satisfy the guard.
        # This assertion is expected to FAIL on 6a506de and documents a real gap.
        with self.assertRaises(error_cls):
            make_result(
                layer="LIGHTWEIGHT_INVOKE", operation="poll", status="RESULT_READY",
                reason_code="OK", identity=fakes.make_task()["identity"],
                adapter_id="a12-forger", verification=forged,
                evidence=[{"note": "caller supplied, not independently verified"}],
                test_only=False,
            )
        self.a12_detail({"expected": "UNVERIFIED_CLAIM_FORBIDDEN",
                         "observed": "baseline accepts caller-supplied REAL_VERIFIED evidence"})

    @case("A12-005C", "服务端 Authority Snapshot 不可伪造，用量未知不得推断",
          "agenthub_orchestration.authority:build_authority_snapshot + usage:build_usage_accounting")
    def test_005c_authority_snapshot_and_honest_usage(self):
        build_snapshot = contracts.require(self, "b01.authority_snapshot")
        build_usage = contracts.require(self, "b01.usage_accounting")
        self.assertTrue(callable(build_snapshot))
        self.assertTrue(callable(build_usage))
        project = self.isolation.work / "authority-project"
        project.mkdir()
        # A caller-supplied authorized=True document without a live signed
        # trust root must NOT produce a VERIFIED snapshot or an epoch.
        forged = build_snapshot(
            project, provider="codex", model_id="gpt-6.1-sol",
            decision={"authorized": True, "auth_source": "trust_root",
                      "reason_code": "OK"},
            service_id="codex/gpt-6.1-sol", operation_kind="coding",
            attempt_id="ATT-A12-005C")
        self.assertEqual(forged["schema"], "agenthub.authority-snapshot/1")
        self.assertEqual(forged["permission_state"], "DENIED")
        self.assertIsNone(forged["approval_epoch"])
        self.assertFalse(forged["trusted"])
        self.assertRegex(forged["digest"], r"^[0-9a-f]{64}$")
        self.assertTrue((forged.get("blocker") or {}).get("code"))

        # A process launch is one process launch; it is not one provider
        # request, and zero reported tokens do not prove zero cost.
        accounting = build_usage(receipt={"launch_started": True})
        counters = accounting["counters"]
        self.assertEqual(counters["process_launches"]["state"], "MEASURED")
        self.assertEqual(counters["process_launches"]["value"], 1)
        self.assertEqual(counters["provider_requests"]["state"], "UNKNOWN")
        self.assertIsNone(counters["provider_requests"]["value"])
        self.assertEqual(counters["total_tokens"]["state"], "UNKNOWN")
        self.assertIsNone(counters["total_tokens"]["value"])
        self.assertEqual(counters["cost_usd"]["state"], "UNKNOWN")
        self.assertIsNone(counters["cost_usd"]["value"])
        self.a12_detail({"snapshot": forged["permission_state"],
                         "epoch": forged["approval_epoch"],
                         "provider_requests": counters["provider_requests"]["state"],
                         "cost_usd": counters["cost_usd"]["state"]})

    # ------------------------------------------------------------------ A12-006
    @case("A12-006", "任务幂等与重复派单拒绝",
          "agenthub_workers.budget.BudgetLedger + ids.attempt_key + manual adapter")
    def test_006_idempotent_dispatch_and_duplicate_rejection(self):
        error_cls = contracts.require(self, "budget.error")
        attempt_key = contracts.require(self, "identity.attempt_key")
        adapter_cls = contracts.require(self, "manual.adapter")

        task = fakes.make_task(operation="prepare")
        worker_task = _worker_task(task)
        ledger = self._ledger("budget", 1)
        first = ledger.reserve(worker_task)
        second = ledger.reserve(worker_task)
        self.assertEqual(first["state"], "RESERVED")
        self.assertEqual(second["state"], "IDEMPOTENT")
        self.assertEqual(second["record"]["attempt_key"], first["record"]["attempt_key"])
        self.assertEqual(second["record"]["attempt_key"], attempt_key(worker_task))

        duplicate = dict(worker_task, attempt_id="ATT-002")
        with self.assertRaises(error_cls):
            ledger.reserve(duplicate)

        adapter = adapter_cls({"test_only": True}, fakes.ScriptedBroker(),
                              self.isolation.data / "manual-idempotency")
        prepared = adapter.prepare(worker_task)
        replayed = adapter.prepare(worker_task)
        self.assertEqual(prepared["status"], "PREPARED")
        # The manual adapter keeps the terminal status but marks the replay
        # via reason_code/data; asserting status=="IDEMPOTENT" would be wrong.
        self.assertEqual(replayed["status"], "PREPARED")
        self.assertEqual(replayed["reason_code"], "IDEMPOTENT_REPLAY")
        self.assertTrue(replayed["data"]["idempotent"])
        self.a12_detail({"reserve": first["state"], "repeat": second["state"],
                         "duplicate": "BUDGET_EXHAUSTED",
                         "manual_repeat": replayed["reason_code"]})

    # ------------------------------------------------------------------ A12-007
    @case("A12-007", "多 Worker 并行预算争抢",
          "BudgetLedger file lock under 8 concurrent reservations")
    def test_007_multi_worker_budget_contention(self):
        error_cls = contracts.require(self, "budget.error")
        ledger = self._ledger("contention", 2)

        def flat_task(index: int) -> dict:
            return _worker_task(fakes.make_task(operation="start", attempt_id=f"ATT-{index:03d}"))

        def reserve(index: int) -> str:
            try:
                return ledger.reserve(flat_task(index))["state"]
            except error_cls as exc:
                return str(exc)

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(reserve, range(8)))
        self.assertEqual(outcomes.count("RESERVED"), 2)
        self.assertEqual(sum(1 for item in outcomes if "BUDGET_EXHAUSTED" in item), 6)
        for index in range(8):
            if outcomes[index] == "RESERVED":
                self.assertEqual(ledger.consume(flat_task(index))["state"], "CONSUMED")
        snapshot = ledger.snapshot()
        self.assertEqual(snapshot["consumed"], 2)
        self.assertEqual(snapshot["available"], 0)
        task0 = flat_task(0)
        self.assertEqual(ledger.release(task0, reason="A12_CHECK")["state"],
                         "CONSUMED_NOT_RELEASED")
        self.a12_detail({"outcomes": outcomes, "snapshot": {
            "reserved": snapshot["reserved"], "consumed": snapshot["consumed"],
            "available": snapshot["available"]}})

    # ------------------------------------------------------------------ A12-008
    @case("A12-008", "进程崩溃/超时/取消/会话断开的可观测闭环",
          "SyntheticLifecycleRunner + ScriptedBroker fault injection")
    def test_008_fault_scenarios(self):
        observed = []
        scenarios = [
            ("crash", {"start_fault": fakes.CRASH}, "BROKERCRASH", ["start"]),
            ("timeout", {"poll_states": ["TIMEOUT"]}, "TIMEOUT_CANCELLED", ["poll", "cancel"]),
            ("cancel", {"poll_states": ["CANCELLED"]}, "CANCELLED", ["poll"]),
            ("disconnect", {"poll_states": ["DISCONNECTED"]}, "UNCERTAIN", ["poll", "reconcile"]),
        ]
        for index, (name, broker_kwargs, terminal, required_ops) in enumerate(scenarios):
            with self.subTest(scenario=name):
                task = fakes.make_task(operation="prepare", attempt_id=f"ATT-F{index}")
                ledger = self._ledger(f"fault-{name}", 1)
                provider = fakes.SyntheticProvider()
                plane = self._plane(registry=[fakes.agent_record("codex")],
                                    catalog=[fakes.catalog_record("codex", "gpt-6.1-sol")])
                runner = fakes.SyntheticLifecycleRunner(
                    self._router(plane), fakes.ScriptedBroker(**broker_kwargs),
                    provider=provider, budget_ledger=ledger)
                result = runner.run(task)
                self.assertEqual(result.decision["status"], "PREPARED")
                self.assertEqual(result.terminal_state, terminal)
                self.assertTrue(any(op in result.broker_events for op in required_ops))
                self.assertEqual(result.provider_calls, 0)
                if name == "crash":
                    self.assertEqual(result.budget_snapshot["reserved"], 1)
                    self.assertEqual(result.budget_snapshot["consumed"], 0)
                elif name == "disconnect":
                    self.assertEqual(result.budget_snapshot["consumed"], 1)
                    self.assertFalse(result.decision["replay_allowed"])
                observed.append({"scenario": name, **result.as_dict()})
        self.a12_detail({"scenarios": observed})

    # ------------------------------------------------------------------ A12-009
    @case("A12-009", "UNCERTAIN 不允许自动重放",
          "TaskCenter UNCERTAIN gate + lifecycle.can_replay + circuit.retry_decision")
    def test_009_uncertain_no_auto_replay(self):
        router_cls = contracts.require(self, "orchestration.router")
        can_replay = contracts.require(self, "orchestration.can_replay")
        retry_decision = contracts.require(self, "routing.retry_decision")
        task = fakes.make_task(layer="FULL_GOVERNANCE", operation="start")
        plane = self._plane(
            registry=[fakes.agent_record("codex")],
            catalog=[fakes.catalog_record("codex", "gpt-6.1-sol")],
            tasks=[{"task_id": "TASK-001", "source": "s1", "state": "UNCERTAIN"}],
        )
        decision = router_cls(plane).evaluate(task)
        self.assertEqual(decision["status"], "UNCERTAIN")
        self.assertEqual(decision["reason_code"], "UNCERTAIN_REPLAY_FORBIDDEN")
        self.assertFalse(decision["replay_allowed"])
        self.assertTrue(decision["reconcile_required"])
        self.assertFalse(can_replay("UNCERTAIN"))

        pending = retry_decision("UNKNOWN", reconciled=False, attempt_started=True,
                                 breaker_allowed=True)
        self.assertFalse(pending["allow_new_attempt"])
        self.assertEqual(pending["code"], "PENDING_RECONCILIATION")
        unknown = retry_decision("UNKNOWN", reconciled=True, attempt_started=True,
                                 breaker_allowed=True)
        self.assertFalse(unknown["allow_new_attempt"])
        self.assertEqual(unknown["code"], "NO_AUTO_RETRY")
        safe = retry_decision("RATE_LIMIT", reconciled=True, attempt_started=True,
                              breaker_allowed=True)
        self.assertTrue(safe["allow_new_attempt"])
        self.a12_detail({"router": decision["status"], "reason": decision["reason_code"],
                         "retry": [pending["code"], unknown["code"], safe["code"]]})

    # ------------------------------------------------------------------ A12-010
    @case("A12-010", "产物哈希 / Git diff / 测试结果 / 用量对账",
          "manifest + git_context + workbuddy_usage on an isolated Git worktree")
    def test_010_evidence_reconciliation(self):
        normalize = contracts.require(self, "artifacts.normalize")
        collect = contracts.require(self, "artifacts.collect")
        diff_context = contracts.require(self, "git.diff_context")
        fingerprint = contracts.require(self, "git.fingerprint")
        summarize = contracts.require(self, "usage.summarize")

        repo = isolated_git_repo(self.isolation.work / "repo")
        source = fakes.write_file(repo / "module.py", "value = 1\n")
        subprocess.run(["git", "add", "module.py"], cwd=repo, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "commit", "-q", "-m", "baseline"], cwd=repo, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        fakes.write_file(source, "value = 2\n")
        ctx = diff_context(repo, include_deps=False)
        fp = fingerprint(repo, ctx)
        self.assertEqual(len(fp["repo_head_sha"]), 40)
        self.assertEqual(len(fp["diff_hash"]), 64)

        run_root = self.isolation.work / "artifact-run"
        input_path = fakes.write_file(run_root / "inputs" / "spec.txt", "A12\n")
        staged = contracts.resolve("artifacts.stage_inputs")(run_root, [str(input_path)])
        self.assertEqual(len(staged), 1)
        self.assertEqual(len(staged[0]["sha256"]), 64)

        task = fakes.make_task(operation="collect_artifacts")
        artifact = {"schema": "agenthub.a12.synthetic/1", "task_id": task["identity"]["task_id"],
                    "run_id": task["identity"]["run_id"], "result": "PASS"}
        artifact_path = fakes.write_file(run_root / "outputs" / "result.json",
                                         json.dumps(artifact, ensure_ascii=False, sort_keys=True))
        import hashlib
        expected = normalize([{"path": "result.json", "required": True,
                               "sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
                               "schema": artifact["schema"]}])
        collected = collect(run_root, expected, _worker_task(task))
        self.assertTrue(collected["verified"])
        self.assertTrue(collected["artifacts"][0]["verified"])

        unknown_event = {
            "type": "system", "subtype": "usage_update",
            "_meta": {"codebuddy.ai/requestId": "req-unknown",
                      "codebuddy.ai/turnUsage": {"kind": "stage",
                                                 "stage": {"id": "s1", "credits": None,
                                                           "usage": {"input_tokens": 3,
                                                                     "output_tokens": 2}}}},
        }
        known_event = json.loads(json.dumps(unknown_event))
        known_event["_meta"]["codebuddy.ai/requestId"] = "req-known"
        known_event["_meta"]["codebuddy.ai/turnUsage"]["stage"]["credits"] = 1.25
        unknown_summary = summarize([unknown_event])
        self.assertEqual(unknown_summary["tokens"], 5)
        self.assertIn(unknown_summary["credit_status"], ("partial", "unknown"))
        self.a12_detail({"fingerprint": fp,
                         "artifact_verified": collected["verified"],
                         "staged_files": len(staged),
                         "usage_tokens": unknown_summary["tokens"],
                         "usage_status": unknown_summary["credit_status"]})

    @case("A12-010B", "WorkBuddy 用量未知 credits 不得记 0",
          "agenthub_workers.adapters.workbuddy_usage.summarize_usage")
    def test_010b_workbuddy_unknown_credits(self):
        summarize = contracts.require(self, "usage.summarize")
        event = {
            "type": "system", "subtype": "usage_update",
            "_meta": {"codebuddy.ai/requestId": "req-unknown-credits",
                      "codebuddy.ai/turnUsage": {"kind": "stage",
                                                 "stage": {"id": "s1", "credits": None,
                                                           "usage": {"input_tokens": 3,
                                                                     "output_tokens": 2}}}},
        }
        summary = summarize([event])
        # 6a506de currently returns credits=0.0 for an all-unknown stage;
        # this assertion deliberately fails until the gap is fixed.
        self.assertIsNone(summary["credits"])
        self.a12_detail({"observed_credits": summary["credits"],
                         "observed_status": summary["credit_status"]})

    # ------------------------------------------------------------------ A12-011
    @case("A12-011", "未知用量不得记录为 0",
          "agenthub_orchestration.contracts.unknown_usage + validate_result_contract")
    def test_011_unknown_usage_never_zero(self):
        unknown_usage = contracts.require(self, "orchestration.unknown_usage")
        validate_result = contracts.require(self, "orchestration.validate_result")
        error_cls = contracts.require(self, "contract.validation_error")
        usage = unknown_usage()
        for key, value in usage.items():
            if key != "state":
                self.assertIsNone(value, f"{key} must stay null when unmeasured")
        make_result = contracts.require(self, "orchestration.make_result")
        result = make_result(
            layer="LIGHTWEIGHT_INVOKE", operation="poll", status="RESULT_READY",
            reason_code="OK", identity=fakes.make_task()["identity"], adapter_id="a12-usage")
        self.assertEqual(result["usage"]["state"], "UNKNOWN")
        result["usage"]["total_tokens"] = 0
        with self.assertRaises(error_cls) as ctx:
            validate_result(result)
        self.assertEqual(ctx.exception.reason_code, "UNMEASURED_USAGE_ZERO_FORBIDDEN")
        self.a12_detail({"unknown_fields": sorted(k for k, v in usage.items() if k != "state" and v is None),
                         "rejection": ctx.exception.reason_code})

    # --------------------------------------------- integrated B01/B03/B06 cases
    @case("A12-012", "B01 共享控制平面统一派单入口", "b01.dispatch")
    def test_012_b01_dispatch_shared_entry(self):
        dispatch = contracts.require(self, "b01.dispatch")
        from unittest.mock import patch

        from agenthub_workers import trust_policy

        project = self.isolation.work / "project"
        project.mkdir(parents=True, exist_ok=True)
        request = {
            "project": str(project),
            "client_id": "codex",
            "model": "gpt-6.1-sol",
            "operation_kind": "fix",
            "inputs": [],
            "expected_artifacts": ["result.json"],
            "attempt_id": "ATT-A12-012",
        }
        with patch.object(trust_policy, "daily_admission",
                          side_effect=trust_policy.DailyAdmissionDenied("LIMIT")) as admission:
            result = dispatch(request)
        admission.assert_called_once()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["reason_code"], "LIMIT")
        self.assertEqual(result["model_requests"], 0)
        self.assertFalse(result["launch_started"])
        self.a12_detail({"status": result["status"], "reason_code": result["reason_code"],
                         "model_requests": result["model_requests"]})

    @case("A12-013", "B03 异步执行提交与生命周期事件",
          "b03.async_submit + b03.session_disconnect (R17-E05)")
    def test_013_b03_async_submit_available(self):
        service = contracts.require(self, "b03.async_submit")
        detach = contracts.require(self, "b03.session_disconnect")
        for method in ("submit", "status", "list", "cancel", "reconcile",
                       "collect", "verify", "disconnect"):
            self.assertTrue(callable(getattr(service, method, None)), method)
        self.assertTrue(callable(getattr(detach, "disconnect", None)))
        from n02 import async_protocol
        self.assertEqual(async_protocol.SCHEMA, "agenthub.async-job/1")
        self.assertEqual(set(async_protocol.TIERS),
                         {"SYNTHETIC", "OWNER_ONLINE"})
        self.assertIn("mismatch", async_protocol.RUNNER_MODES)
        self.setup()
        owner = self.service()
        job = self.job([self.unit()], "a12-disconnect")
        queued = owner.submit(job)
        self.assertEqual(queued["state"], "QUEUED")
        job_id = queued["job_id"]
        detached = owner.disconnect(job_id, session_id="session-1")
        self.assertTrue(detached["detached"] and detached["continues"])
        self.assertFalse(detached["replay_allowed"])
        sweep = self.supervisor()
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        fresh = self.service(session="session-2")
        final = fresh.status(job_id)
        self.assertEqual(final["state"], "COMPLETED", final)
        self.assertTrue(fresh.verify(job_id)["verified"])
        repeated = fresh.submit(job)
        self.assertTrue(repeated["duplicate"])
        self.assertEqual(final["units"], repeated["units"])
        contract = final["units"][0]["orchestration"]
        self.assertTrue(contract["test_only"])
        self.assertEqual(contract["identity"]["attempt_id"], final["units"][0]["attempt_id"])
        self.assertEqual(contract["ext"]["authority"]["execution_tier"], "TEST_ONLY")
        self.assertFalse(contract["replay_allowed"])
        self.assertEqual(contract["status"], "RESULT_READY")
        self.assertEqual(contract["ext"]["usage_accounting"]["counters"]["cost_usd"]["state"],
                         "UNKNOWN")
        self.a12_detail({
            "service": service.__module__ + ":" + service.__name__,
            "schema": async_protocol.SCHEMA,
            "disconnect_semantics": "detach, execution continues, replay_allowed=false",
            "model_requests": 0,
        })

    @case("A12-014", "轻量/完整 MCP 入口共用授权决策",
          "mcp.entry_parity (R17-E05)")
    def test_014_mcp_entry_parity_available(self):
        call = contracts.require(self, "mcp.entry_parity")
        from agenthub_orchestration import mcp_jobs
        from personal.controller import jobs
        self.assertIs(call, mcp_jobs.call)
        self.setup()
        worker_proc = self.mcp_process("agenthub_workers.agenthub_mcp")
        self.addCleanup(self.stop, worker_proc)
        # Both entries must share the same isolated test data root.  Switching
        # the controller to a bare AGENTHUB_DATA_DIR conflicts with the wizard
        # config of an installed copy and is not part of entry parity.
        env = self.env()
        controller_proc = self.mcp_process("personal.controller.mcp_server", env=env)
        self.addCleanup(self.stop, controller_proc)
        self.assertNotEqual(worker_proc.pid, controller_proc.pid)
        for proc in (worker_proc, controller_proc):
            self.rpc(proc, "initialize", {"protocolVersion": "2025-06-18"})

        def invoke(proc, op, seq, **args):
            prefix = "ah_job_" if proc is worker_proc else "agenthub_job_"
            reply = self.rpc(proc, "tools/call", {"name": prefix + op, "arguments": args}, seq)
            return reply["result"]["structuredContent"]

        for proc in (worker_proc, controller_proc):
            refused = invoke(proc, "submit", 2, job=self.job(
                [self.unit(worker="codex", model="gpt-5")], "a12-online",
                execution_tier="OWNER_ONLINE"))
            self.assertFalse(refused["ok"])
            self.assertEqual(refused["reason_code"], "ONLINE_EXECUTION_BLOCKED")
        job = self.job([self.unit()], "a12-parity")
        queued = invoke(worker_proc, "submit", 3, job=job)
        self.assertTrue(queued["ok"], queued)
        job_id = queued["job_id"]
        before = invoke(controller_proc, "status", 3, job_id=job_id)
        self.assertEqual(before["state"], "QUEUED")
        sweep = self.supervisor()
        self.assertEqual(sweep.returncode, 0, sweep.stderr)
        left, right = [invoke(proc, "status", 4, job_id=job_id)
                       for proc in (worker_proc, controller_proc)]
        self.assertEqual(left["state"], "COMPLETED", left)
        for field in ("job_id", "plan_id", "usage", "units", "terminal_evidence", "state"):
            self.assertEqual(left[field], right[field], field)
        self.assertEqual(left["units"][0]["orchestration"]["budget"]["max_launches"], 1)
        self.assertTrue(invoke(controller_proc, "verify", 5, job_id=job_id)["verified"])
        worker = {item["name"] for item in mcp_jobs.definitions("ah_job_")}
        controller = {item["name"] for item in jobs.definitions()}
        worker_ops = {name[len("ah_job_"):] for name in worker}
        controller_ops = {name[len("agenthub_job_"):] for name in controller}
        self.assertEqual(worker_ops, set(mcp_jobs.OPS))
        self.assertTrue(worker_ops <= controller_ops)
        # The governed entry keeps its one legacy deterministic submit shape;
        # every async op is exactly the same name and schema family.
        for tool in jobs.definitions():
            if tool["name"] == "agenthub_job_submit":
                self.assertIn("oneOf", tool["inputSchema"])
        self.a12_detail({
            "shared_callable": call.__module__ + ":" + call.__name__,
            "worker_ops": sorted(worker_ops),
            "controller_ops": sorted(controller_ops),
            "authorization": "AsyncJobService uses the same N02 approval/epoch gate",
            "model_requests": 0,
        })

    @case("A12-015", "B01 ExecutorPort / WorkerExecutor / resolve_binding", "b01.executor")
    def test_015_b01_executor_binding_failures(self):
        executor_cls = contracts.require(self, "b01.executor")
        plane_cls = contracts.require(self, "orchestration.plane")
        from agenthub_orchestration import ContractValidationError, HostAttempt

        project = self.isolation.work / "project"
        project.mkdir(parents=True, exist_ok=True)
        executor = executor_cls(project, lookup=lambda _: None,
                                bindings=lambda: {}, control_plane=plane_cls())
        with self.assertRaises(ContractValidationError) as missing:
            executor.execute("TASK-001", caller_id="leader-a12")
        self.assertEqual(missing.exception.reason_code, "PERMISSION_DENIED")

        task = fakes.make_task(operation="start")
        wrong = HostAttempt(dict(task, identity=dict(task["identity"], task_id="TASK-OTHER")),
                            "codex/gpt-6.1-sol", None)
        executor = executor_cls(project, lookup=lambda _: wrong,
                                bindings=lambda: {}, control_plane=plane_cls())
        with self.assertRaises(ContractValidationError) as mismatch:
            executor.execute("TASK-001", caller_id="leader-a12")
        self.assertEqual(mismatch.exception.reason_code, "HOST_ATTEMPT_MISMATCH")
        self.a12_detail({"lookup_miss": missing.exception.reason_code,
                         "identity_mismatch": mismatch.exception.reason_code})

    @case("A12-016", "B03/B06 监督循环与 workflow UNCERTAIN 投影",
          "b03.supervisor + b06.workflow_uncertain")
    def test_016_b03_b06_supervisor_projection(self):
        import sys
        import tempfile
        from unittest.mock import patch

        from agenthub_workers import agenthub_mcp

        quarantine_expired = contracts.require(self, "b03.supervisor")
        persist = contracts.require(self, "b06.workflow_uncertain")
        root = Path(__file__).resolve().parents[1]
        engine = next(p for p in (root / "src" / "engine", root / "engine") if p.is_dir())
        sys.path.insert(0, str(engine))
        try:
            import plan_store as store
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            conn = store.connect(store.init_plan_db(str(Path(tmp.name) / "plan.sqlite")))
            self.addCleanup(conn.close)
            with conn:
                conn.execute(
                    """INSERT INTO plans
                       (plan_id,plan_version,plan_sha256,plan_md_sha256,total_launches,
                        status,owner_token,lease_expires_at,lease_epoch)
                       VALUES ('p','1','fake','fake',2,'RUNNING','old',1,'1')""")
                conn.execute(
                    """INSERT INTO plan_steps
                       (plan_id,step_id,seq,route_level,execution_mode,task_type,
                        contract_json,status,launches_cap)
                       VALUES ('p','s1',0,'L0','LOCAL_DETERMINISTIC','fixture',
                               '{"dependencies":[]}','PENDING',1)""")
            quarantined = quarantine_expired(conn, "p", 1)
            statuses = {r["step_id"]: r["status"] for r in store.all_steps(conn, "p")}
            plan = store.get_plan(conn, "p")
            self.assertEqual(statuses["s1"], "BLOCKED")
            self.assertEqual(plan["status"], store.QUARANTINED_PLAN_STATUS)
            self.assertEqual(quarantined, [])
        finally:
            sys.path.remove(str(engine))

        sdir_tmp = tempfile.TemporaryDirectory(prefix="a12-wf-")
        self.addCleanup(sdir_tmp.cleanup)
        sdir = Path(sdir_tmp.name)
        record = {"run_id": "wf-a12", "status": "RUNNING"}
        with patch.object(agenthub_mcp, "_workflow_state_dir", return_value=sdir), \
                patch.object(agenthub_mcp, "atomic_write_json", side_effect=OSError("disk full")):
            saved = persist(record, sdir)
        self.assertFalse(saved)
        with patch.object(agenthub_mcp, "_workflow_state_dir", return_value=sdir):
            projected = agenthub_mcp._load_workflow_record("wf-a12")
        self.assertEqual(projected["status"], "UNCERTAIN")
        self.assertEqual(projected["reason_code"], "WORKFLOW_STATE_WRITE_FAILED")
        self.assertFalse(projected["replay_allowed"])

        # Disk JSON is a historical observation: a live-looking RUNNING row with
        # no host owner is projected UNCERTAIN, never treated as live work.
        disk_only = {"run_id": "wf-a12-disk", "status": "RUNNING", "host_pid": 1}
        (sdir / "wf-a12-disk.json").write_text(json.dumps(disk_only), encoding="utf-8")
        with patch.object(agenthub_mcp, "_workflow_state_dir", return_value=sdir):
            historical = agenthub_mcp._load_workflow_record("wf-a12-disk")
        self.assertEqual(historical["status"], "UNCERTAIN")
        self.assertEqual(historical["reason_code"], "WORKFLOW_OWNER_UNVERIFIED")
        self.a12_detail({"quarantined_step": statuses["s1"], "plan": plan["status"],
                         "workflow_projection": projected["reason_code"],
                         "disk_projection": historical["reason_code"]})


if __name__ == "__main__":
    unittest.main()

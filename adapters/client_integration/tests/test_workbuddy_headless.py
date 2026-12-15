# -*- coding: utf-8 -*-
"""Synthetic stream-json, discovery, readiness, and Host-broker tests for WorkBuddy CN."""
from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from client_integration import bootstrap  # noqa: E402, F401
from test_client_integration import FixtureBroker  # noqa: E402
from client_integration.personal_local import load_clients  # noqa: E402
from client_integration.pipeline import ARTIFACT_SCHEMA, make_task, run_task  # noqa: E402
from agenthub_workers.adapters.workbuddy_cn_readiness import (  # noqa: E402
    assess_workbuddy_cn_readiness,
    build_canary_plan,
    match_candidate_models,
    probe_local_openai_models,
)
from agenthub_workers.adapters.workbuddy_headless import (  # noqa: E402
    WorkBuddyHeadlessAdapter,
    WorkBuddyHeadlessError,
    discover_workbuddy_cn_cli,
    parse_workbuddy_stream,
)
from agenthub_workers.adapters.workbuddy_usage import summarize_stream_usage  # noqa: E402
from agenthub_workers.storage import sha256_file  # noqa: E402


def _jsonl(*events):
    return "".join(json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n" for ev in events)


def _init_event(session_id="wb-sess-1", model="deepseek-v4.1-flash", tools=None):
    return {
        "type": "system",
        "subtype": "init",
        "session_id": session_id,
        "model": model,
        "tools": list(tools or []),
    }


def _assistant_text(text, model="deepseek-v4.1-flash"):
    return {
        "type": "assistant",
        "message": {
            "model": model,
            "content": [{"type": "text", "text": text}],
        },
    }


def _stage_event(request_id, stage_id, *, model="deepseek-v4.1-flash", credits=0.0,
                 input_tokens=10, output_tokens=5):
    return {
        "type": "system",
        "subtype": "usage_update",
        "_meta": {
            "codebuddy.ai/requestId": request_id,
            "codebuddy.ai/turnUsage": {
                "kind": "stage",
                "requestId": request_id,
                "stage": {
                    "id": stage_id,
                    "source": "llm",
                    "model": model,
                    "credits": credits,
                    "usage": {
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                    },
                },
            },
        },
    }


def _snapshot_event(request_id, stages, *, credit_status="known"):
    return {
        "type": "system",
        "subtype": "usage_update",
        "_meta": {
            "codebuddy.ai/requestId": request_id,
            "codebuddy.ai/turnUsage": {
                "kind": "snapshot",
                "requestId": request_id,
                "stages": stages,
                "total": {"creditStatus": credit_status},
            },
        },
    }


def _result_event(*, subtype="success", is_error=False, errors=None,
                  permission_denials=None, total_cost_usd=0.0,
                  snapshot_stages=None, request_id="req-1"):
    ev = {
        "type": "result",
        "subtype": subtype,
        "is_error": is_error,
        "num_turns": 1,
        "duration_ms": 120,
        "duration_api_ms": 100,
        "total_cost_usd": total_cost_usd,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    if errors is not None:
        ev["errors"] = errors
    if permission_denials is not None:
        ev["permission_denials"] = permission_denials
    if snapshot_stages is not None:
        ev["_meta"] = {
            "codebuddy.ai/requestId": request_id,
            "codebuddy.ai/turnUsage": {
                "kind": "snapshot",
                "requestId": request_id,
                "stages": snapshot_stages,
                "total": {"creditStatus": "known"},
            },
        }
    return ev


FAKE_WORKBUDDY_CLI = '''\
import json, pathlib, sys, time
mode = sys.argv[1]
work = pathlib.Path.cwd()
if mode == "ok":
    out = work / "outputs"
    out.mkdir(parents=True, exist_ok=True)
    doc = {"schema": %r, "task_id": "T-WB-ok", "run_id": "R-WB-ok",
           "attempt_id": "T-WB-ok-a1", "status": "OK",
           "result": {"answer": 42, "note": "synthetic workbuddy"}}
    (out / "artifact.json").write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-sess-ok", "model": "deepseek-v4.1-flash", "tools": ["Read", "Edit", "Write"]},
        {"type": "assistant", "message": {"model": "deepseek-v4.1-flash", "content": [{"type": "text", "text": json.dumps(doc, separators=(",", ":"))}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "usage": {"input_tokens": 12, "output_tokens": 8}},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
elif mode == "model_only_ok":
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-sess-mo", "model": "hy4flash", "tools": []},
        {"type": "assistant", "message": {"model": "hy4flash", "content": [{"type": "text", "text": json.dumps({"answer": 42}, separators=(",", ":"))}]}},
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "usage": {"input_tokens": 9, "output_tokens": 4}},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
elif mode == "quota_nonzero":
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-sess-q", "model": "deepseek-v4.1-flash", "tools": []},
        {"type": "result", "subtype": "error", "is_error": True, "errors": ["Insufficient credit balance"]},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
    sys.exit(1)
elif mode == "auth_nonzero":
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-sess-a", "model": "deepseek-v4.1-flash", "tools": []},
        {"type": "result", "subtype": "error", "is_error": True, "errors": ["Authentication required: please use /login"]},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
    sys.exit(1)
elif mode == "permission_denied":
    events = [
        {"type": "system", "subtype": "init", "session_id": "wb-sess-p", "model": "deepseek-v4.1-flash", "tools": ["Edit"]},
        {"type": "result", "subtype": "error", "is_error": True, "permission_denials": [{"tool": "Edit", "reason": "interactive prompt required"}]},
    ]
    for ev in events:
        print(json.dumps(ev, separators=(",", ":")))
    sys.exit(1)
elif mode == "explicit124":
    sys.exit(124)
elif mode in ("flushed", "buffered"):
    print(json.dumps({"type":"system","subtype":"init"}), flush=mode=="flushed")
    print("synthetic diagnostic", file=sys.stderr, flush=True)
    time.sleep(30)
elif mode == "sleep":
    time.sleep(30)
''' % ARTIFACT_SCHEMA


def _make_fake_install(root: Path, *, version="5.13.1", product_name="WorkBuddy",
                       endpoint="https://www.workbuddy.cn", is_oversea=False,
                       with_deps=True, with_product_json=True, legacy=False):
    if legacy:
        cli_dir = root / "resources" / "app.asar.unpacked" / "cli"
    else:
        cli_dir = root / "versions" / version / "resources" / "app.asar.unpacked" / "cli"
    (cli_dir / "dist").mkdir(parents=True, exist_ok=True)
    entry = cli_dir / "dist" / "codebuddy-lite-wb.mjs"
    entry.write_text("// stub\n", encoding="utf-8")
    if with_deps:
        (cli_dir / "node_modules").mkdir(parents=True, exist_ok=True)
    if with_product_json:
        doc = {
            "productName": product_name,
            "endpoint": endpoint,
            "genieVersion": version,
        }
        if is_oversea:
            doc["isOversea"] = True
        (cli_dir / "product.json").write_text(json.dumps(doc), encoding="utf-8")
    return cli_dir, entry


class TestWorkBuddyConfigTemplates(unittest.TestCase):
    def test_cn_and_intl_templates_default_disabled_and_no_private_paths(self):
        clients = load_clients()
        for cid in ("workbuddy-cn", "workbuddy-intl"):
            entry = clients["clients"][cid]
            self.assertIs(entry["enabled"], False)
            self.assertIs(entry["real_mode"], False)
            self.assertIs(entry["paid_fallback"], False)
            self.assertEqual(entry["real_status"], "NOT_PROVEN")
            raw = json.dumps(entry, ensure_ascii=False)
            home = Path.home()
            self.assertNotIn(str(home), raw)
            self.assertNotIn(home.as_posix(), raw)
            self.assertNotIn(":\\\\Users\\\\", raw)
            self.assertNotIn(":/Users/", raw)
        self.assertEqual(clients["clients"]["workbuddy-cn"]["region"], "CN")
        self.assertEqual(clients["clients"]["workbuddy-intl"]["region"], "INTL")


class TestWorkBuddyStreamParserAndUsage(unittest.TestCase):
    def test_structured_output_valid_and_invalid(self):
        schema = {
            "type": "object",
            "required": ["answer"],
            "properties": {"answer": {"type": "integer"}},
        }
        good = _jsonl(
            _init_event(),
            _assistant_text('{"answer":42}'),
            _result_event(),
        )
        res = parse_workbuddy_stream(good, expected_model="deepseek-v4.1-flash", schema=schema)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["client_report"]["structured_output"])

        bad_json = _jsonl(_init_event(), _assistant_text("not json"), _result_event())
        res_bad_json = parse_workbuddy_stream(bad_json, schema=schema)
        self.assertFalse(res_bad_json["ok"])
        self.assertEqual(res_bad_json["reason_code"], "OUTPUT_SCHEMA_INVALID")

        bad_schema = _jsonl(_init_event(), _assistant_text('{"wrong":1}'), _result_event())
        res_bad_schema = parse_workbuddy_stream(bad_schema, schema=schema)
        self.assertFalse(res_bad_schema["ok"])
        self.assertEqual(res_bad_schema["reason_code"], "OUTPUT_SCHEMA_INVALID")

    def test_model_matching_and_mismatch(self):
        stream = _jsonl(
            _init_event(model="hy4flash"),
            _assistant_text("ok", model="hy4flash"),
            _result_event(),
        )
        ok = parse_workbuddy_stream(stream, expected_model="hy4flash")
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["model_id"], "hy4flash")

        ok_unknown = parse_workbuddy_stream(stream, expected_model="UNKNOWN")
        self.assertTrue(ok_unknown["ok"])

        mismatch = parse_workbuddy_stream(stream, expected_model="deepseek-v4.1-flash")
        self.assertFalse(mismatch["ok"])
        self.assertEqual(mismatch["reason_code"], "MODEL_MISMATCH")

        unreported = _jsonl(
            _init_event(model=None),
            _assistant_text("ok", model=None),
            _result_event(),
        )
        missing = parse_workbuddy_stream(unreported, expected_model="hy4flash")
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["reason_code"], "MODEL_UNVERIFIED")

    def test_usage_stage_overwrite_snapshot_dedup_and_missing_credits(self):
        stages = [
            {"id": "s1", "source": "llm", "model": "deepseek-v4.1-flash",
             "credits": 0.25, "usage": {"input_tokens": 100, "output_tokens": 50}},
        ]
        events = [
            _stage_event("req-1", "s1", credits=0.10, input_tokens=50, output_tokens=10),
            _stage_event("req-1", "s1", credits=0.25, input_tokens=100, output_tokens=50),
            _snapshot_event("req-1", stages),
        ]
        result = _result_event(snapshot_stages=stages, request_id="req-1")
        summary = summarize_stream_usage(events, result)
        self.assertEqual(summary["turns"], 1)
        self.assertEqual(summary["credits"], 0.25)
        self.assertEqual(summary["tokens"], 150)
        self.assertEqual(summary["credit_status"], "known")
        self.assertEqual(summary["by_model"]["deepseek-v4.1-flash"]["credits"], 0.25)

        unknown_events = [
            _stage_event("req-2", "s1", model="hy4flash", credits=None, input_tokens=20, output_tokens=5),
        ]
        unknown_summary = summarize_stream_usage(unknown_events)
        self.assertIsNone(unknown_summary["credits"])
        self.assertEqual(unknown_summary["credit_status"], "unknown")
        self.assertIsNone(unknown_summary["by_turn"][0]["credits"])


class TestWorkBuddyCliDiscoveryAndModes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-disc-test-")
        self.base = Path(self.tmp.name)
        self.bridge = FixtureBroker(root=self.base / "bridge", state_root=self.base / "state")

    def tearDown(self):
        self.tmp.cleanup()

    def test_discovers_newest_versioned_install_and_checks_dependencies(self):
        root = self.base / "WorkBuddy"
        _make_fake_install(root, version="5.11.3")
        _, newest_entry = _make_fake_install(root, version="5.13.1")
        disc = discover_workbuddy_cn_cli(install_root=root, node_executable=sys.executable)
        self.assertTrue(disc["available"], disc)
        self.assertEqual(disc["app_version"], "5.13.1")
        self.assertEqual(disc["cli_entry"], str(newest_entry))
        self.assertTrue(disc["dependencies_present"])

    def test_legacy_layout_and_missing_dependencies_and_region_mismatch(self):
        legacy_root = self.base / "WorkBuddyLegacy"
        _make_fake_install(legacy_root, legacy=True)
        disc_legacy = discover_workbuddy_cn_cli(install_root=legacy_root, node_executable=sys.executable)
        self.assertTrue(disc_legacy["available"], disc_legacy)

        nodeps_root = self.base / "WorkBuddyNoDeps"
        _make_fake_install(nodeps_root, with_deps=False)
        disc_nodeps = discover_workbuddy_cn_cli(install_root=nodeps_root, node_executable=sys.executable)
        self.assertFalse(disc_nodeps["available"])
        self.assertEqual(disc_nodeps["reason_code"], "CLI_DEPENDENCIES_MISSING")

        intl_root = self.base / "WorkBuddyIntl"
        _make_fake_install(intl_root, is_oversea=True)
        disc_intl = discover_workbuddy_cn_cli(install_root=intl_root, node_executable=sys.executable)
        self.assertFalse(disc_intl["available"])
        self.assertEqual(disc_intl["reason_code"], "PRODUCT_REGION_MISMATCH")

    def test_auto_discover_and_execution_modes_in_build_argv(self):
        root = self.base / "WorkBuddyAuto"
        _, entry = _make_fake_install(root, version="5.13.1")
        task = make_task(task_id="T-MODE", run_id="R-MODE", prompt="hi", answer=42, client_id="workbuddy-cn")

        mo_cfg = {
            "client_id": "workbuddy-cn",
            "adapter_id": "workbuddy-cn-headless-adapter",
            "executable": sys.executable,
            "auto_discover_cli": True,
            "install_root": str(root),
            "execution_mode": "model_only",
            "model": "hy4flash",
        }
        mo_adapter = WorkBuddyHeadlessAdapter(mo_cfg, self.bridge, self.base / "st-mo")
        mo_argv = mo_adapter.build_argv(task, self.base, None)
        self.assertEqual(mo_argv[1], str(entry))
        self.assertIn("--tools=", mo_argv)
        self.assertIn("--model", mo_argv)
        self.assertEqual(mo_argv[mo_argv.index("--model") + 1], "hy4flash")

        ar_cfg = dict(mo_cfg, execution_mode="agent_runtime", model="UNKNOWN")
        ar_adapter = WorkBuddyHeadlessAdapter(ar_cfg, self.bridge, self.base / "st-ar")
        ar_argv = ar_adapter.build_argv(task, self.base, None)
        self.assertEqual(ar_argv[ar_argv.index("--tools") + 1], "Read,Edit,Write")
        self.assertNotIn("--model", ar_argv)

        bad_cfg = dict(ar_cfg, permission_mode="bypassPermissions")
        bad_adapter = WorkBuddyHeadlessAdapter(bad_cfg, self.bridge, self.base / "st-bad")
        with self.assertRaises(WorkBuddyHeadlessError):
            bad_adapter.build_argv(task, self.base, None)


class TestWorkBuddyProductIdentityAndLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wb-headless-test-")
        self.base = Path(self.tmp.name)
        self.bridge = FixtureBroker(root=self.base / "bridge", state_root=self.base / "state")
        self.script = self.base / "fake_wb.py"
        self.script.write_text(FAKE_WORKBUDDY_CLI, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_product_identity_env_expansion_and_region_mismatch(self):
        install_root = self.base / "Programs" / "WorkBuddy"
        cli_dir, entry = _make_fake_install(install_root, version="5.13.1")
        config = {
            "client_id": "workbuddy-cn",
            "adapter_id": "workbuddy-cn-headless-adapter",
            "executable": sys.executable,
            "argv_prefix": ["%TEST_WB_ROOT%\\versions\\5.13.1\\resources\\app.asar.unpacked\\cli\\dist\\codebuddy-lite-wb.mjs"],
            "model": "deepseek-v4.1-flash",
            "product_identity": {
                "product_name": "WorkBuddy",
                "endpoint": "https://www.workbuddy.cn",
                "is_oversea": False,
                "install_root": "%TEST_WB_ROOT%",
                "product_json": "%TEST_WB_ROOT%\\versions\\5.13.1\\resources\\app.asar.unpacked\\cli\\product.json",
                "verify_before_launch": True,
            },
        }
        adapter = WorkBuddyHeadlessAdapter(config, self.bridge, self.base / "adapter-state")
        task = make_task(task_id="T-ID", run_id="R-ID", prompt="hi", answer=42, client_id="workbuddy-cn")
        with mock.patch.dict(os.environ, {"TEST_WB_ROOT": str(install_root)}):
            argv = adapter.build_argv(task, self.base, None)
            self.assertEqual(argv[1], str(entry))

            config["product_identity"]["is_oversea"] = True
            with self.assertRaises(WorkBuddyHeadlessError):
                adapter.build_argv(task, self.base, None)

    def _run_fake_cli(self, mode, *, timeout=15, model="deepseek-v4.1-flash", execution_mode="agent_runtime",
                      expected_artifacts=None):
        config = {
            "client_id": "workbuddy-cn",
            "adapter_id": "workbuddy-cn-headless-adapter",
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "real_mode": False,
            "executable": sys.executable,
            "executable_sha256": sha256_file(sys.executable),
            "argv_prefix": [str(self.script), mode],
            "model": model,
            "execution_mode": execution_mode,
            "timeout_seconds": timeout,
            "max_launches": 1,
        }
        adapter = WorkBuddyHeadlessAdapter(config, self.bridge, self.base / ("state-" + mode))
        tid = "T-WB-" + mode
        task = make_task(task_id=tid, run_id="R-WB-" + mode, prompt="compute", answer=42, client_id="workbuddy-cn")
        task["real_mode"] = False
        if expected_artifacts is not None:
            task["expected_artifacts"] = expected_artifacts
        return adapter, task, run_task(adapter, task, install_agent=False, poll_attempts=5, poll_interval=0.05)

    def test_broker_timeout_with_flushed_stream(self):
        self._check_deadline("flushed", True)

    def test_broker_timeout_with_buffered_stream(self):
        self._check_deadline("buffered", False)

    def _check_deadline(self, mode, visible):
        adapter, task, summary = self._run_fake_cli(mode, timeout=1)
        poll = summary["polls"][-1]
        self.assertEqual(poll["status"], "TIMEOUT")
        self.assertFalse(summary["collect_artifacts"]["data"]["replay_allowed"])
        diag = summary["collect_artifacts"]["data"]["process_observation"]
        self.assertIs(diag["timed_out"], True)
        self.assertEqual(diag["exit_code"], 124)
        self.assertEqual(diag["stdout_bytes"] > 0, visible)
        self.assertGreater(diag["stderr_bytes"], 0)
        self.assertNotIn("synthetic diagnostic", str(diag))

    def test_timeout_reconciled_without_relaunch(self):
        observe = self.bridge.poll
        with mock.patch.object(self.bridge, "poll", return_value={"state": "UNKNOWN"}), \
                mock.patch.object(self.bridge, "reconcile", side_effect=observe), \
                mock.patch.object(self.bridge, "start", wraps=self.bridge.start) as start:
            _, _, summary = self._run_fake_cli("flushed", timeout=1)
        start.assert_called_once()
        self.assertEqual(summary["polls"][-1]["status"], "UNCERTAIN")
        self.assertEqual(summary["final_status"], "TIMEOUT")
        self.assertFalse(summary["reconcile"]["data"]["replay_allowed"])

    def test_voluntary_exit_124_is_not_timeout(self):
        _, _, summary = self._run_fake_cli("explicit124")
        poll = summary["polls"][-1]
        self.assertEqual(poll["reason_code"], "PROCESS_EXITED_NONZERO")
        self.assertIs(summary["collect_artifacts"]["data"]["process_observation"]["timed_out"], False)

    def test_pipeline_result_ready_agent_runtime_and_model_only(self):
        _, _, summary = self._run_fake_cli("ok", execution_mode="agent_runtime")
        self.assertEqual(summary["final_status"], "RESULT_READY", summary)
        self.assertEqual(summary["collect_artifacts"]["status"], "RESULT_READY")

        _, _, mo_summary = self._run_fake_cli(
            "model_only_ok",
            model="hy4flash",
            execution_mode="model_only",
            expected_artifacts=[{
                "path": "client_report.json",
                "schema": "agenthub.client-report/1",
                "required": True,
            }],
        )
        self.assertEqual(mo_summary["final_status"], "RESULT_READY", mo_summary)
        self.assertEqual(mo_summary["collect_artifacts"]["status"], "RESULT_READY")

    def test_nonzero_exit_preserves_quota_auth_and_permission_denial(self):
        _, _, quota_summary = self._run_fake_cli("quota_nonzero")
        self.assertEqual(quota_summary["final_status"], "BLOCKED", quota_summary)
        self.assertEqual(quota_summary["polls"][-1]["reason_code"], "CLIENT_QUOTA_EXHAUSTED")

        _, _, auth_summary = self._run_fake_cli("auth_nonzero")
        self.assertEqual(auth_summary["final_status"], "MANUAL_REQUIRED", auth_summary)
        self.assertEqual(auth_summary["polls"][-1]["reason_code"], "CLIENT_AUTH_REQUIRED")

        _, _, perm_summary = self._run_fake_cli("permission_denied")
        self.assertEqual(perm_summary["final_status"], "MANUAL_REQUIRED", perm_summary)
        self.assertEqual(perm_summary["polls"][-1]["reason_code"], "CLIENT_PERMISSION_REQUIRED")

    def test_cancel_through_host_broker_forbids_replay(self):
        config = {
            "client_id": "workbuddy-cn",
            "adapter_id": "workbuddy-cn-headless-adapter",
            "enabled": True,
            "test_only": True,
            "preflight_approved": True,
            "real_mode": False,
            "executable": sys.executable,
            "executable_sha256": sha256_file(sys.executable),
            "argv_prefix": [str(self.script), "sleep"],
            "model": "deepseek-v4.1-flash",
            "timeout_seconds": 30,
            "max_launches": 1,
        }
        adapter = WorkBuddyHeadlessAdapter(config, self.bridge, self.base / "state-cancel")
        task = make_task(task_id="T-WB-CAN", run_id="R-WB-CAN", prompt="sleep", answer=1, client_id="workbuddy-cn")
        task["real_mode"] = False
        adapter.prepare(task)
        started = adapter.start(task)
        self.assertIn(started["status"], {"RUNNING", "PREPARED"}, started)
        cancelled = adapter.cancel(task)
        self.assertEqual(cancelled["status"], "CANCELLED", cancelled)
        replay = adapter.start(task)
        self.assertEqual(replay["status"], "CANCELLED", replay)
        self.assertEqual(replay["reason_code"], "IDEMPOTENT_REPLAY", replay)
        self.assertEqual(replay["budget"]["consumed"], 1, replay)
        self.assertEqual(replay["budget"]["available"], 0, replay)
        adapter.cleanup(task)

    def test_timeout_with_and_without_auth_error(self):
        config = {
            "client_id": "workbuddy-cn",
            "adapter_id": "workbuddy-cn-headless-adapter",
            "enabled": True,
            "real_mode": True,
            "real_preflight_approved": True,
            "executable": sys.executable,
            "executable_sha256": sha256_file(sys.executable),
            "argv_prefix": [str(self.script), "ok"],
            "model": "deepseek-v4.1-flash",
            "timeout_seconds": 15,
            "max_launches": 1,
        }
        adapter = WorkBuddyHeadlessAdapter(config, self.bridge, self.base / "state-timeout")
        task = make_task(task_id="T-WB-TO", run_id="R-WB-TO", prompt="compute", answer=42, client_id="workbuddy-cn")
        adapter.prepare(task)
        run_root = adapter._run_root(task)
        stdout_path = run_root / "stdout.log"
        stdout_path.write_text(
            _jsonl(_init_event(session_id="wb-to-1"),
                   _assistant_text("Authentication required; please use /login")),
            encoding="utf-8",
        )
        state = adapter._state_for(task)
        state.update(launch={"stdout_path": str(stdout_path)})
        timeout_env = adapter._envelope_for_state("poll", state, status="TIMEOUT", reason_code="TIMEOUT")
        with mock.patch("agenthub_workers.base.CliWorkerAdapter.poll", return_value=timeout_env):
            polled = adapter.poll(task)
        self.assertEqual(polled["status"], "MANUAL_REQUIRED")
        self.assertEqual(polled["reason_code"], "CLIENT_AUTH_REQUIRED")
        self.assertEqual(polled["session_id"], "wb-to-1")

        # Generic timeout without auth marker remains TIMEOUT.
        adapter2 = WorkBuddyHeadlessAdapter(config, self.bridge, self.base / "state-timeout-plain")
        task2 = make_task(task_id="T-WB-TO2", run_id="R-WB-TO2", prompt="compute", answer=42, client_id="workbuddy-cn")
        adapter2.prepare(task2)
        stdout_path2 = adapter2._run_root(task2) / "stdout.log"
        stdout_path2.write_text(_jsonl(_init_event(session_id="wb-to-2")), encoding="utf-8")
        state2 = adapter2._state_for(task2)
        state2.update(launch={"stdout_path": str(stdout_path2)})
        timeout_env2 = adapter2._envelope_for_state("poll", state2, status="TIMEOUT", reason_code="TIMEOUT")
        with mock.patch("agenthub_workers.base.CliWorkerAdapter.poll", return_value=timeout_env2):
            polled2 = adapter2.poll(task2)
        self.assertEqual(polled2["status"], "TIMEOUT")


class TestWorkBuddyCnReadinessAndCanaryPlan(unittest.TestCase):
    def test_loopback_proxy_probe_and_non_loopback_rejection(self):
        rejected = probe_local_openai_models("http://example.com:8790")
        self.assertFalse(rejected["reachable"])
        self.assertEqual(rejected["reason_code"], "NON_LOOPBACK_ENDPOINT_REJECTED")
        self.assertFalse(rejected["supports_agent_file_edit"])

        payload = {
            "object": "list",
            "data": [
                {"id": "deepseek-v4.1-flash", "object": "model", "owned_by": "workbuddy"},
                {"id": "hy4flash", "object": "model", "owned_by": "workbuddy"},
            ],
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                if self.path == "/v1/models":
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, fmt, *args):
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            res = probe_local_openai_models("http://127.0.0.1:%d" % port)
        finally:
            server.shutdown()
            server.server_close()

        self.assertTrue(res["reachable"], res)
        self.assertEqual(res["execution_form"], "model_only")
        self.assertFalse(res["supports_agent_file_edit"])
        self.assertFalse(res["credentials_used"])
        self.assertFalse(res["zero_cost_assumed"])
        self.assertEqual(res["models"], ["deepseek-v4.1-flash", "hy4flash"])

        matched = match_candidate_models(res["models"], ["hy4flash", "deepseek-v4.1-flash", "missing-model"])
        self.assertEqual(matched["matched"], ["hy4flash", "deepseek-v4.1-flash"])
        self.assertEqual(matched["missing"], ["missing-model"])
        self.assertFalse(matched["all_matched"])
        self.assertFalse(matched["zero_cost_assumed"])

    def test_readiness_assessment_and_canary_plans(self):
        with tempfile.TemporaryDirectory(prefix="wb-ready-") as td:
            root = Path(td) / "WorkBuddy"
            _make_fake_install(root, version="5.13.1")
            report = assess_workbuddy_cn_readiness(
                install_root=root,
                node_executable=sys.executable,
                probe_proxy=False,
            )
            self.assertIs(report["default_enabled"], False)
            self.assertEqual(report["real_status"], "NOT_PROVEN")
            self.assertTrue(report["owner_approval_required"])
            self.assertTrue(report["routes"]["official_headless_cli"]["available"])
            self.assertTrue(report["routes"]["official_headless_cli"]["supports_agent_file_edit"])
            self.assertFalse(report["routes"]["acp"]["available"])
            self.assertFalse(report["routes"]["local_http_proxy"]["supports_agent_file_edit"])

            mo_plan = build_canary_plan(
                model="hy4flash",
                execution_form="model_only",
                cli_discovery=report["cli_discovery"],
            )
            self.assertTrue(mo_plan["owner_approval_required"])
            self.assertFalse(mo_plan["approved"])
            self.assertEqual(mo_plan["budget"]["max_launches"], 1)
            self.assertEqual(mo_plan["budget"]["retry"], "FORBIDDEN")
            self.assertFalse(mo_plan["cost_policy"]["paid_fallback"])
            self.assertFalse(mo_plan["cost_policy"]["zero_cost_assumed"])
            self.assertEqual(mo_plan["security_boundaries"]["tools"], "")

            ar_plan = build_canary_plan(
                model="deepseek-v4.1-flash",
                execution_form="agent_runtime",
                cli_discovery=report["cli_discovery"],
            )
            self.assertEqual(ar_plan["security_boundaries"]["tools"], "Read,Edit,Write")
            self.assertEqual(ar_plan["security_boundaries"]["permission_mode"], "default")
            self.assertFalse(ar_plan["security_boundaries"]["bypasses_permissions"])

            with self.assertRaises(ValueError):
                build_canary_plan(model="UNKNOWN", execution_form="model_only")


if __name__ == "__main__":
    unittest.main()

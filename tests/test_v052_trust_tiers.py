"""Offline security and ergonomics tests for trust-root and three-tier authorization."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agenthub_workers import (
    agenthub_mcp as mcp,
    fs_security,
    host_trust,
    owner_lease,
    provider_cli as cli,
    trust_policy,
)
from agenthub_workers.broker_port import HostLaunchBrokerPort, build_launch_request


# R17-D05: advisor routes fail closed on an unmeasured quota; pin a measured
# healthy pool so the tier tests do not depend on the build machine.
_HEALTHY_QUOTA = {
    "status": "ok",
    "gemini": {"remaining_pct": 90.0},
    "claude_gpt": {"remaining_pct": 90.0},
}


class _DummyBroker:
    is_host_broker = True
    supports_real_mode = True
    test_only = False

    def doctor(self):
        return {
            "status": "READY",
            "reason_code": "OK",
            "trust_profile": "LOCAL_TRUSTED_OWNER",
            "execution_mode": "LOCAL_TRUSTED_OWNER",
            "isolation_claim": "LOCAL_OWNER_JOB_LIFECYCLE_NOT_A_SANDBOX",
            "test_only": False,
            "protocol_test_only": False,
            "host_fact_verification": "VERIFIED",
            "key_provider_kind": "windows_dpapi" if os.name == "nt" else "posix_mode0600_local",
        }


def _provision_trust(data_root: Path) -> None:
    backend = "windows-job" if os.name == "nt" else "posix-process-group"
    ack = host_trust.expected_acknowledgement(backend)
    host_trust.provision_local_owner_trust(
        data_root=data_root,
        backend=backend,
        allowed_providers=["antigravity-cli", "codex"],
        acknowledgement=ack,
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(proj: Path) -> None:
    proj.mkdir(parents=True, exist_ok=True)
    _git(proj, "init")
    _git(proj, "config", "user.email", "test@example.com")
    _git(proj, "config", "user.name", "Test User")
    (proj / "src").mkdir()
    (proj / "src" / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    _git(proj, "add", ".")
    _git(proj, "commit", "-m", "init")
    (proj / "src" / "main.py").write_text("def main():\n    return 2\n", encoding="utf-8")


class TrustRootThreeTierTests(unittest.TestCase):
    def test_trust_root_cli_tty_and_signature_tamper(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            workspace = root / "Projects"
            workspace.mkdir()

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root):
                _provision_trust(data_root)

                # add requires interactive TTY (non-test-harness)
                with patch.object(sys.stdin, "isatty", return_value=False):
                    with self.assertRaises(PermissionError) as caught:
                        cli.cmd_trust_root(SimpleNamespace(
                            trust_root_cmd="add",
                            dir=str(workspace),
                            provider=["antigravity-cli"],
                            auto_allow_model=None,
                            daily_limit=50,
                            no_tier0=False,
                            no_tier1=False,
                            test_harness=False,
                        ))
                    self.assertIn("TTY_REQUIRED", str(caught.exception))

                # list is strictly read-only and works in non-TTY
                with patch.object(sys.stdin, "isatty", return_value=False):
                    lst0 = cli.cmd_trust_root(SimpleNamespace(trust_root_cmd="list"))
                    self.assertTrue(lst0["ok"])
                    self.assertEqual(lst0["trust_roots"], [])

                # add succeeds with test_harness/TTY and persists permanently
                added = cli.cmd_trust_root(SimpleNamespace(
                    trust_root_cmd="add",
                    dir=str(workspace),
                    provider=["antigravity-cli"],
                    auto_allow_model=None,
                    daily_limit=50,
                    no_tier0=False,
                    no_tier1=False,
                    test_harness=True,
                ))
                self.assertTrue(added["ok"])
                lst1 = cli.cmd_trust_root(SimpleNamespace(trust_root_cmd="list"))
                self.assertEqual(len(lst1["trust_roots"]), 1)
                self.assertTrue(lst1["trust_roots"][0]["verified"])

                # Tampering with root_dir invalidates Ed25519 signature -> fails closed
                store_path = trust_policy.trust_roots_path(data_root)
                doc = json.loads(store_path.read_text(encoding="utf-8"))
                doc["roots"][0]["daily_auto_limit"] = 999
                store_path.write_text(json.dumps(doc), encoding="utf-8")
                lst_tampered = cli.cmd_trust_root(SimpleNamespace(trust_root_cmd="list"))
                self.assertFalse(lst_tampered["trust_roots"][0]["verified"])
                matched, err = trust_policy.match_trust_root(workspace / "sub", data_root=data_root)
                self.assertIsNone(matched)
                self.assertIsNone(err)

                # remove cleans up
                rm = cli.cmd_trust_root(SimpleNamespace(
                    trust_root_cmd="remove",
                    dir=str(workspace),
                    all=False,
                    test_harness=True,
                ))
                self.assertEqual(rm["removed"], 1)

    def test_tier0_tier1_auto_allow_and_tier2_blocks(self):
        from l01 import bridge, runtime_probe

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            trusted = root / "Projects"
            subproj = trusted / "embedded_lib"
            outside = root / "Projects_evil" / "other"
            _init_git_repo(subproj)
            outside.mkdir(parents=True)

            fake_exe = root / "agy.exe"
            fake_exe.write_bytes(b"agy-binary")
            sha = hashlib.sha256(fake_exe.read_bytes()).hexdigest()
            discover_ok = {"installed": True, "executable": str(fake_exe), "sha256": sha, "pin_ok": True}

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root), \
                    patch.object(cli, "_discover_antigravity_readonly", return_value=discover_ok), \
                    patch.object(cli, "get_provider_override", return_value={"executable": str(fake_exe), "executable_sha256": sha}), \
                    patch("agenthub_workers.agy_quota.get_live_quota", return_value=_HEALTHY_QUOTA), \
                    patch.object(runtime_probe, "valid", return_value=True):
                _provision_trust(data_root)
                troot = trust_policy.add_trust_root(
                    trusted,
                    providers=["antigravity-cli"],
                    auto_allow_models=["claude-sonnet-5-5-medium", "gemini-4-hydrogen-medium"],
                    daily_auto_limit=2,
                    data_root=data_root,
                )

                # 1. Tier 0: fresh subproject inside trust-root with NO owner_lease or worker_policy.json
                chk_t0 = mcp.call_tool("ah_authorize_check", {
                    "project": str(subproj),
                    "provider": "antigravity-cli",
                    "model": "claude-sonnet-5-5-medium",
                })["structuredContent"]
                self.assertTrue(chk_t0["authorized"])
                self.assertEqual(chk_t0["auth_tier"], trust_policy.TIER_0)
                self.assertEqual(chk_t0["auth_source"], "trust_root")

                # ah_review_git_diff succeeds in non-TTY via Tier 0 without per-project authorize
                def fake_execute_step(req):
                    out = subproj / "outputs" / "review_report.md"
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("# Review\nNo High/Medium/Low findings.\n", encoding="utf-8")
                    return {
                        "status": "RESULT_READY",
                        "reason_code": "OK",
                        "reported_model": req["model"],
                        "model_match": True,
                        "artifacts": [{"path": "outputs/review_report.md", "sha256": "a" * 64, "bytes": 38}],
                    }

                with patch.object(sys.stdin, "isatty", return_value=False), \
                        patch.object(bridge, "execute_step", side_effect=fake_execute_step):
                    rev = mcp.call_tool("ah_review_git_diff", {
                        "project": str(subproj),
                        "provider": "antigravity-cli",
                        "model": "claude-sonnet-5-5-medium",
                    })["structuredContent"]
                self.assertTrue(rev["ok"])
                self.assertEqual(rev["status"], "RESULT_READY")
                self.assertEqual(rev["auth_tier"], trust_policy.TIER_0)
                self.assertEqual(rev["auth_source"], "trust_root")

                # 2. Tier 1: routine coding inside trust-root admitted in non-TTY HostLaunchBrokerPort
                cwd = subproj / "work"
                cwd.mkdir(parents=True, exist_ok=True)
                req_t1 = build_launch_request(
                    {"client_id": "antigravity-cli", "task_id": "t1", "plan_id": "p1",
                     "step_id": "s1", "run_id": "r1", "attempt_id": "att-t1",
                     "model": "gemini-4-hydrogen-medium", "operation_kind": "coding"},
                    adapter_id="antigravity-cli-adapter", argv=["agy"], cwd=str(cwd), env={},
                    timeout_seconds=10, prompt_sha256="0" * 64, input_manifest_sha256="1" * 64,
                    budget={"unit": "launches", "max_launches": 1},
                    execution_tier="LOCAL_TRUSTED_OWNER",
                )
                port = HostLaunchBrokerPort(_DummyBroker(), data_root=data_root)
                with patch.object(sys.stdin, "isatty", return_value=False):
                    admitted = port._admit(req_t1)
                    self.assertTrue(admitted["report"]["ready"])

                # Audit log recorded
                audit_file = trust_policy.audit_log_path(data_root)
                self.assertTrue(audit_file.is_file())
                self.assertIn("BROKER_AUTO_ALLOW", audit_file.read_text(encoding="utf-8"))

                # 3. Tier 2: outside trust-root (including prefix collision Projects_evil) -> BLOCKED
                chk_out = mcp.call_tool("ah_authorize_check", {
                    "project": str(outside),
                    "provider": "antigravity-cli",
                    "model": "claude-sonnet-5-5-medium",
                })["structuredContent"]
                self.assertFalse(chk_out["authorized"])
                self.assertEqual(chk_out["auth_tier"], trust_policy.TIER_2)

                req_out = build_launch_request(
                    {"client_id": "antigravity-cli", "task_id": "t2", "plan_id": "p2",
                     "step_id": "s2", "run_id": "r2", "attempt_id": "att-t2",
                     "model": "gemini-4-hydrogen-medium", "operation_kind": "coding"},
                    adapter_id="antigravity-cli-adapter", argv=["agy"], cwd=str(outside), env={},
                    timeout_seconds=10, prompt_sha256="0" * 64, input_manifest_sha256="1" * 64,
                    budget={"unit": "launches", "max_launches": 1},
                    execution_tier="LOCAL_TRUSTED_OWNER",
                )
                with patch.object(sys.stdin, "isatty", return_value=False):
                    with self.assertRaises(Exception) as caught:
                        port._admit(req_out)
                    self.assertEqual(getattr(caught.exception, "code", None), "TTY_REQUIRED")

                # 4. Tier 2: heavy/unlisted model -> BLOCKED
                chk_heavy = mcp.call_tool("ah_authorize_check", {
                    "project": str(subproj),
                    "provider": "antigravity-cli",
                    "model": "gemini-4-hydrogen-high",
                })["structuredContent"]
                self.assertFalse(chk_heavy["authorized"])
                self.assertEqual(chk_heavy["auth_tier"], trust_policy.TIER_2)
                self.assertEqual(chk_heavy["reason_code"], "MODEL_REQUIRES_TIER2_TTY")

                # 5. Tier 2: high-risk operations (sensitive file, protected path, remote_push, git push)
                ev_sens = trust_policy.evaluate_tiered_authorization(
                    project=subproj, provider="antigravity-cli", model="gemini-4-hydrogen-medium",
                    operation_kind="coding", inputs=[".env"], data_root=data_root,
                )
                self.assertFalse(ev_sens["auto_allowed"])
                self.assertEqual(ev_sens["reason_code"], "HIGH_RISK_OPERATION_REQUIRES_TTY")

                ev_prot = trust_policy.evaluate_tiered_authorization(
                    project=subproj, provider="antigravity-cli", model="gemini-4-hydrogen-medium",
                    operation_kind="coding", expected_artifacts=["tests/test_x.py"], data_root=data_root,
                )
                self.assertFalse(ev_prot["auto_allowed"])
                self.assertEqual(ev_prot["reason_code"], "HIGH_RISK_OPERATION_REQUIRES_TTY")

                ev_push = trust_policy.evaluate_tiered_authorization(
                    project=subproj, provider="antigravity-cli", model="gemini-4-hydrogen-medium",
                    operation_kind="coding", command_text="git push origin main", data_root=data_root,
                )
                self.assertFalse(ev_push["auto_allowed"])
                self.assertEqual(ev_push["reason_code"], "HIGH_RISK_OPERATION_REQUIRES_TTY")

                # 6. Tier 2: daily budget exhaustion (limit=2; 1 already used by ah_review_git_diff)
                trust_policy.consume_daily_budget(
                    troot["root_id"], 2,
                    project=subproj, provider="antigravity-cli",
                    model="gemini-4-hydrogen-medium", tier="TIER_1", operation_kind="coding",
                    data_root=data_root,
                )
                chk_exhausted = mcp.call_tool("ah_authorize_check", {
                    "project": str(subproj),
                    "provider": "antigravity-cli",
                    "model": "claude-sonnet-5-5-medium",
                })["structuredContent"]
                self.assertFalse(chk_exhausted["authorized"])
                self.assertEqual(chk_exhausted["reason_code"], "DAILY_AUTO_LIMIT_EXHAUSTED")

    def test_traversal_and_symlink_junction_escape_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            trusted = root / "Projects"
            trusted.mkdir()
            outside = root / "OutsideSecret"
            outside.mkdir()

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root):
                _provision_trust(data_root)
                trust_policy.add_trust_root(trusted, providers=["antigravity-cli"], data_root=data_root)

                # 1. '..' traversal escaping outside trust-root
                trav_path = str(trusted / "app" / ".." / ".." / "OutsideSecret")
                ev_trav = trust_policy.evaluate_tiered_authorization(
                    project=trav_path,
                    provider="antigravity-cli",
                    model="claude-sonnet-5-5-medium",
                    operation_kind="readonly_review",
                    data_root=data_root,
                )
                self.assertFalse(ev_trav["auto_allowed"])
                self.assertEqual(ev_trav["reason_code"], "PATH_TRAVERSAL_REFUSED")

                # 2. Symlink / Windows NTFS junction inside trust-root pointing outside
                link_dir = trusted / "linked_escape"
                created_link = False
                try:
                    os.symlink(str(outside), str(link_dir), target_is_directory=True)
                    created_link = True
                except OSError:
                    if os.name == "nt":
                        res = subprocess.run(
                            ["cmd", "/c", "mklink", "/J", str(link_dir), str(outside)],
                            capture_output=True,
                            text=True,
                        )
                        created_link = res.returncode == 0
                if created_link:
                    ev_link = trust_policy.evaluate_tiered_authorization(
                        project=link_dir,
                        provider="antigravity-cli",
                        model="claude-sonnet-5-5-medium",
                        operation_kind="readonly_review",
                        data_root=data_root,
                    )
                    self.assertFalse(ev_link["auto_allowed"])
                    self.assertEqual(ev_link["reason_code"], "TRUST_ROOT_SYMLINK_ESCAPE")

    def test_explicit_lease_backward_compatible_outside_trust_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            outside_proj = root / "Standalone"
            outside_proj.mkdir()

            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root):
                _provision_trust(data_root)
                owner_lease.grant_lease(outside_proj, providers=["antigravity-cli"], hours=8, data_root=data_root)
                req = build_launch_request(
                    {"client_id": "antigravity-cli", "task_id": "t3", "plan_id": "p3",
                     "step_id": "s3", "run_id": "r3", "attempt_id": "att-t3"},
                    adapter_id="antigravity-cli-adapter", argv=["agy"], cwd=str(outside_proj), env={},
                    timeout_seconds=10, prompt_sha256="0" * 64, input_manifest_sha256="1" * 64,
                    budget={"unit": "launches", "max_launches": 1},
                    execution_tier="LOCAL_TRUSTED_OWNER",
                )
                port = HostLaunchBrokerPort(_DummyBroker(), data_root=data_root)
                with patch.object(sys.stdin, "isatty", return_value=False):
                    admitted = port._admit(req)
                    self.assertTrue(admitted["report"]["ready"])

    def test_assert_no_links_in_chain_allows_root_equal_target(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            data_root = root / "data"
            repo = root / "SingleRepo"
            sub = repo / "src"
            sub.mkdir(parents=True)

            # root == target should succeed without checking containment(root, target.parent)
            fs_security.assert_no_links_in_chain(repo, repo, code="TRUST_ROOT_SYMLINK_ESCAPE")
            # strictly under root should succeed
            fs_security.assert_no_links_in_chain(repo, sub, code="TRUST_ROOT_SYMLINK_ESCAPE")
            # outside root should still raise
            with self.assertRaises(fs_security.PathSafetyError) as ctx:
                fs_security.assert_no_links_in_chain(repo, root, code="TRUST_ROOT_SYMLINK_ESCAPE")
            self.assertEqual(ctx.exception.code, "TRUST_ROOT_SYMLINK_ESCAPE")

            # Single-repo trust root evaluated on the repo root itself should be auto-allowed
            with patch.dict(os.environ, {"AGENTHUB_DATA_ROOT_MODE": "test", "AGENTHUB_TEST_DATA_ROOT": str(data_root)}), \
                    patch("agenthub_data_root.resolve", return_value=data_root), \
                    patch("agenthub_workers.host_trust._resolve_data_root", return_value=data_root):
                _provision_trust(data_root)
                trust_policy.add_trust_root(repo, data_root=data_root)
                ev = trust_policy.evaluate_tiered_authorization(
                    project=repo,
                    provider="antigravity-cli",
                    model="claude-sonnet-5-5-medium",
                    operation_kind="readonly_review",
                    data_root=data_root,
                )
                self.assertTrue(ev["auto_allowed"])
                self.assertEqual(ev["reason_code"], "OK")


if __name__ == "__main__":
    unittest.main()

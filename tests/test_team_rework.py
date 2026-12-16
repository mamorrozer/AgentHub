"""One pre-authorized correction after a confirmed business rejection."""
import hashlib
import json
from pathlib import Path
import unittest
from zipfile import ZipFile

from tests import test_engineering_team as team


class ReworkTests(unittest.TestCase, team.E05Case):
    setUp = team.E05Case.setup
    setup_team = team.HostTeamTests.setup_team
    cli = team.HostTeamTests.cli

    def fixture(self, *, wrong_again=False, swap=True):
        planner = team.PLANNER.replace('    return {"assignments": {', '''
    if context.get("feedback") and SWAP:
        assert context["feedback"]["check"] == "constants"
        return {"assignments":{
            "left":{"objective":"preserve reviewed documentation","paths":[schema["guide"]]},
            "right":{"objective":"rederive constants from schema","paths":[schema["module"]]}}}
    return {"assignments": {'''.replace("SWAP", str(swap)))
        left = team.RIGHT.replace("    import json", '''
    import json
    if not context.get("feedback"):
        return {"api/status.py":"CLOSED = 10\\nREADY = 20\\n"}''')
        right = team.RIGHT.replace("    import json", '''
    import json
    if context.get("feedback"):
        return {"api/status.py": WRONG}'''.replace("WRONG", repr(
            "CLOSED = 10\nREADY = 20\n" if wrong_again else "CLOSED = 20\nREADY = 10\n")))
        service = self.setup_team(planner=planner, left=left, right=right)
        self.team["review_rework"] = dict(max_launches=4, owners={"constants": "left"})
        self.config_path.write_text(json.dumps(self.config.raw))
        return service

    def cycle(self):
        result = self.supervisor()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_failed_job_stays_failed_and_new_assignment_is_reviewed(self):
        service = self.fixture()
        key = service.submit(self.job_spec)["job_id"]
        service.disconnect(key, session_id="session-1")
        self.cycle()
        parent = service.status(key)
        self.assertEqual(parent["state"], "FAILED")
        self.assertFalse(service.verify(key)["verified"])
        self.assertEqual(parent["units"][-1]["state"], "FAILED")
        self.cycle()
        self.cycle()
        child = service.status(key)["correction_id"]
        self.assertNotEqual(key, child)
        self.assertEqual(service.status(child)["deadline_epoch"], parent["deadline_epoch"])
        fixed = service.status(child)
        self.assertEqual(fixed["rework_of"], key)
        self.assertTrue(service.verify(child)["verified"], fixed["state"])
        self.assertEqual(service.status(key)["state"], "FAILED")
        self.assertEqual(self.store.list_tasks()["returned"], 2)
        self.assertEqual(len({u["launch_id"] for u in parent["units"]+fixed["units"]}), 8)
        archive = self.root/"fixed.zip"
        rc, report = self.cli("--resume", key, "--out", archive)
        self.assertEqual(rc, 0, report)
        self.assertEqual(report["job_id"], child)
        with ZipFile(archive) as z:
            m = json.loads(z.read("manifest.json"))
            self.assertEqual(m["rework_of"], key)
            review = json.loads(z.read("artifacts/review/review.json"))
            self.assertEqual(review["feedback"]["check"], "constants")
            self.assertEqual(review["feedback"]["prior_result_sha256"], self.store.task(key)["result_sha256"])
            self.assertEqual(review["checks"]["constants"]["actual"], {"CLOSED":20, "READY":10})
            plan = json.loads(z.read("artifacts/plan/plan.json"))
            self.assertEqual(plan["assignments"]["right"]["paths"], ["api/status.py"])

    def test_failed_correction_never_creates_third_job(self):
        service = self.fixture(wrong_again=True)
        key = service.submit(self.job_spec)["job_id"]
        for _ in range(4):
            self.cycle()
        child = service.status(key)["correction_id"]
        self.assertEqual(service.status(child)["state"], "FAILED")
        self.assertFalse(service.verify(child)["verified"])
        self.assertEqual(self.store.list_tasks()["returned"], 2)

    def test_missing_reassignment_stops_at_planner(self):
        service = self.fixture(swap=False)
        key = service.submit(self.job_spec)["job_id"]
        for _ in range(3):
            self.cycle()
        view = service.status(service.status(key)["correction_id"])
        self.assertEqual(view["state"], "FAILED")
        self.assertEqual([u["unit_id"] for u in view["units"] if u["launch_id"]], ["plan"])

    def test_drift_after_failure_cannot_authorize_correction(self):
        service = self.fixture()
        key = service.submit(self.job_spec)["job_id"]
        self.cycle()
        bad = self.root / "async_jobs" / key / "job_result.json"
        self.assertEqual(hashlib.sha256(bad.read_bytes()).hexdigest(), self.store.task(key)["result_sha256"])
        bad.write_bytes(b"{}")
        for _ in range(2):
            self.cycle()
        self.assertFalse(service.status(key).get("correction_id"))
        self.assertEqual(service.status(key)["correction_refusal"]["reason"], "CORRECTION_REFUSED")
        self.assertEqual(sum(r["action"] == "correction_refused" for r in self.store.events(key)), 1)
        self.assertEqual(self.store.list_tasks()["returned"], 1)

    def test_two_supervisors_only_admit_one_replacement(self):
        import subprocess
        from tests.e05_harness import ROOT
        service = self.fixture()
        key = service.submit(self.job_spec)["job_id"]
        self.cycle()
        children = []
        for _ in range(2):
            child = subprocess.Popen(self.supervisor_argv(lease=5), cwd=ROOT, env=self.env(),
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            children.append(child)
            self.addCleanup(self.stop, child)
        for child in children:
            _, stderr = child.communicate(timeout=45)
            self.assertEqual(child.returncode, 0, stderr)
        self.assertEqual(self.store.list_tasks()["returned"], 2)
        child = service.status(key)["correction_id"]
        self.assertTrue(service.verify(child)["verified"])
        self.assertEqual(self.store.task(child)["approval_expires_at"], self.store.task(key)["approval_expires_at"])

    def test_no_authority_injection_or_new_review_limit(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        service = self.fixture()
        key = service.submit(self.job_spec)["job_id"]
        self.cycle()
        with self.assertRaises(AsyncJobError):
            service.rework(key, self.job_spec)
        self.team["review_rework"]["max_launches"] = 5
        self.config_path.write_text(json.dumps(self.config.raw))
        self.cycle()
        self.assertEqual(self.store.list_tasks()["returned"], 1)

    def test_cli_follows_rework_with_live_supervisor(self):
        self.fixture()
        host = self.supervisor(serve=True)
        self.addCleanup(self.stop, host)
        out = self.root / "live.zip"
        rc, result = self.cli(self.job_spec["goal"], "--wait", 30, "--out", out)
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["state"], "COMPLETED")
        self.assertTrue(out.is_file())
        self.assertEqual(self.store.task(result["rework_of"])["state"], "FAILED")
        self.assertEqual(result["provider_requests"], 0)

    def test_rework_must_not_activate_for_missing_review_proof(self):
        service = self.setup_team(review='def run(context): return {"passed": True}')
        self.team["review_rework"] = dict(max_launches=4, owners={"constants":"left"})
        self.config_path.write_text(json.dumps(self.config.raw))
        key = service.submit(self.job_spec)["job_id"]
        self.cycle()
        self.cycle()
        self.assertEqual(service.status(key)["state"], "FAILED")
        self.assertFalse(service.status(key).get("correction_eligible"))
        self.assertEqual(self.store.list_tasks()["returned"], 1)

    def test_wait_timeout_is_read_only_and_does_not_resubmit(self):
        service = self.fixture()
        key = service.submit(self.job_spec)["job_id"]
        self.cycle()
        rc, result = self.cli("--resume", key, "--wait", 0)
        self.assertEqual(rc, 2)
        self.assertEqual(result["reason_code"], "CORRECTION_PENDING")
        self.assertEqual(result["resume"], key)
        self.assertEqual(self.store.list_tasks()["returned"], 1)

    def test_text_diagnostic_alone_cannot_spend_correction_budget(self):
        from agenthub_orchestration.team_rework import rejection
        units = [dict(state="COMPLETED") for _ in range(3)]
        units.append(dict(state="FAILED", orchestration=dict(ext=dict(
            team_rejection="business mismatch: constants"))))
        self.assertIsNone(rejection(units, dict(owners={"constants":"left"})))

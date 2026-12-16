"""Offline, project-independent planner/implementer/reviewer protocol."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from tests.e05_harness import E05Case

PLANNER = '''
def run(context):
    import json
    schema = json.loads(context["files"]["schema.json"])
    if context["goal"] != schema["request"]:
        raise ValueError("unsupported goal")
    return {"assignments": {
        "left": {"objective": "Generate constants", "paths": [schema["module"]]},
        "right": {"objective": "Describe public keys", "paths": [schema["guide"]]},
    }}
'''
LEFT = '''
def run(context):
    import json
    values = json.loads(context["files"]["schema.json"])["values"]
    return {context["assignment"]["paths"][0]: "".join(
        f"{key} = {value}\\n" for key,value in sorted(values.items()))}
'''
RIGHT = '''
def run(context):
    import json
    values = json.loads(context["files"]["schema.json"])["values"]
    return {context["assignment"]["paths"][0]: "".join(
        f"- {key}: {value}\\n" for key,value in sorted(values.items()))}
'''
REVIEW = '''
def run(context):
    import ast, json
    schema = json.loads(context["files"]["schema.json"])
    tree = ast.parse(context["candidate"][schema["module"]])
    actual = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body}
    docs = context["candidate"][schema["guide"]].splitlines()
    return {"constants":{"expected": schema["values"], "actual": actual},
            "documentation":{"expected": sorted("- %s: %d" % item for item in schema["values"].items()),
                             "actual": docs}}
'''


def expected_hash(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


class HostTeamTests(unittest.TestCase, E05Case):
    setUp = E05Case.setup

    def setup_team(self, *, planner=PLANNER, left=LEFT, right=RIGHT, review=REVIEW):
        self.case = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.root.parent)))
        self.project = self.case / "project"
        files = self.project / "files"
        files.mkdir(parents=True)
        (self.project / "project.json").write_text(json.dumps(
            dict(schema="agenthub.n02.project/1", project_id=self.project_id)))
        self.job_spec = dict(project_id=self.project_id, goal="根据接口定义同步状态码和文档")
        schema = dict(request=self.job_spec["goal"], module="api/status.py", guide="docs/codes.md",
                      values={"READY": 10, "CLOSED": 20})
        (files / "schema.json").write_text(json.dumps(schema))
        (files / "docs").mkdir()
        (files / "docs/codes.md").write_bytes(b"old\n")
        services = []
        self.stubs = {}
        roles = {}
        for role, code in dict(plan=planner, left=left, right=right, review=review).items():
            path = self.case / (role + ".py")
            path.write_bytes(code.encode())
            self.stubs[role] = path
            provider = "synthetic." + role
            roles[role] = provider
            services.append(dict(provider=provider, model="offline-" + role,
                                 service_id="synthetic.service." + role,
                                 worker=dict(kind="python_stub", script=str(path),
                                             sha256=hashlib.sha256(path.read_bytes()).hexdigest())))
        self.manifest = self.case / "team.json"
        self.manifest.write_text(json.dumps(dict(schema="agenthub.e03.synthetic-host/1",
            project=str(self.project), data_root=str(self.root), synthetic=True, tier="TEST_ONLY",
            services=services)))
        self.team = dict(manifest=str(self.manifest), sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest(),
                         inputs=["schema.json", "docs/codes.md"], outputs=["api/status.py", "docs/codes.md"],
                         roles=roles, checks={
                             "constants": expected_hash(schema["values"]),
                             "documentation": expected_hash(["- CLOSED: 20", "- READY: 10"])})
        self.config.projects[self.project_id] = self.project
        self.config.raw["projects"][self.project_id] = dict(root=str(self.project), synthetic_team=self.team)
        self.config_path.write_text(json.dumps(self.config.raw))
        return self.service()

    def test_goal_only_two_hosts_independent_review(self):
        self.setup_team()
        controller = self.mcp_process("personal.controller.mcp_server")
        worker = self.mcp_process("agenthub_workers.agenthub_mcp")
        for host in (controller, worker):
            self.addCleanup(self.stop, host)
            self.rpc(host, "initialize", {"protocolVersion": "2025-06-18"})

        def call(host, tool, **kw):
            return self.rpc(host, "tools/call", dict(name=tool, arguments=kw), 2)["result"]["structuredContent"]

        queued = call(controller, "agenthub_job_submit", job=self.job_spec)
        self.assertTrue(queued["ok"], queued)
        key = queued["job_id"]
        self.assertTrue(call(worker, "ah_job_submit", job=self.job_spec)["duplicate"])
        self.stop(controller)
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        status = call(worker, "ah_job_status", job_id=key)
        self.assertEqual(status["state"], "COMPLETED", [(u["unit_id"], u["reason_code"]) for u in status["units"]])
        self.assertEqual(status["provider_requests"], 0)
        self.assertEqual(len({u["attempt_id"] for u in status["units"]}), 4)
        for unit in status["units"]:
            role = unit["unit_id"]
            self.assertEqual(unit["worker"], self.team["roles"][role])
            self.assertEqual(unit["model"], "offline-" + role)
            self.assertEqual(unit["orchestration"]["ext"]["team"]["role"], role)
        self.assertTrue(call(worker, "ah_job_verify", job_id=key)["verified"])
        items = {x["name"]: Path(x["path"]) for x in call(worker, "ah_job_collect", job_id=key)["artifacts"]}
        with ZipFile(items["review/candidate.zip"]) as archive:
            self.assertEqual(archive.namelist(), ["api/status.py", "docs/codes.md", "schema.json"])
            self.assertEqual(archive.read("api/status.py"), b"CLOSED = 20\nREADY = 10\n")
            self.assertEqual(archive.read("docs/codes.md"), b"- CLOSED: 20\n- READY: 10\n")
        self.assertFalse((self.project / "files/api/status.py").exists())
        self.assertEqual((self.project / "files/docs/codes.md").read_bytes(), b"old\n")

    def test_no_role_replacement_or_incomplete_budget(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        service = self.setup_team()
        for override in (dict(units=[self.unit(inputs=())]), dict(max_launches=3),
                         dict(execution_tier="OWNER_ONLINE"), dict(synthetic_team=self.team)):
            with self.subTest(override=override), self.assertRaises(AsyncJobError):
                service.submit({**self.job_spec, **override})
        self.team["roles"]["review"] = self.team["roles"]["left"]
        with self.assertRaises(AsyncJobError):
            service.submit(self.job_spec)

    def test_profile_drift_after_submission(self):
        service = self.setup_team()
        key = service.submit(self.job_spec)["job_id"]
        self.stubs["review"].write_text(REVIEW + "\n# drift")
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        view = service.status(key)
        self.assertNotEqual(view["state"], "COMPLETED")
        self.assertFalse(any(unit["launch_id"] for unit in view["units"]))
        self.assertFalse(service.verify(key)["verified"])

    def refused(self, **overrides):
        from agenthub_orchestration.async_jobs import AsyncJobError
        service = self.setup_team(**overrides)
        key = service.submit(self.job_spec)["job_id"]
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        status = service.status(key)
        self.assertEqual(status["state"], "FAILED", [(u["unit_id"], u["state"]) for u in status["units"]])
        self.assertTrue(any((unit["orchestration"] or {}).get("ext", {}).get("team_rejection")
                            for unit in status["units"]))
        self.assertFalse(service.verify(key)["verified"])
        with self.assertRaises(AsyncJobError):
            service.collect(key)

    def test_conflicting_ownership(self):
        self.refused(planner=PLANNER.replace('schema["guide"]', 'schema["module"]'))

    def test_worker_outside_assignment(self):
        self.refused(left='def run(context): return {"schema.json":"junk"}')

    def test_independent_business_disagreement(self):
        self.refused(left='def run(context): return {"api/status.py":"CLOSED = 10\\nREADY = 20\\n"}')

    def test_self_reported_pass_cannot_replace_checks(self):
        self.refused(review='def run(context): return {"passed": True}')

    def test_wrong_matching_values_cannot_sign_off(self):
        self.refused(review="""def run(context):
    return {name: {"actual": 1, "expected": 1} for name in context["checks"]}""")

    def test_review_pin_cannot_change_after_admission(self):
        service = self.setup_team()
        key = service.submit(self.job_spec)["job_id"]
        self.team["checks"]["constants"] = expected_hash(1)
        self.config_path.write_text(json.dumps(self.config.raw))
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        view = service.status(key)
        self.assertEqual(view["state"], "BLOCKED")
        self.assertFalse(any(u["launch_id"] for u in view["units"]))

    def migration(self):
        directory = Path(__file__).parent / "fixtures/engineering_team"
        service = self.setup_team(**{
            arg: (directory / (role + ".py")).read_text(encoding="utf8")
            for arg, role in (("planner", "plan"), ("left", "left"),
                              ("right", "right"), ("review", "review"))})
        files = {"old.py": "# limit\nlimit = 42\nlabel = 'limit'\n",
                 "quota.py": "quota = 10\n", "unrelated.py": "rate = 5\n",
                 "a.json": '{"limit":42, "text":"limit"}\n', "b.json": '{"quota":10}\n'}
        for name, text in files.items():
            (self.project / "files" / name).write_bytes(text.encode())
        self.team.update(inputs=list(files), outputs=list(files), output_policy="subset",
                         checks={"semantics": expected_hash(True), "scope": expected_hash(True)})
        self.config_path.write_text(json.dumps(self.config.raw))
        return service, files

    def test_same_team_replans_by_goal_across_languages(self):
        service, original = self.migration()
        jobs = []
        for goal in ("将limit重命名为capacity", "rename quota to allowance"):
            jobs.append(service.submit({"project_id": self.project_id, "goal": goal})["job_id"])
        self.assertNotEqual(*jobs)
        for key, old, new, module, doc in (
                (jobs[0], "limit", "capacity", "old.py", "a.json"),
                (jobs[1], "quota", "allowance", "quota.py", "b.json")):
            if service.status(key)["state"] == "QUEUED":
                run = self.supervisor()
                self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(service.verify(key)["verified"], service.status(key)["state"])
            items = {x["name"]: Path(x["path"]) for x in service.collect(key)["artifacts"]}
            assignments = json.loads(items["plan/plan.json"].read_bytes())["assignments"]
            self.assertEqual(assignments["left"]["paths"], [module])
            self.assertEqual(assignments["right"]["paths"], [doc])
            report = json.loads(items["review/review.json"].read_bytes())
            self.assertEqual(report["changed"], sorted([module, doc]))
            with ZipFile(items["review/candidate.zip"]) as z:
                self.assertEqual(z.namelist(), sorted(original))
                for name, text in original.items():
                    if name == module:
                        self.assertEqual(z.read(name).decode(), text.replace(old+" =", new+" ="))
                    elif name == doc:
                        expected = json.loads(text)
                        expected[new] = expected.pop(old)
                        self.assertEqual(json.loads(z.read(name)), expected)
                    else:
                        self.assertEqual(z.read(name), text.encode())
                    self.assertEqual((self.project / "files" / name).read_bytes(), text.encode())

    def test_unknown_goal_does_not_become_a_noop_success(self):
        service, _ = self.migration()
        key = service.submit(dict(project_id=self.project_id, goal="make a release"))["job_id"]
        run = self.supervisor()
        self.assertEqual(run.returncode, 0, run.stderr)
        view = service.status(key)
        self.assertEqual(view["state"], "FAILED")
        self.assertEqual([u["unit_id"] for u in view["units"] if u["launch_id"]], ["plan"])
        self.assertFalse(service.verify(key)["verified"])

    def cli(self, *args, project=None):
        import subprocess
        import sys
        result = subprocess.run([sys.executable, "-B", "-m", "agenthub_orchestration.goal",
                                 "--project", project or self.project_id, *map(str, args)],
                                env=self.env(), capture_output=True, text=True, timeout=40)
        self.assertTrue(result.stdout, result.stderr)
        return result.returncode, json.loads(result.stdout)

    def test_cli_resume_verifies_and_never_replaces_existing_output(self):
        self.migration()
        bundle = self.case/"result.zip"
        rc, queued = self.cli("rename quota to allowance", "--wait", 0, "--out", bundle)
        self.assertEqual(rc, 2, queued)
        self.assertEqual(queued["reason_code"], "OBSERVATION_TIMEOUT")
        self.assertFalse(bundle.exists())
        key = queued["job_id"]
        result = self.supervisor()
        self.assertEqual(result.returncode, 0, result.stderr)
        rc, wrong = self.cli("--resume", key, "--out", bundle, project="unrelated-project")
        self.assertEqual(rc, 1)
        self.assertEqual(wrong["reason_code"], "PROJECT_OR_TIER_MISMATCH")
        self.assertFalse(bundle.exists())
        rc, completed = self.cli("--resume", key, "--out", bundle)
        self.assertEqual(rc, 0, completed)
        self.assertEqual(completed["bundle"]["sha256"], hashlib.sha256(bundle.read_bytes()).hexdigest())
        with ZipFile(bundle) as delivery:
            manifest = json.loads(delivery.read("manifest.json"))
            self.assertEqual(manifest["job_id"], key)
            self.assertEqual(len(manifest["units"]), 4)
            for item in manifest["artifacts"]:
                self.assertEqual(hashlib.sha256(delivery.read("artifacts/"+item["name"])).hexdigest(),
                                 item["sha256"])
        old = bundle.read_bytes()
        rc, refused = self.cli("--resume", key, "--out", bundle)
        self.assertEqual(rc, 1)
        self.assertEqual(refused["reason_code"], "NEW_ZIP_REQUIRED")
        self.assertEqual(bundle.read_bytes(), old)
        Path(completed["artifacts"][0]["path"]).write_bytes(b"changed")
        rc, refused = self.cli("--resume", key, "--out", self.case/"invalid.zip")
        self.assertEqual(rc, 1)
        self.assertFalse((self.case/"invalid.zip").exists())

    def test_cli_one_goal_with_serve(self):
        self.migration()
        host = self.supervisor(serve=True)
        self.addCleanup(self.stop, host)
        output = self.case/"delivery.zip"
        rc, report = self.cli("将limit重命名为capacity", "--out", output, "--wait", 20)
        self.assertEqual(rc, 0, report)
        self.assertEqual(report["state"], "COMPLETED")
        self.assertEqual(report["provider_requests"], 0)
        self.assertTrue(output.is_file())

    def test_registry_revoked_between_waves(self):
        import time
        signal = self.root / "planner-ready"
        resume = self.root / "resume-planner"
        planner = PLANNER.replace("    import json", f"""
    import json, time
    from pathlib import Path
    Path({str(signal)!r}).touch()
    for _ in range(200):
        if Path({str(resume)!r}).exists():
            break
        time.sleep(.02)
    else:
        raise RuntimeError('no release')
""")
        service = self.setup_team(planner=planner)
        key = service.submit(self.job_spec)["job_id"]
        host = self.supervisor(serve=True)
        self.addCleanup(self.stop, host)
        for _ in range(500):
            if signal.exists():
                break
            time.sleep(.02)
        self.assertTrue(signal.exists())
        self.config.raw["projects"][self.project_id].pop("synthetic_team")
        self.config_path.write_text(json.dumps(self.config.raw))
        resume.touch()
        # Engine publishes the marker first. While N02 is still RUNNING
        # the only acceptable uncertainty is the blocked handoff itself.
        deadline = time.monotonic() + 15
        while True:
            view = service.status(key)
            # launch_id is recorded with the result, after the planner exits.
            self.assertFalse(any(u["launch_id"] for u in view["units"] if u["unit_id"] != "plan"))
            if view["task_state"] != "RUNNING":
                break
            if view["state"] == "UNCERTAIN":
                self.assertEqual((view["terminal"] or {}).get("status"), "BLOCKED")
                self.assertFalse(service.verify(key)["verified"])
            else:
                self.assertIn(view["state"], {"RUNNING", "BLOCKED"})
            self.assertLess(time.monotonic(), deadline, view["state"])
            time.sleep(.02)
        self.assertEqual(view["task_state"], "FAILED")
        self.assertEqual(view["terminal"]["status"], "BLOCKED")
        self.assertEqual(view["state"], "BLOCKED")
        self.assertEqual([u["unit_id"] for u in view["units"] if u["launch_id"]], ["plan"])
        self.assertFalse(service.verify(key)["verified"])

    def test_resume_observes_in_progress_publication_without_replay(self):
        import subprocess
        import time
        service, _ = self.migration()
        key = service.submit({"project_id": self.project_id, "goal": "rename quota to allowance"})["job_id"]
        argv = self.supervisor_argv()
        signal = self.root / "publishing"
        code = f"""
from n02 import store
import time,runpy
from pathlib import Path
finish = store.TaskStore.finish
def slow(self,*args,**kw):
    Path({str(signal)!r}).touch()
    time.sleep(2)
    return finish(self,*args,**kw)
store.TaskStore.finish=slow
runpy.run_module('engine.execution_supervisor',run_name='__main__')
"""
        host = subprocess.Popen([argv[0], "-c", code, *argv[3:]], env=self.env(),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, host)
        for _ in range(400):
            if signal.exists() or host.poll() is not None:
                break
            time.sleep(.025)
        self.assertTrue(signal.exists())
        gap = service.status(key)
        self.assertEqual(gap["state"], "UNCERTAIN")
        self.assertFalse(service.verify(key)["verified"])
        rc, result = self.cli("--resume", key, "--wait", 10, "--out", self.case / "delivered.zip")
        _, stderr = host.communicate(timeout=15)
        self.assertEqual(host.returncode, 0, stderr)
        self.assertEqual(service.status(key)["state"], "COMPLETED")
        self.assertEqual(rc, 0, result)
        self.assertEqual(result["state"], "COMPLETED")
        self.assertEqual(gap["units"], service.status(key)["units"])

    def test_uncertain_execution_does_not_enter_publication_wait(self):
        from agenthub_orchestration.goal import _publication_pending
        gap = dict(state="UNCERTAIN", task_state="RUNNING", terminal={"status": "COMPLETED"})
        self.assertTrue(_publication_pending(gap))
        for change in ({"terminal": None}, {"task_state": "UNCERTAIN"},
                       {"terminal": {"status": "UNCERTAIN"}}):
            self.assertFalse(_publication_pending({**gap, **change}))

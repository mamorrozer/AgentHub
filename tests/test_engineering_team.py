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
        self.supervisor()
        view = service.status(key)
        self.assertNotEqual(view["state"], "COMPLETED")
        self.assertFalse(any(unit["launch_id"] for unit in view["units"]))
        self.assertFalse(service.verify(key)["verified"])

    def refused(self, **overrides):
        from agenthub_orchestration.async_jobs import AsyncJobError
        service = self.setup_team(**overrides)
        key = service.submit(self.job_spec)["job_id"]
        self.supervisor()
        self.assertEqual(service.status(key)["state"], "FAILED")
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
        self.supervisor()
        view = service.status(key)
        self.assertEqual(view["state"], "BLOCKED")
        self.assertFalse(any(u["launch_id"] for u in view["units"]))

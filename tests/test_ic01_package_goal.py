"""Exercise the goal compiler through real E05 broker processes."""
import hashlib
import json
import unittest
from pathlib import Path
from zipfile import ZipFile

from tests.e05_harness import E05Case


class PackageGoalTests(unittest.TestCase, E05Case):
    setUp = E05Case.setup

    def prepare(self):
        root = self.project / "files"
        (root / "lib").mkdir()
        (root / "lib/tool.py").write_bytes(b"def answer(): return 42\n")
        (root / "main.py").write_bytes(b"raise RuntimeError('never import')\n")
        return {"project_id": self.project_id, "goal": "打包并校验 Python 源码：main.py，lib/tool.py"}

    def test_goal_only_review_and_reproducible_delivery(self):
        job = self.prepare()
        service = self.service()
        hashes = []
        for key in ("delivery-1", "delivery-2"):
            request = dict(job, idempotency_key=key)
            task = service.submit(request)["job_id"]
            self.assertTrue(service.submit(request)["duplicate"])
            run = self.supervisor()
            self.assertEqual(run.returncode, 0, run.stderr)
            fresh = self.service(session="collector")
            self.assertTrue(fresh.verify(task)["verified"], fresh.status(task))
            artifacts = {a["name"]: Path(a["path"]) for a in fresh.collect(task)["artifacts"]}
            report = json.loads(artifacts["review/acceptance.json"].read_bytes())
            archive = artifacts["bundle/sources.zip"]
            hashes.append(hashlib.sha256(archive.read_bytes()).hexdigest())
            self.assertEqual(report["archive_sha256"], hashes[-1])
            self.assertEqual(report["files"], json.loads(artifacts["check/manifest.json"].read_bytes()))
            self.assertEqual(len(report["dependencies"]), 2)
            with ZipFile(archive) as z:
                self.assertEqual(z.namelist(), ["lib/tool.py", "main.py"])
                for name in z.namelist():
                    self.assertEqual(z.read(name), (self.project / "files" / name).read_bytes())
        self.assertEqual(hashes[0], hashes[1])

    def test_invalid_source_cannot_deliver(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        job = self.prepare()
        (self.project / "files/main.py").write_bytes(b"return 3")
        service = self.service()
        task = service.submit(job)["job_id"]
        self.supervisor()
        self.assertEqual(service.status(task)["state"], "FAILED")
        with self.assertRaises(AsyncJobError):
            service.collect(task)

    def test_refuse_unknown_goal_and_partial_plans(self):
        from agenthub_orchestration.async_jobs import AsyncJobError
        service = self.service()
        job = self.prepare()
        for override in ({"goal": "deploy"}, {"goal": "package Python sources: ../main.py"},
                         {"units": [self.unit()]}, {"execution_tier": "OWNER_ONLINE"},
                         {"goal": "custom", "units": [self.unit(mode="python_review")]}):
            with self.subTest(override=override), self.assertRaises(AsyncJobError):
                service.submit({**job, **override})

    def test_reviewer_rejects_consistently_hashed_wrong_content(self):
        from contextlib import chdir
        from engine.async_worker import package_output
        self.prepare()
        with chdir(self.project):
            Path("inputs").mkdir()
            Path("dependencies/check").mkdir(parents=True)
            Path("dependencies/bundle").mkdir()
            source = b"answer = 42"
            Path("inputs/main.py").write_bytes(source)
            inputs = [{"path": "main.py", "size": len(source),
                       "sha256": hashlib.sha256(source).hexdigest()}]
            manifest = Path("dependencies/check/manifest.json")
            manifest.write_text(json.dumps(inputs))
            archive = Path("dependencies/bundle/sources.zip")
            with ZipFile(archive, "w") as z:
                z.writestr("main.py", b"answer = 41")
            dependencies = [{"name": path.relative_to("dependencies").as_posix(),
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                             "size": path.stat().st_size} for path in (manifest, archive)]
            with self.assertRaisesRegex(ValueError, "archive content mismatch"):
                package_output({"mode": "python_review", "inputs": inputs,
                                "dependencies": dependencies})

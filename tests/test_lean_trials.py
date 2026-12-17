"""Frozen public tasks and local-only acceptance checks."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_submit
from tools.lean_trials import trial


class Trials(unittest.TestCase):
    def test_snapshot_and_visibility(self):
        results=json.loads(Path(trial.__file__).with_name("replay.json").read_bytes())
        self.assertEqual(results["model_requests"],0)
        self.assertEqual(len(trial.CASES),12)
        self.assertEqual([len(v) for v in trial.PROJECTS.values()],[4,4,4])
        self.assertEqual([r["name"] for r in results["results"]],list(trial.CASES))
        for row in results["results"]:
            name=row["name"]
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root=Path(directory)/"task"
                files, source, reference, *_ = trial.fixture(name)
                self.assertEqual(row["snapshot"],trial.digest(files))
                self.assertEqual(row["reference_sha256"],hashlib.sha256(reference.encode()).hexdigest())
                self.assertEqual([r["code"] for r in row["checks"]],[0,22,0,0])
                self.assertTrue(row["ok"])
                self.assertNotEqual(files[source],reference)
                trial.create(name,root)
                with self.assertRaises(FileExistsError):
                    trial.create(name,root)
                spec=json.loads((root/"brief.json").read_bytes())
                lean_submit.route(spec)
                job=lean_submit.prepare(spec,"implementation plan",root)
                lean_submit.bind_gates(job,root/"gates.json",root)
                self.assertEqual(set(job["local_files"]),{"oracle."+source.rsplit(".",1)[1]})
                self.assertTrue(set(job["local_files"]).isdisjoint(set(job["inputs"])|set(job["tasks"])))
                self.assertNotIn(reference,job["inputs"].values())

    def test_drift_stops_before_generation(self):
        case=trial.SERIAL["frames"]
        with patch.dict(trial.SERIAL,frames=(*case[:-1],case[-1]+"\n# drift")):
            with self.assertRaisesRegex(ValueError,"fixture drift"):
                trial.frozen("frames")

    def test_python_live_oracle(self):
        for name in trial.SERIAL:
            with self.subTest(name=name):
                result=trial.verify(name)
                self.assertTrue(result["ok"],result)
                self.assertEqual(result["direct_session"],"NOT_RUN")
                self.assertIsNone(result["lead_tokens"])

import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

from agenthub_orchestration.lean_meter import main, measure


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.save("summary.json", dict(status="CHECK_EXIT_ZERO", attempts=2, final_review="REQUIRED"))
        self.save("attempts.json", [dict(ticket="a", status="429"),
                                    dict(ticket="b", status="ok", usage=dict(input_tokens=10, output_tokens=1, cost=0.1))])
        self.usage = dict(run_id=self.root.name, currency="CNY", accepted=True, summary_tokens=30,
                          planning=dict(input_tokens=200, output_tokens=20, cost=0.2),
                          acceptance=dict(input_tokens=100, output_tokens=10, cost=0),
                          workers={"a": dict(input_tokens=0, output_tokens=0, cost=0)})

    def save(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf8")
        return path

    def test_invalid_phase_observations(self):
        from agenthub_orchestration.lean_cli import MARKS
        for change in (dict(first_tool=-1),dict(created=True),dict(created=5,drained=4),
                       dict(result="1"),dict(raw="private")):
            self.save("attempts.json",[dict(ticket="a",cli_ms={**dict.fromkeys(MARKS),**change})])
            with self.assertRaises(ValueError):
                measure(self.root)

    def test_unmetered_unknown(self):
        row = measure(self.root)
        self.assertIsNone(row["accepted"])
        self.assertIsNone(row["summary_tokens"])
        self.assertIsNone(row["total_cost"])
        self.assertIsNone(row["worker_tokens"])
        self.assertEqual(row["workers"][1]["input_tokens"], 10)

    def test_cli(self):
        path = self.save("usage.json", self.usage)
        with redirect_stdout(StringIO()):
            main([str(self.root), "--usage", str(path)])
        row = json.loads((self.root / "meter.json").read_text())
        self.assertEqual(row["cost_per_success"], 0.3)
        self.assertEqual(row["total_tokens"], 341)
        self.assertEqual(row["summary_tokens"], 30)
        self.assertEqual(row["workers"][0]["cost"], 0)

    def test_missing_failed_attempt(self):
        self.usage["workers"] = {}
        self.assertIsNone(measure(self.root, self.usage)["cost_per_success"])

    def test_incomplete_ledger(self):
        self.save("summary.json", dict(status="CHECK_EXIT_ZERO", attempts=3))
        row = measure(self.root, self.usage)
        self.assertIsNone(row["total_cost"])
        self.assertIsNone(row["total_tokens"])

    def test_failed_run(self):
        self.save("summary.json", dict(status="FAILED", attempts=2))
        row = measure(self.root, self.usage)
        self.assertIsNone(row["cost_per_success"])
        self.assertEqual(row["total_cost"], 0.3)

    def test_blocked_delivery_overrides_reported_success(self):
        self.save("delivery.json",dict(status="BLOCKED"))
        row=measure(self.root,self.usage)
        self.assertEqual(row["status"],"DELIVERY_BLOCKED")
        self.assertFalse(row["accepted"])
        self.assertIsNone(row["cost_per_success"])
        self.assertEqual(row["total_cost"],0.3)

    def test_interrupted_run_keeps_partial_evidence(self):
        (self.root/"summary.json").unlink()
        self.save("request.json",{})
        row=measure(self.root,self.usage)
        self.assertEqual(row["status"],"NO_SUMMARY")
        self.assertFalse(row["accepted"])
        self.assertFalse(row["attempts_complete"])
        self.assertIsNone(row["total_cost"])
        self.assertEqual(row["workers"][1]["cost"],0.1)

    def test_mismatched_or_invalid_usage(self):
        for override in [dict(run_id="other"), dict(summary_tokens=True),
                         dict(planning=dict(cost=-1)), dict(workers={"unknown": {}})]:
            with self.assertRaises(ValueError):
                measure(self.root, dict(self.usage, **override))

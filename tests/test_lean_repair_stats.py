"""Controller-level checks and repairs are distinct from operator acceptance."""
import json
from pathlib import Path
import tempfile
import unittest

from agenthub_orchestration.lean_economy import run_stats


class RepairStats(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.count = 0

    def record(self, job, summary, delivery=None):
        self.count += 1
        folder = self.root / f"run-{self.count}"
        folder.mkdir()
        for name, row in (("request", {"job": job}), ("summary", summary), ("delivery", delivery)):
            if row is not None:
                (folder / (name + ".json")).write_text(json.dumps(row), encoding="utf8")
        return folder

    def stats(self):
        result = run_stats(self.root)
        modes = result["controller_by_mode"]
        self.assertEqual(sum(sum(counts.values()) for counts in modes.values()), result["runs"])
        self.assertNotIn("secret", json.dumps(result))
        self.assertEqual(result["comparisons"], {})
        return modes

    def test_native_default_and_legacy_harness(self):
        self.record({"harness": "native"}, dict(status="CHECK_EXIT_ZERO", repairs=1))
        self.record({"harness": "doubao"}, dict(status="CHECK_EXIT_ZERO", repairs=0, attempts=3))
        self.record({"harness": "native", "mode": "SINGLE"}, dict(status="CHECK_EXIT_ZERO", repairs=2))
        self.record({"harness": "native", "mode": "RESOLVE"}, dict(status="FAILED"))
        self.record({"harness": "native", "mode": "MIXED"}, dict(status="BLOCKED"))
        self.assertEqual(self.stats(), {
            "TEAM": {"first_check_ok": 1, "repaired_check_ok": 1},
            "SINGLE": {"repaired_check_ok": 1},
            "RESOLVE": {"failed": 1}, "MIXED": {"blocked": 1},
        })

    def test_never_guess_a_repair_count(self):
        job = dict(harness="native", mode="SINGLE")
        for value in (None, -1, True, "0", 0.5):
            self.record(job, dict(status="CHECK_EXIT_ZERO", repairs=value))
        self.record(job, dict(status="CHECK_EXIT_ZERO", attempts=1))
        self.record(job, dict(status="CANDIDATE", repairs=0))
        self.record(job, dict(status="CHECK_EXIT_ZERO", repairs=0), dict(status="BLOCKED"))
        self.record(job, None)
        self.assertEqual(self.stats(), {"SINGLE": {"unknown": 8, "blocked": 1}})

    def test_unattributed_runs_do_not_pollute_native_modes(self):
        success = dict(status="CHECK_EXIT_ZERO", repairs=0)
        self.record(dict(tasks={"secret":"test"}), success)
        self.record(dict(harness="native", mode="secret"), success)
        folder = self.record(dict(harness="native"), success)
        (folder / "request.json").write_text("{")
        folder = self.record(dict(harness="native", mode="TEAM"), success)
        (folder / "summary.json").write_text("{")
        self.assertEqual(self.stats(), {
            "NON_NATIVE": {"first_check_ok": 1},
            "UNKNOWN": {"first_check_ok": 2},
            "TEAM": {"unknown": 1},
        })

    def test_large_manifest_stays_unattributed_without_losing_status(self):
        folder = self.record({"harness": "native", "inputs": {"x": "s" * (1024 * 1024)}},
                             dict(status="FAILED"))
        self.assertGreater((folder / "request.json").stat().st_size, 1024 * 1024)
        self.assertEqual(self.stats(), {"UNKNOWN": {"failed": 1}})

"""Run with python -m unittest tools.lean_trials.test_account."""
import json
from pathlib import Path
import unittest

from tools.lean_trials.account import summarize


class Archive(unittest.TestCase):
    def setUp(self):
        folder = Path(__file__).resolve().parents[2]/"docs/evidence/r18-autonomy"
        self.args = [json.loads((folder/f"{key}.json").read_bytes())
                     for key in ("pairs", "extra", "metrics")]
        self.metrics = self.args[2]
        self.batch = self.metrics["direct_batch"]

    def test_valid(self):
        self.assertEqual(summarize(*self.args)["direct_batch"], 30594)

    def test_counter_bounds(self):
        for key, value in (("cached_input_tokens",200000), ("input_tokens", -1),
                           ("output_tokens",True), ("output_tokens", 1),
                           ("total_tokens",0), ("reasoning_output_tokens", 5000)):
            with self.subTest(key=key, value=value):
                self.setUp()
                row = self.batch["final"]
                row[key] = value
                self.batch["uncached_plus_output"] = row["input_tokens"]-row["cached_input_tokens"]+row["output_tokens"]
                with self.assertRaises(ValueError):
                    summarize(*self.args)

    def test_unknown_is_not_zero(self):
        for key in ("delegated_leader_tokens","subscription_cost","worker_tokens_total","savings"):
            with self.subTest(key=key):
                self.metrics[key]=0
                with self.assertRaises(ValueError):
                    summarize(*self.args)
                self.metrics[key]=None

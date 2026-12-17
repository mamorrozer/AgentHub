import copy
import json
from pathlib import Path
import unittest

from tools.lean_trials.paired import summarize


class Paired(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(__file__).resolve().parents[2]/"docs/evidence/r19-economy"
        cls.data = json.loads((cls.folder/"raw.json").read_bytes())

    def test_archived_observations(self):
        report = summarize(self.data)
        self.assertEqual(json.loads((self.folder/"report.json").read_bytes()), report)
        self.assertEqual(report["complete"]["pairs"], 5)
        self.assertTrue(report["results"]["iou"]["lower_bound"])
        self.assertFalse(report["results"]["focus"]["applied"])

    def test_bad_inputs(self):
        for change in (
            lambda d: d.pop("iou"),
            lambda d: d["uri"]["d"]["segments"][0]["samples"][0]["last"].update(input_tokens=-1),
            lambda d: d["box"]["w"]["segments"][0]["total"].update(output_tokens=True),
            lambda d: d["pair"]["w"]["segments"].pop(),
            lambda d: d["counter"]["w"]["worker"].update(total_cost=0),
            lambda d: d["counter"]["w"]["route"].update(selection="auto"),
            lambda d: d["box"]["w"]["handoffs"][-1]["check"].update(skipped=1),
        ):
            with self.subTest(change=change):
                data=copy.deepcopy(self.data)
                change(data["rows"])
                with self.assertRaises(ValueError):
                    summarize(data)

    def test_extension_requires_both_new_cases_and_independent_sessions(self):
        data=copy.deepcopy(self.data)
        data["schema"]="r19-paired-extended-1"
        with self.assertRaises(ValueError):
            summarize(data)
        for name in ("nms","ipv6"):
            data["cases"][name]=dict(data["cases"]["box"],oracle=name)
            data["rows"][name]=copy.deepcopy(data["rows"]["box"])
        with self.assertRaisesRegex(ValueError,"duplicate session"):
            summarize(data)

    def test_medium_partial_and_prelaunch_block(self):
        path=self.folder.parent/"r19d-economy"/"raw.json"
        data=json.loads(path.read_bytes())
        report=summarize(data)
        self.assertIsNone(report["groups"]["all"]["observed_saved_pct"])
        self.assertIsNone(report["results"]["events"]["equal_start_saved_pct"])
        self.assertEqual(report["groups"]["complete_only"]["pairs"],2)
        for task,key,value in (("frame","passed_checks",[]),("letter","attempts",1)):
            bad=copy.deepcopy(data)
            bad["rows"][task]["w"]["receipt"][key]=value
            with self.assertRaises(ValueError):
                summarize(bad)

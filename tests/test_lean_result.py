import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration.lean_result import closeout, turn_delta


def event(n=None):
    data = dict(type="task_started")
    if n is not None:
        data = dict(type="token_count", info=dict(total_token_usage=dict(
            input_tokens=3*n, cached_input_tokens=n, output_tokens=n)))
    return json.dumps(dict(type="event_msg", timestamp="now", payload=data)).encode()


class Results(unittest.TestCase):
    def test_current_turn_only(self):
        row = turn_delta([event(1), event(), event(10), event(), event(15)])
        self.assertEqual(row["uncached_input_tokens"], 10)
        self.assertEqual(row["output_tokens"], 5)

    def test_unknown_not_zero(self):
        for rows in ([event(), event(2)], [event(3), event(), event(2)], [event(2), event()]):
            self.assertIsNone(turn_delta(rows))

    @patch("agenthub_orchestration.lean_result.snapshot", return_value=None)
    def test_git_evidence(self, _):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=test", "-c",
                "user.email=test@example.invalid", "-c", "commit.gpgsign=false", *args], cwd=root)

        git("init", "-q")
        git("commit", "-qm", "base", "--allow-empty")
        base = git("rev-parse", "HEAD").decode().strip()
        (root/"sample.c").write_bytes(b"int x;")
        git("add", "sample.c")
        git("commit", "-qm", "feature")
        spec = dict(base=base, files=["sample.c"], issues={"a": "test", "b": None},
                    tests={"unit": [2, 3], "other": [0, 0]}, reproduce=None)
        result = closeout(spec, root)
        self.assertEqual(result["fixed"], 1)
        self.assertEqual(result["independent"]["unit"]["rate"], 2/3)
        self.assertIsNone(result["independent"]["other"]["rate"])
        for bad in (dict(files=["ghost"]), dict(files=["sample.c"]*2), dict(tests={"x": [4, 3]})):
            with self.assertRaises(ValueError):
                closeout({**spec, **bad}, root)

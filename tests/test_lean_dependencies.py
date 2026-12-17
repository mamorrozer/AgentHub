import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import chdir, redirect_stdout
from io import StringIO

from agenthub_orchestration import lean_submit as submit


class Dependencies(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spec=dict(goal="stream health alarm",headers=["include/p/a.hpp"],context=["src/link.cpp"],
                       test="tests/alarm.cpp",regression="tests/old.cpp")
        for n,content in {
            "include/p/a.hpp": '#include "defs.hpp"\n',
            "include/p/defs.hpp": '#include "a.hpp"\n',
            "src/link.cpp": '#include "p/a.hpp"\n# include "p/other.hpp"\n',
            "include/p/other.hpp": '#include <vector>\n',
            "tests/old.cpp": '#include "helper.hpp"\n',
            "tests/helper.hpp": '#include "p/a.hpp"\n',
            "tests/unrelated.hpp": "private"
        }.items():
            (self.root/n).parent.mkdir(parents=True,exist_ok=True)
            (self.root/n).write_text(content)

    def test_frozen_dependency_in_public_and_hidden_checks(self):
        added=submit.local_headers(self.spec,self.root)
        self.assertEqual(added,["include/p/defs.hpp","include/p/other.hpp","tests/helper.hpp"])
        job=submit.prepare(dict(self.spec,context=["src/link.cpp"]+added),"alarm",self.root)
        self.assertEqual(set(job["tasks"]),{"tests/alarm.cpp","include/p/a.hpp"})
        self.assertNotIn("tests/unrelated.hpp",job["inputs"])
        self.assertEqual(job["check"][-1].count("src/link.cpp"),3)
        self.assertIn("src/link.cpp",job["worker_acceptance"]["check"][-1])

    def test_opt_in_and_preview_only(self):
        with chdir(self.root), patch.object(submit.subprocess,"Popen") as launch:
            Path("brief.json").write_text(json.dumps(self.spec))
            for args in ([],["--local-headers"]):
                with redirect_stdout(StringIO()) as text:
                    self.assertEqual(submit.main(["brief.json","--explain",*args]),0)
                result=json.loads(text.getvalue())
                self.assertEqual(result["attempts"],0)
                self.assertEqual(len(result.get("added_headers",[])),3 if args else 0)
            launch.assert_not_called()

    def test_missing_external_and_large_inputs_fail_before_launch(self):
        for invalid in ("../private.hpp", "/a.hpp", "x.cpp", "no-file.hpp", "a;cmd.hpp"):
            (self.root/"include/p/a.hpp").write_text(f'#include "{invalid}"\n')
            with self.assertRaises(ValueError):
                submit.local_headers(self.spec,self.root)
        (self.root/"include/p/a.hpp").write_text('#include "defs.hpp"\n')
        (self.root/"include/p/defs.hpp").write_text('x'*24001)
        with self.assertRaises(ValueError):
            submit.local_headers(self.spec,self.root)
        with self.assertRaises(ValueError):
            submit.local_headers(dict(self.spec,test="tests/new.py"),self.root)

    def test_count_limit_and_duplicate_edit(self):
        path=self.root/"include/p/a.hpp"
        path.write_text("".join(f'#include "dep{i}.hpp"\n' for i in range(13)))
        for i in range(13):
            (path.parent/f"dep{i}.hpp").touch()
        with self.assertRaisesRegex(ValueError,"scope"):
            submit.local_headers(self.spec,self.root)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            submit.prepare(dict(self.spec,sources=["src/link.cpp"]),"test",self.root)

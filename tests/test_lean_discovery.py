import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_submit


class Discovery(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(root))
        subprocess.run(["git","init","-q"],check=True)
        for name in ("src","tests","include"):
            Path(name).mkdir()
        Path("brief.json").write_text('{"goal":"fix parse"}')
        Path("src/mod.py").write_text("# tail\n"*6000+"def parse(x): return x\n")
        Path("tests/test_mod.py").write_text("from mod import parse\ndef test_old(): parse(2)\n")
        self.track()

    def track(self):
        subprocess.run(["git","add","src","include","tests"],check=True)

    def preview(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, patch.object(lean_submit.subprocess,"Popen", wraps=subprocess.Popen) as call:
            self.assertEqual(lean_submit.main(["brief.json","--focus","parse"]),0)
            self.assertTrue(all(c.args[0][0]=="git" for c in call.call_args_list))
            return json.loads(out.getvalue())

    def test_large_and_untracked(self):
        Path("src/private.py").write_text("def parse(): pass")
        result=self.preview()
        self.assertEqual(result["attempts"],0)
        self.assertEqual(result["focus"]["line"],6001)
        self.assertEqual(result["tests"],["tests/test_mod.py"])
        self.assertTrue(result["oversized"])
        self.assertNotIn("snapshot",result)
        self.assertNotIn("tail",str(result))

    def test_ambiguous_and_missing(self):
        Path("src/other.py").write_text("def parse(): pass")
        self.track()
        self.assertEqual(self.preview()["focus"]["status"],"AMBIGUOUS")
        Path("brief.json").write_text('{"goal":"fix parse","path":"src/mod.py"}')
        self.assertEqual(self.preview()["focus"]["file"],"src/mod.py")
        for f in Path("src").glob("*.py"):
            f.write_text("pass")
        self.assertEqual(self.preview()["focus"]["status"],"NOT_FOUND")

    def test_cpp_and_draft(self):
        Path("src/mod.py").write_text("pass")
        Path("include/a.hpp").write_text("int parse(int v) { return v; }")
        Path("tests/test_a.cpp").write_text('#include "a.hpp"\nint main(){ return parse(0); }')
        self.track()
        row=self.preview()
        self.assertEqual(row["draft"]["headers"],["include/a.hpp"])
        self.assertEqual(row["draft"]["regression"],"tests/test_a.cpp")
        self.assertEqual(row["status"],"LOCAL_ONLY")

import unittest
from unittest.mock import patch

from agenthub_orchestration.lean_header import expand


class Header(unittest.TestCase):
    def setUp(self):
        self.spec = dict(preset="cpp-header", goal="test", strategy="api",
                         header="include/a/b.hpp", test="tests/a.cpp")

    def test_scoped_ubsan(self):
        with patch("pathlib.Path.exists", return_value=False):
            job = expand(self.spec)
        self.assertEqual(job["read_files"], ["include/a/b.hpp"])
        self.assertEqual(job["workers"], ["doubao-dsflash"])
        self.assertIn("-fsanitize=undefined", job["check"][-1])
        self.assertIn("acceptance.cpp",job["worker_acceptance"]["check"][-1])
        self.assertEqual(job["leader_plan"]["strategy"], "api")

    def test_no_managed_override_or_unsafe_path(self):
        for override in (dict(managed=True), dict(header="include/../x.hpp"),
                         dict(test="tests/a;id.cpp"),dict(workers=[])):
            with self.assertRaises(ValueError):
                expand(dict(self.spec, **override))
        with patch("pathlib.Path.exists",return_value=True), self.assertRaises(ValueError):
            expand(self.spec)

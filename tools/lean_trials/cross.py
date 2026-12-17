"""Run in a disposable, reviewed trial project. Never stage the oracle for a worker."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from trial import CASES, create, digest, frozen


def suite(name, direct, worker):
    files, source, _, public, hidden = frozen(name)
    test = json.loads(files["brief.json"])["test"]
    production = Path(source).read_bytes()

    class Comparison(unittest.TestCase):
        def check(self, command, origin=None):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "project"
                create(name, root)
                (root / source).write_bytes(production)
                if origin:
                    (root / test).write_bytes((origin / test).read_bytes())
                    if test.endswith(".py"):
                        command = [sys.executable, "-I", "-B", "-c",
                                   "import sys,unittest;sys.path.insert(0,'src');"
                                   f"s=unittest.defaultTestLoader.discover('tests',{Path(test).name!r});"
                                   "r=unittest.TextTestRunner().run(s);"
                                   "sys.exit(not(r.wasSuccessful() and r.testsRun and not r.skipped))"]
                    else:
                        old = json.loads(files["brief.json"])["regression"]
                        command = [*public[:-1], public[-1].replace(old, test)]
                if command[0] == "python":
                    command = [sys.executable, *command[1:]]
                if command[0] == "wsl.exe" and sys.platform != "win32":
                    command = command[2:]
                p = subprocess.run(command, cwd=root, capture_output=True, timeout=60)
                self.assertEqual(p.returncode, 0, (p.stdout + p.stderr)[-600:])
                if command[-1] == hidden[-1]:
                    self.assertIn(b"VERIFIED", p.stdout.splitlines())
                self.assertEqual((root / source).read_bytes(), production)

        def test_public(self):
            self.check(public)

        def test_hidden(self):
            self.check(hidden)

        def test_direct(self):
            self.check(public, direct)

        def test_worker(self):
            self.check(public, worker)

    return unittest.defaultTestLoader.loadTestsFromTestCase(Comparison)


def replay(directory):
    """Check provenance and rerun both recorded arms. Report the known discrepancy."""
    rows = json.loads((directory / "pairs.json").read_bytes())
    outputs = json.loads((directory / "outputs.json").read_bytes())
    if [row['name'] for row in rows] != list(CASES):
        raise ValueError('incomplete or duplicate tasks')
    passed = 0
    for row in rows:
        name = row["name"]
        files, source, *_ = frozen(name)
        test = json.loads(files["brief.json"])["test"]
        if digest(files) != row["snapshot"]:
            raise ValueError("wrong fixture")
        with tempfile.TemporaryDirectory() as tmp:
            arms = [Path(tmp) / arm for arm in ("direct", "worker")]
            for root in arms:
                create(name, root)
                for key in (source, test):
                    value = outputs[name][root.name][key].encode()
                    if hashlib.sha256(value).hexdigest() != row[root.name]["sha256"][key]:
                        raise ValueError("candidate changed")
                    (root / key).write_bytes(value)
            for root in arms:
                previous = Path.cwd()
                try:
                    os.chdir(root)
                    result = unittest.TextTestRunner().run(suite(name, *arms))
                finally:
                    os.chdir(previous)
                count = result.testsRun - len(result.failures) - len(result.errors)
                print(name, root.name, count, "/4", flush=True)
                passed += count
    print("Cross checks passed:", passed, "/ 96")
    return passed == 96 and len(rows) == len(outputs) == 12


if __name__ == "__main__":
    if len(sys.argv) == 2:
        sys.exit(not replay(Path(sys.argv[1])))
    result = unittest.TextTestRunner(verbosity=2).run(suite(sys.argv[1], *map(Path, sys.argv[2:])))
    sys.exit(not result.wasSuccessful())

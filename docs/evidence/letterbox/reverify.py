import subprocess
import unittest


class Recheck(unittest.TestCase):
    def check(self, test):
        cmd = "g++ -std=c++17 -O1 -Iinclude -Wall -Wextra -Werror -pthread -DNDEBUG src/inference_engine.cpp " + test + " -o check && ./check"
        p = subprocess.run(["wsl.exe", "--exec", "bash", "-c", cmd], capture_output=True, timeout=90)
        self.assertEqual(p.returncode, 0, (p.stdout+p.stderr)[-500:])

    def test_existing(self):
        self.check("tests/test_letterbox_public.cpp")

    def test_new(self):
        self.check("tests/test_precision.cpp")


if __name__ == "__main__":
    unittest.main()

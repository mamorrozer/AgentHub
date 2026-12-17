"""Run the original compiler cases on Windows/WSL or the Linux CI command adapter."""
from functools import cache, wraps
import os
import shutil
import subprocess
import unittest


@cache
def available():
    if os.name != "nt":
        return os.environ.get("AGENTHUB_LINUX_COMPILER_TESTS") == "1"
    if not shutil.which("wsl.exe"):
        return False
    # Windows runners can ship the launcher without a registered distribution.
    # Once a shell starts, missing or broken compilers must still fail the tests.
    probe = subprocess.run(["wsl.exe", "--exec", "bash", "-c", "exit 0"],
                           capture_output=True, timeout=30)
    return probe.returncode == 0


def compiler_case(method):
    @wraps(method)
    def run(*args, **kwargs):
        if not available():
            raise unittest.SkipTest("requires a working Windows WSL bash or Linux compiler job")
        return method(*args, **kwargs)
    return run

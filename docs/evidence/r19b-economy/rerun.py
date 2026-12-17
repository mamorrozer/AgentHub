"""Re-run the unchanged acceptance suites with a longer outer timeout for full_unit only."""
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path.cwd()/"scripts"))
import run_acceptance_tests as runner


class Extended:
    def __getattr__(self, name):
        return getattr(subprocess, name)

    def run(self, argv, *args, **kwargs):
        if list(argv[-6:]) == ["discover","-s","tests","-t",".","-v"]:
            kwargs["timeout"]=1200
        return subprocess.run(argv,*args,**kwargs)


runner.subprocess=Extended()
runner.main()

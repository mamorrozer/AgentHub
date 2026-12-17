"""Offline cross-check. Use only trusted, completed trial outputs."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def compare(root, raw):
    for name,case in raw["cases"].items():
        spec = case["brief"]
        src, test = spec["sources"][0], spec["test"]
        production = [*spec["sources"], *spec.get("headers",[])]
        for arm, other in (("d","w"), ("w","d")):
            with tempfile.TemporaryDirectory(dir=root) as temp:
                clone = Path(temp)/"project"
                shutil.copytree(root/name/"base",clone)
                for key, path in [(k,arm) for k in production]+[(test,other)]:
                    source = root/name/path/key
                    if hashlib.sha256(source.read_bytes()).hexdigest()!=raw["rows"][name][path]["verified"][key]:
                        raise ValueError("candidate drift")
                    shutil.copyfile(source,clone/key)
                if src.endswith(".py"):
                    command = [sys.executable,"-I","-B","-c",
                        "import sys,unittest;sys.path.insert(0,'src');"
                        "r=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('tests','test_new.py'));"
                        "sys.exit(int(not r.wasSuccessful() or not r.testsRun or bool(r.skipped)))"]
                else:
                    command = ["wsl.exe","--exec","bash","-c",
                        f"g++ -std=c++17 -Iinclude -pthread -Wall -Wextra -Werror -Wpedantic -DNDEBUG "
                        f"-fsanitize=undefined -fno-sanitize-recover=all {src} {test} -o probe && ./probe"]
                result=subprocess.run(command,cwd=clone,capture_output=True,timeout=120)
                output=result.stdout+result.stderr
                (root/name/f"cross-{arm}.log").write_bytes(output)
                yield dict(task=name,implementation=arm,tests=other,code=result.returncode,
                           log_sha256=hashlib.sha256(output).hexdigest())


if __name__=="__main__":
    raw=json.loads(Path(sys.argv[2]).read_bytes())
    rows=list(compare(Path(sys.argv[1]).resolve(),raw))
    print(json.dumps(rows,indent=2))
    expected={"r19-paired-extended-1":16,"r19-paired-medium-1":6,"r19-paired-1":12}
    sys.exit(int(len(rows)!=expected[raw["schema"]] or any(row["code"] for row in rows)))

"""Recheck trusted R19 outputs in a fresh local directory. No dispatch."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def replay(data, root, dest):
    dest.mkdir()
    shutil.copyfile(root/"run.py", dest/"run.py")
    (dest/"cases.json").write_text(json.dumps(data["cases"]))
    for name,case in data["cases"].items():
        base=root/name/"base"
        target=dest/name
        for part in ("base","private"):
            shutil.copytree(root/name/part,target/part)
        for arm in ("d","w"):
            folder=target/arm
            shutil.copytree(base,folder)
            for key,digest in data["rows"][name][arm]["verified"].items():
                path=root/name/arm/key
                if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
                    raise ValueError("different final code")
                shutil.copyfile(path,folder/key)
            result=subprocess.run([sys.executable,"-B",str(dest/"run.py"),"final"],
                                  cwd=folder,capture_output=True,timeout=240)
            print(name,arm,result.returncode,flush=True)
            if result.returncode:
                raise ValueError(result.stderr[-500:])
            if json.loads((target/("logs-"+arm)/"verified.json").read_bytes())!=data["rows"][name][arm]["verified"]:
                raise ValueError("verification drift")


if __name__=="__main__":
    root=Path(sys.argv[2]).resolve()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        replay(json.loads(Path(sys.argv[1]).read_bytes()),root,Path(tmp)/"replay")

"""Replay a recorded implementation offline through the corrected controller, in a fresh sandbox."""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from agenthub_orchestration import lean, lean_native as native
from agenthub_workers.storage import read_json

root = Path("D:/AgentHub/dev/r21")
source = Path.home()/".agenthub-lean"/"run-z_vx7y4q"
request = read_json(source/"request.json")
event, = read_json(source/"attempts.json")
record = read_json(source/"return-0.json")
body = record["body"]
job = request["job"]
if (native._fingerprint(body)!=record["sha256"] or dict(body["event"],seconds=420.0)!=event or body["event"]["seconds"]!=419.98
        or event["request_sha256"]!=native._fingerprint(request)
        or native.digest(body["outputs"])!=read_json(source/"native.json")["hashes"]
        or job["mode"]!="SINGLE" or job["workers"]!=["doubao-dsflash"]):
    raise ValueError("recorded input drift")
tempfile.tempdir = str(root)
folder = Path(tempfile.mkdtemp(dir=root,prefix="offline-"))/"run-replay"
folder.mkdir()
def replay(work, model, prompt, timeout):
    if native._work_hash(work)!=event["input_sha256"]:
        raise ValueError("input changed")
    native.materialize(work,body["outputs"])
    return body["answer"],event["tools"]
with patch.object(native,"launch",side_effect=replay) as mocked:
    result = lean.run(folder,job,limit=1,call=None)
    mocked.assert_called_once()
    state = read_json(folder/"native.json")
    baseline = read_json(folder/"verify-baseline-0.json")["info"]
    if (result["status"]!="BLOCKED" or state["round"]!=1 or not state["test_only"]
            or baseline["errors"]!=1 or baseline["failures"]!=2):
        raise RuntimeError(result)
    print(json.dumps(dict(kind="OFFLINE_REPLAY",folder=str(folder),status=result["status"],
                          feedback=json.loads(state["feedback"]),sha256=native.digest(body["outputs"])),
                     ensure_ascii=False))

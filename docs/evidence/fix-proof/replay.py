"""Rebuild two prior worker fixes from git, with no provider or run history."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT/"src"))

from agenthub_orchestration.lean_submit import prepare
from agenthub_orchestration.lean_verify import fix_asserted, fix_command, verify


def replay(project, old, new, spec):
    def read(rev, name):
        return subprocess.check_output(["git", "-C", str(project), "show", f"{rev}:{name}"])

    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        base, current = folder/"original", folder/"candidate"
        test = spec["test"]
        for name in [*spec.get("context", []), *spec["sources"], spec["regression"], test]:
            for dest in (base, current):
                if name == test and dest == base:
                    continue
                rev = new if dest == current and (name == test or name in spec["sources"]) else old
                (dest/name).parent.mkdir(parents=True, exist_ok=True)
                (dest/name).write_bytes(read(rev, name))
        job = prepare(spec, "replay", base)
        job["fix_test"] = test
        (base/test).write_bytes((current/test).read_bytes())
        records = []
        for label, dest, argv in [("0", current, job["check"]), ("baseline-0", base, fix_command(job))]:
            info = verify(folder, dest, label, argv, 90, set(), list(job["tasks"]))
            if label == "0":
                ok = info["exit_code"] == 0 and info["status"] in ("PASS", "EXIT_ZERO")
            else:
                ok = fix_asserted(folder, 0, info)
            if not ok:
                raise RuntimeError(f"{test}: {label} failed {info['status']}/{info['exit_code']}")
            record = json.loads((folder/f"verify-{label}.json").read_bytes())
            records.append(dict(exit=info["exit_code"], seconds=record["check_seconds"]))
        print(json.dumps(dict(suite=test, candidate=records[0], original=records[1], proof="ASSERTION_TO_PASS")))


if __name__ == "__main__":
    replay(ROOT, "873ca08f990e8b4e5f94422a8f1e92d1e4953f38", "62f6faaa6b8536390bc930c544a797f9c18d81df",
           dict(goal="CTest summaries", sources=["src/agenthub_orchestration/lean_check.py"],
                regression="tests/test_lean_check.py", test="tests/test_lean_ctest.py"))
    replay(Path(sys.argv[1]), "d54f12962acc99ea8da318f99a55ba1c40090942",
           "f77120e7493f101e863652c9fcbcafc619319cf0",
           dict(goal="Exact decoded count", sources=["src/metrics.cpp"], regression="tests/test_stream_health.cpp",
                test="tests/test_decoded.cpp", context=["include/edge_vision/metrics.hpp",
                      "include/edge_vision/stream_health.hpp", "include/edge_vision/types.hpp",
                      "tests/test_common.hpp"]))

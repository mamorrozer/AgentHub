"""Offline quality audit of three specific worker suites. Only edit temporary copies."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import tempfile

HEADER = "include/edge_vision/"
SAMPLES = {
    "snapshot": (HEADER+"ring_buffer.hpp", [
        ("result.high_watermark = high_watermark_;","result.high_watermark = queue_.size();"),
        ("result.pushed_count = pushed_count_;","result.pushed_count = queue_.size();"),
        ("result.dropped_count = dropped_count_;","result.dropped_count = 0;"),
        ("result.closed = closed_;","result.closed = false;"),
        ("result.capacity = capacity_;","result.capacity = queue_.size();"),
    ]),
    "alarm": (HEADER+"stream_health.hpp", [
        ("kAlarmWindows = 3","kAlarmWindows = 2"),
        ("kRecoveryWindows = 2","kRecoveryWindows = 3"),
        ('if (health == "idle") {','if (health == "idle") { alarmed_ = false;'),
        ('if (health == "reset") {','if (health == "reset") { return alarmed_;'),
        ('if (health == "failed") {','if (health == "failed") { return alarmed_;'),
    ]),
    "rates": ("src/metrics.cpp", [
        ("whole > limit / scale","whole >= limit / scale"),
        ("return base + fraction;","return base + fraction + 1;"),
        ("const uint64_t scale = 1000000000ULL;","const uint64_t scale = 1000000ULL;"),
        ("now.frames_captured >= prev.frames_captured","now.frames_captured > prev.frames_captured"),
        ("now.frames_inferred >= prev.frames_inferred","now.frames_inferred > prev.frames_inferred"),
    ]),
}


def check(pair):
    name,index = pair
    source, changes = SAMPLES[name]
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        test = f"tests/test_{name}.cpp"
        for f in [source,test,"tests/test_common.hpp",HEADER+"types.hpp",HEADER+"stream_health.hpp",HEADER+"metrics.hpp"]:
            (root/f).parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(f,root/f)
        if index >= 0:
            before,after = changes[index]
            text = (root/source).read_text()
            if text.count(before) != 1:
                raise ValueError(f"fixture drift: {name} {index}")
            (root/source).write_text(text.replace(before,after))
        files = ["src/metrics.cpp"] if name=="rates" else []
        subprocess.run(["g++","-std=c++17","-pthread","-DNDEBUG","-Iinclude","-Itests",*files,test,"-o","unit"],
                       cwd=d,check=True,timeout=90)
        proc = subprocess.run(["./unit"],cwd=d,timeout=20,capture_output=True)
        if not proc.returncode:
            return "SURVIVED" if index>=0 else "PASS"
        if index>=0 and proc.returncode == -signal.SIGABRT and b"[FAIL]" in proc.stderr:
            return "ASSERTION"
        raise RuntimeError((name,index,proc.returncode,proc.stderr[:200]))


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    jobs = [(name,i) for name,(_,changes) in SAMPLES.items() for i in range(-1,len(changes))]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = dict(zip(jobs,pool.map(check,jobs)))
    print(json.dumps({name:[v for (suite,_),v in results.items() if suite==name] for name in SAMPLES}))
    if "SURVIVED" in results.values():
        raise SystemExit(1)

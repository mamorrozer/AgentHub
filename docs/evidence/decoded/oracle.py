"""Exact decoded totals and field compatibility, using only the Python standard library."""
import json
from itertools import product
from pathlib import Path
import random
import subprocess
import sys
import tempfile

DRIVER = r"""
#include "edge_vision/metrics.hpp"
#include <iostream>
#include <locale>
#include <string>
struct Group:std::numpunct<char> {
    char do_thousands_sep() const override { return ','; }
    std::string do_grouping() const override { return "\3"; }
};
int main() {
    std::locale::global(std::locale(std::locale::classic(),new Group));
    edge_vision::PipelineMetrics m;
    m.target_fps=13.5;
    m.input_fps=29.25;
    m.frames_dropped=4;
    m.frames_inferred=31;
    m.last_stop_latency_us=98001;
    while (std::cin >> m.frames_captured >> m.frames_skipped)
        std::cout << edge_vision::metrics_json(m) << '\n';
}
"""
M = (1 << 64) - 1


def cases():
    yield M,1
    values = [0,1,2,9,10,2**32-1,2**32,2**53+1,2**63-1,2**63,M-1,M]
    yield from product(values,repeat=2)
    for n in range(20):
        for delta in (-1,0,1):
            x=10**n+delta
            yield x,M-x
            yield M-x,min(M,x+1)
    rng=random.Random(705)
    for _ in range(12000):
        yield rng.getrandbits(64), rng.getrandbits(64)


def check(source,baseline=False):
    with tempfile.TemporaryDirectory() as tmp:
        driver=Path(tmp)/"probe.cpp"
        binary=Path(tmp)/"unit"
        driver.write_text(DRIVER)
        subprocess.run(["g++","-std=c++17","-O2","-pthread","-Wall","-Wextra","-Werror",
                        "-Wshadow","-pedantic-errors","-fsanitize=undefined","-fno-sanitize-recover=all",
                        "-Iinclude","src/metrics.cpp",str(driver),"-o",str(binary)],
                       cwd=source,check=True,timeout=60)
        rows=list(cases())
        result=subprocess.run([str(binary)],capture_output=True,text=True,timeout=30,check=True,
                              input="".join(f"{a} {b}\n" for a,b in rows))
    lines=result.stdout.splitlines()
    if len(lines)!=len(rows):
        raise ValueError("row count")
    errors=0
    for (a,b),line in zip(rows,lines):
        actual=json.loads(line)
        expected=a+b
        if actual["frames_decoded"]!=a+b:
            errors+=1
        if baseline:
            expected=(a+b) & M
        health="idle" if not a else "degraded" if a<=80 else "ok"
        exact=(f'{{"target_fps":13.5,"input_fps":29.25,"frames_decoded":{expected},'
               f'"frames_skipped":{b},"frames_admitted":{a},"queue_evictions":4,'
               f'"frames_inferred":31,"health":"{health}","last_stop_latency_us":98001}}')
        if line!=exact:
            raise ValueError((a,b,exact,line))
    if baseline and not errors:
        raise ValueError("expected a failing control")
    print(json.dumps(dict(total=len(rows),wrong_sum=errors)))


if __name__=="__main__":
    check(sys.argv[1], "--baseline" in sys.argv)

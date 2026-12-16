"""Black-box cross-check for the window rate public API. Python integer oracle."""
from itertools import product
from pathlib import Path
import random
import subprocess
import tempfile

DRIVER = r"""
#include "edge_vision/metrics.hpp"
#include <iostream>
#include <locale>
#include <string>

struct Group : std::numpunct<char> {
    char do_thousands_sep() const override { return ','; }
    std::string do_grouping() const override { return "\3"; }
};
int main() {
    std::locale::global(std::locale(std::locale::classic(), new Group));
    edge_vision::PipelineMetrics a{}, b{};
    a.frames_dropped = 222;
    a.reconnect_count = 999;
    b.permanent_failure = true;
    uint64_t elapsed;
    while (std::cin >> a.frames_captured >> b.frames_captured
                    >> a.frames_inferred >> b.frames_inferred >> elapsed)
        std::cout << edge_vision::window_rates_json(a,b,elapsed) << '\n';
}
"""
M = (1 << 64) - 1
SCALE = 10**9


def cases():
    edges = (0, 1, 2, 17, M // SCALE, M // SCALE + 1, 2**63, M-1, M)
    for cap, infer, us in product(edges, edges, (*edges, SCALE-1, SCALE, SCALE+1)):
        yield 0, cap, 0, infer, us
    rng = random.Random(61217)
    for _ in range(5000):
        a, b, c, d = (rng.getrandbits(64) for _ in range(4))
        t = rng.choice((rng.getrandbits(64), rng.randrange(1, SCALE), rng.randrange(1, 1000)))
        yield a, b, c, d, t
        yield min(a,b), max(a,b), min(c,d), max(c,d), t
        k = min(M, (M*t)//SCALE)
        yield 0, k, 0, min(M, k+1), t


def expected(values):
    a, b, c, d, us = values
    ok = us > 0 and b >= a and d >= c
    def rate(n):
        return min(M, n*SCALE//us) if ok else 0
    return ('{"valid":%s,"capture_mfps":%d,"inference_mfps":%d}'
            % ('true' if ok else 'false', rate(b-a), rate(d-c)))


def run():
    with tempfile.TemporaryDirectory() as work:
        src = Path(work)/'oracle.cpp'
        out = Path(work)/'oracle'
        src.write_text(DRIVER)
        subprocess.run(['g++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-Wshadow',
                        '-pedantic-errors', '-O2', '-fsanitize=undefined', '-fno-sanitize-recover=all',
                        '-Iinclude', 'src/metrics.cpp', str(src), '-o', str(out)], check=True, timeout=90)
        data = list(cases())
        stdin = ''.join(' '.join(map(str,row))+'\n' for row in data)
        proc = subprocess.run([str(out)], text=True, input=stdin, capture_output=True, timeout=15)
        if proc.returncode:
            raise RuntimeError(proc.stderr[:400])
        results = proc.stdout.splitlines()
        if len(results) != len(data):
            raise ValueError('row count')
        for row, got in zip(data, results):
            if got != expected(row):
                raise ValueError((row, got, expected(row)))
        print('independent exact JSON cases',len(data))


if __name__ == '__main__':
    run()

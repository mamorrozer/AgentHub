"""Independent, offline real CTest replay: python replay.py path/to/lean_check.py"""
import itertools
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile


def sample(directory):
    # Expected counts come entirely from fixture definitions, never from test logs.
    tests = ["run1", "skip2", "skip3", "run4", "fail5"]
    lines = []
    for test in tests:
        cmd = "true" if test.startswith("run") else "false"
        lines.append(f'add_test({test} "/usr/bin/{cmd}")')
        if test.startswith("skip"):
            lines.append(f'set_tests_properties({test} PROPERTIES SKIP_RETURN_CODE 1)')
    (directory / "CTestTestfile.cmake").write_bytes(("\n".join(lines) + "\n").encode())
    shell = ["set -eu", "export LC_ALL=C", "ctest --version | head -1"]
    cases = []
    for size in range(1, len(tests) + 1):
        for chosen in itertools.combinations(tests, size):
            skipped = sum(t.startswith("skip") for t in chosen)
            failed = int("fail5" in chosen)
            names = "|".join(chosen)
            for jobs in [1, 3]:
                key = str(len(cases))
                cases.append((f"j{jobs}:{names}", size, skipped, failed))
                shell.append(f"rc=0; ctest -j{jobs} -R '^({names})$' > {key}.log 2>&1 || rc=$?")
                shell.append(f"echo $rc > {key}.code")
    prefix = ["wsl.exe", "--exec"] if os.name == "nt" else []
    version = subprocess.check_output(prefix + ["bash", "-c", "\n".join(shell)], cwd=directory,
                                      stderr=subprocess.PIPE, timeout=120).decode().strip()
    print(version, "real runs:", len(cases))
    samples = []
    for i, (label, count, skips, failures) in enumerate(cases):
        text = (directory / f"{i}.log").read_text(encoding="utf8")
        code = int((directory / f"{i}.code").read_text(encoding="ascii"))
        if bool(code) != bool(failures) or text.count("***Skipped") != skips or "tests failed out of" not in text:
            raise RuntimeError(f"unexpected CTest fixture {label} exit={code}: {text[-350:]}")
        samples.append((label, text, code, count, skips, failures))
    return samples


def main():
    compact = runpy.run_path(sys.argv[1])["compact"]
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
        cases = sample(Path(tmp))
    totals, failed = {}, {}

    def check(group, label, text, code, count, skips, failures):
        totals[group] = totals.get(group, 0) + 1
        status = "FAILED" if code or failures else "NO_TESTS_RAN" if count == skips else "PASS"
        expected = (status, code, count, skips, failures, 0)
        row = compact(text, code)
        got = tuple(row[k] for k in ("status", "exit_code", "tests", "skipped", "failures", "errors"))
        if got != expected:
            failed[group] = failed.get(group, 0) + 1
            if failed[group] == 1:
                print(f"{group} {label}: expected {expected}, got {got}")

    for label, text, code, count, skips, failures in cases:
        check("real", label, text, code, count, skips, failures)
        ansi = text.replace("***Skipped", "\033[33m***Skipped\033[0m").replace("\n", "\r\n")
        check("ansi", label, ansi, code, count, skips, failures)
        # A failed summary still fails if another runner hides the exit code.
        check("mixed", label, text + "Ran 2 tests in 0.1s\n\nOK (skipped=1)\n", 0, count+2, skips+1, failures)
        for name, log, rc, n, s, f in cases:
            check("paired", label + "+" + name, text + log, code or rc, count+n, skips+s, failures+f)
    summary = "100% tests passed, 0 tests failed out of 2\n"
    footer = "The following tests did not run:\n  2 - skip2 (Skipped)\n"
    for i, text in enumerate((summary, footer + summary, summary + footer, "***Skipped  0.00 sec\n" + summary,
                              "1: ***Skipped  0.01 sec\n" + summary)):
        check("compat", i, text, 0, 2, 0, 0)
    print("passed / total:", {k: (v - failed.get(k, 0), v) for k, v in totals.items()})
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())

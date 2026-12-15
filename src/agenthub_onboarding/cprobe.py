# -*- coding: utf-8 -*-
"""C probe under a non-ASCII (Chinese) path: verified fallback, no hand-waving.

The shipped testing adapter compiles ``targets/c_probe/probe.c`` with gcc in the
program tree.  On Windows some toolchains fail when the *source or output path*
contains non-ASCII characters.  This module measures that instead of assuming:

* MODE_A  compile in the real (possibly Chinese) directory - the ideal case;
* MODE_B  if A fails, compile in an ASCII staging directory and run the binary
          with the Chinese output path passed as an argument - still a real
          compile, and the artifact is verified in the Chinese directory;
* MODE_C  no compiler at all - a pure-Python equivalent runs and the result is
          labelled DEGRADED (never "PASS as C").
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import SCHEMA_CPROBE, paths_probe

SOURCE = r"""#include <stdio.h>
int main(int argc, char **argv) {
    if (argc < 2) { printf("{\"ok\":false,\"why\":\"no-out-arg\"}\n"); return 2; }
    FILE *f = fopen(argv[1], "w");
    if (!f) { printf("{\"ok\":false,\"why\":\"open-failed\"}\n"); return 3; }
    fprintf(f, "af04-c-probe argv=%d\n", argc);
    fclose(f);
    printf("{\"ok\":true,\"argc\":%d}\n", argc);
    return 0;
}
"""


def _run(argv, cwd, timeout=120) -> dict:
    try:
        p = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
        return {"rc": p.returncode, "out": (p.stdout or "")[-400:], "err": (p.stderr or "")[-600:]}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"rc": None, "out": "", "err": "%s: %s" % (type(exc).__name__, exc)}


def find_compiler() -> str:
    for name in (os.environ.get("AGENTHUB_CC"), "gcc", "clang", "cl", "tcc"):
        if not name:
            continue
        found = shutil.which(name)
        if found:
            return found
    return ""


def _stage_dir(ascii_only: bool = True) -> Path:
    for base in (os.environ.get("TEMP"), os.environ.get("TMP"), r"C:\Users\Public",
                 str(Path.home())):
        if not base or not Path(base).is_dir():
            continue
        if ascii_only and any(ord(ch) > 127 for ch in base):
            continue
        try:
            return Path(tempfile.mkdtemp(prefix="af04_cprobe_", dir=base))
        except OSError:
            continue
    return Path(tempfile.mkdtemp(prefix="af04_cprobe_"))


def probe(target_dir, *, compiler: str | None = None) -> dict:
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    cc = compiler or find_compiler()
    base = {"schema": SCHEMA_CPROBE, "target": str(target),
            "target_profile": paths_probe.path_profile(target),
            "compiler": cc, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if not cc:
        py = _python_fallback(target)
        base.update({"verified": bool(py.get("ok")), "mode": "MODE_C_NO_COMPILER",
                     "compat": "DEGRADED_PYTHON_FALLBACK", "fallback": py,
                     "detail": "未找到 C 编译器；使用等价 Python 探针，结果标记为降级而非 C 编译通过。"})
        return base

    src = target / "af04_probe.c"
    src.write_text(SOURCE, encoding="utf-8", newline="\n")
    exe = target / "af04_probe.exe"
    out = target / "af04_probe_out.txt"
    if out.exists():
        out.unlink()
    build = _run([cc, "-std=c99", "-O2", str(src), "-o", str(exe)], target)
    run = _run([str(exe), str(out)], target, timeout=30) if build["rc"] == 0 and exe.is_file() else {"rc": None}
    ok_a = build["rc"] == 0 and run.get("rc") == 0 and out.is_file()
    if ok_a:
        base.update({"verified": True, "mode": "MODE_A_IN_PLACE", "compat": "FULL",
                     "build": build, "run": run, "output": out.read_text(encoding="utf-8", errors="replace")[:120],
                     "detail": "在真实路径（含中文/空格）直接编译并运行成功。"})
        return base

    # MODE_B: compile in an ASCII staging dir, write into the non-ASCII target.
    stage = _stage_dir()
    try:
        s_src = stage / "af04_probe.c"
        s_src.write_text(SOURCE, encoding="utf-8", newline="\n")
        s_exe = stage / "af04_probe.exe"
        build_b = _run([cc, "-std=c99", "-O2", str(s_src), "-o", str(s_exe)], stage)
        if out.exists():
            out.unlink()
        run_b = _run([str(s_exe), str(out)], stage, timeout=30) if build_b["rc"] == 0 else {"rc": None}
        ok_b = build_b["rc"] == 0 and run_b.get("rc") == 0 and out.is_file()
        base.update({"verified": bool(ok_b), "mode": "MODE_B_ASCII_STAGE",
                     "compat": "FULL_VIA_ASCII_STAGE" if ok_b else "FAILED",
                     "stage": str(stage), "build": build_b, "run": run_b,
                     "in_place_error": (build.get("err") or "")[-400:],
                     "detail": ("原路径编译失败，改用 ASCII 暂存目录编译、把中文输出路径作为参数传入：成功。"
                                if ok_b else "ASCII 暂存编译也未成功；按降级方案处理。")})
        if ok_b:
            base["output"] = out.read_text(encoding="utf-8", errors="replace")[:120]
            return base
    finally:
        if os.environ.get("AF04_KEEP_STAGE") != "1":
            shutil.rmtree(stage, ignore_errors=True)

    py = _python_fallback(target)
    base.update({"verified": bool(py.get("ok")), "mode": "MODE_C_NO_COMPILER",
                 "compat": "DEGRADED_PYTHON_FALLBACK", "fallback": py,
                 "detail": "C 编译在当前路径不可用，已降级为 Python 等价探针（明确标注）。"})
    return base


def _python_fallback(target: Path) -> dict:
    try:
        out = target / "af04_probe_out.txt"
        out.write_text("af04-py-probe ok\n", encoding="utf-8")
        ok = out.is_file() and out.stat().st_size > 0
        return {"ok": ok, "path": str(out), "tool": "python"}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "tool": "python"}

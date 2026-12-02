#!/usr/bin/env python
"""AgentHub 离线回归入口（P10）。

一条命令跑完不依赖网络/模型的检查：

    python tests/offline/run_offline.py            # 全量
    python tests/offline/run_offline.py --fast     # 跳过单元测试，只跑静态/可移植/结构
    python tests/offline/run_offline.py --json report.json

设计原则：
- 只用标准库；不启动面板、不调用真实模型、不写项目状态；
- 发现的每个失败都保留原始输出摘要，便于 CI 日志定位；
- 负向对照：临时写入一个含 `D:\\AgentHub` 的文件，确认扫描器会失败，
  然后无论成败都删除，证明“改坏能 fail”不是空话。

退出码：0 全部通过；1 有失败；2 环境不满足（例如 Python < 3.10）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_FILES = [
    "install.cmd",
    "start.cmd",
    "stop.cmd",
    "doctor.cmd",
    "uninstall.cmd",
    "run_tests.cmd",
    "personal/cli.py",
    "personal/panel/server.py",
    "personal/panel/index.html",
    "personal/panel/app.js",
    "personal/panel/skin.css",
    "scripts/portability_scan.py",
    "scripts/install_support.py",
    "scripts/panel_ctl.py",
    "docs/UI_DESIGN_SYSTEM.md",
    "docs/PORTABILITY_REPORT.md",
    "docs/UI_ACCEPTANCE_REPORT.md",
    "README.md",
    "README.en.md",
    "CHANGELOG.md",
    "THIRD_PARTY_NOTICES.md",
    "docs/INSTALL_AND_USAGE_zh.md",
    "docs/INSTALL_AND_USAGE_en.md",
    ".github/workflows/offline.yml",
]
FORBIDDEN_DIRS = ["tools", ".venv", "venv", ".deps", "node_modules"]
# 构建设备痕迹；出现即说明候选树混入了私有内容。
FORBIDDEN_PATHS = [
    "evidence",
    "client_integration/evidence",
    "client_integration/.deps",
    "personal/workers/evidence",
]
_SEP = "\\"
# Composed so the distribution carries no literal developer path of its own.
_PRIVATE_PREFIXES = ("D:" + _SEP + "AgentHub" + _SEP + "lab",
                     "D:" + _SEP + "AgentHub" + _SEP + "release",
                     str(Path.home()) + _SEP)
PRIVATE_PATH_RE = re.compile("(?:" + "|".join(re.escape(p) for p in _PRIVATE_PREFIXES) + ")",
                             re.IGNORECASE)


def run(cmd: list[str], cwd: Path = ROOT, timeout: int = 900, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("AGENTHUB_OFFLINE", "1")
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


class Report:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, name: str, ok: bool, detail: str = "") -> bool:
        self.items.append({"name": name, "ok": bool(ok), "detail": detail.strip()[:1200]})
        print(("PASS " if ok else "FAIL ") + name + ((" — " + detail.strip()[:300]) if detail.strip() else ""))
        return ok

    @property
    def failed(self) -> list[dict]:
        return [i for i in self.items if not i["ok"]]

    def summary(self) -> str:
        return "SUMMARY total=%d failed=%d" % (len(self.items), len(self.failed))


def check_python(rep: Report) -> None:
    if sys.version_info < (3, 10):
        print("[ERROR] Python >= 3.10 required, got %s" % sys.version.split()[0])
        raise SystemExit(2)
    rep.add("Python >= 3.10", True, sys.version.split()[0])


def check_structure(rep: Report) -> None:
    missing = [f for f in REQUIRED_FILES if not (ROOT / f).is_file()]
    rep.add("发行必需文件齐全", not missing, "missing: " + ", ".join(missing))

    present = [d for d in FORBIDDEN_DIRS if (ROOT / d).exists()]
    rep.add("无私有二进制/虚拟环境目录", not present, "present: " + ", ".join(present))

    present = [p for p in FORBIDDEN_PATHS if (ROOT / p).exists()]
    rep.add("无设备证据目录", not present, "present: " + ", ".join(present))

    html = (ROOT / "personal/panel/index.html").read_text(encoding="utf-8", errors="replace")
    tabs = ("home", "run", "resources", "chat", "artifacts", "memory", "tools", "dag")
    rep.add("面板挂载 skin.css", 'href="/skin.css"' in html)
    rep.add("三个优先页签 + 高级 DAG 可达",
            all(('data-tab="%s"' % t) in html for t in tabs))

    js = (ROOT / "personal/panel/app.js").read_text(encoding="utf-8", errors="replace")
    rep.add("资源页有真实接口实现", all(k in js for k in ("/api/v14/modes", "/api/capabilities", "/api/v14/adapters", "/api/quota")))


def check_private_paths(rep: Report) -> None:
    targets = ["personal", "scripts", "antigravity/src"]
    hits: list[str] = []
    for target in targets:
        base = ROOT / target
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in {".py", ".js", ".html", ".css", ".cmd", ".ps1"}:
                continue
            if "portability_scan.py" in path.name:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                if "portability:ignore" in line:
                    continue
                if PRIVATE_PATH_RE.search(line):
                    hits.append("%s:%d: %s" % (path.relative_to(ROOT), lineno, line.strip()[:120]))
    rep.add("运行时代码无开发机私有路径", not hits, " | ".join(hits[:5]))


def check_portability(rep: Report) -> None:
    proc = run([sys.executable, "-B", "-X", "utf8", "scripts/portability_scan.py"])
    runtime = "runtime 0" in proc.stdout
    rep.add("可移植扫描无 runtime 命中",
            proc.returncode == 0 and runtime,
            proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else proc.stderr.strip())


def check_negative_control(rep: Report) -> None:
    """故意写入一个开发机路径，扫描器必须以失败退出，再删除。"""
    bad = ROOT / "tests/offline/_negative_control_probe.py"
    bad.parent.mkdir(parents=True, exist_ok=True)
    try:
        # 拼接而不是直接写字面量，避免公开仓库里出现维护者的开发目录。
        dev_root = "D:" + "\\" + "Agent" + "Hub" + "\\" + "lab"
        bad.write_text('DEV_ROOT = r"%s"\n' % dev_root, encoding="utf-8")
        proc = run([sys.executable, "-B", "-X", "utf8", "scripts/portability_scan.py"])
        ok = proc.returncode == 1 and "RUNTIME DEV_ROOT" in proc.stdout
        rep.add("负向对照：注入私有路径会被扫描器拦下", ok,
                "exit=%d" % proc.returncode)
    finally:
        try:
            bad.unlink()
        except OSError:
            pass


def check_unittests(rep: Report) -> None:
    suites = [
        ("personal/面板单元测试", ["-m", "unittest", "discover", "-s", "tests", "-q"]),
        ("Antigravity 适配器单元测试", ["-m", "unittest", "discover", "-s", "antigravity/tests", "-q"]),
    ]
    # worker 证据默认落在 personal/workers/evidence；测试必须写到临时目录，
    # 否则每跑一次回归都会在候选树里堆运行证据。
    with tempfile.TemporaryDirectory(prefix="agenthub-worker-state-") as worker_state:
        env = {
            "AGENTHUB_PERSONAL_WORKERS_STATE": worker_state,
            "AGENTHUB_PERSONAL_WORKERS_EVIDENCE": worker_state + "/evidence",
        }
        for name, args in suites:
            proc = run([sys.executable, "-B", "-X", "utf8"] + args, timeout=600, extra_env=env)
            tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-4:])
            ok = proc.returncode == 0 and "FAILED" not in tail
            rep.add(name, ok, tail)
        leftover = list((ROOT / "personal/workers").glob("*")) if (ROOT / "personal/workers").exists() else []
        generated = [p.name for p in leftover if p.name in {"evidence", "runs"}]
        rep.add("单元测试未在候选树写入运行证据", not generated, "generated: " + ", ".join(generated))

        projects = ROOT / "projects"
        stray = []
        if projects.exists():
            stray = [p.name for p in projects.iterdir()
                     if p.is_dir() and re.match(r"^(imp_external_|cn_demo_)", p.name)]
        rep.add("单元测试未残留临时项目", not stray, "stray: " + ", ".join(stray))


def check_ui_static(rep: Report) -> None:
    skin = (ROOT / "personal/panel/skin.css").read_text(encoding="utf-8", errors="replace")
    rep.add("深色模式同时支持系统与手动开关",
            'prefers-color-scheme: dark' in skin and 'html[data-theme="dark"]' in skin)
    rep.add("hidden 属性不会被旧样式覆盖", "[hidden]" in skin and "display: none !important" in skin)
    rep.add("窄屏禁止整页横向溢出", "overflow-x: hidden" in skin)
    scripts = ROOT / "scripts"
    rep.add("截图与 UI 检查脚本存在",
            (scripts / "ui_check.mjs").is_file() and (scripts / "ui_screenshot.mjs").is_file())


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="AgentHub offline regression")
    parser.add_argument("--fast", action="store_true", help="skip unit tests and negative control")
    parser.add_argument("--only", choices=["static", "unit"], help="run only one group")
    parser.add_argument("--json", help="write JSON report")
    args = parser.parse_args(argv)

    os.chdir(ROOT)
    rep = Report()
    check_python(rep)

    if args.only == "unit":
        check_unittests(rep)
    else:
        check_structure(rep)
        check_private_paths(rep)
        check_portability(rep)
        check_ui_static(rep)
        if args.only != "static" and not args.fast:
            check_negative_control(rep)
            check_unittests(rep)

    if args.json:
        Path(args.json).write_text(
            json.dumps({"schema": "agenthub.offline/1", "root": str(ROOT),
                        "python": sys.version.split()[0], "items": rep.items},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(rep.summary())
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python
"""AgentHub 离线回归入口（P10）。

一条命令跑完不依赖网络/模型的检查：

    python tests/offline/run_offline.py            # 全量
    python tests/offline/run_offline.py --fast     # 跳过单元测试，只跑静态/可移植/结构
    python tests/offline/run_offline.py --json report.json

设计原则：
- 只用标准库；不启动面板、不调用真实模型、不写项目状态；
- 发现的每个失败都保留原始输出摘要，便于 CI 日志定位；
- 负向对照：临时写入一个含开发机绝对路径的文件，确认扫描器会失败，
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
    "scripts/bin/stop.cmd",
    "scripts/bin/doctor.cmd",
    "scripts/bin/uninstall.cmd",
    "scripts/bin/run_tests.cmd",
    "src/personal/cli.py",
    "src/personal/panel/server.py",
    "src/personal/panel/index.html",
    "src/personal/panel/app.js",
    "src/personal/panel/skin.css",
    "scripts/portability_scan.py",
    "scripts/install_support.py",
    "scripts/panel_ctl.py",
    "docs/UI_DESIGN_SYSTEM.md",
    "docs/START_HERE.md",
    "docs/QUICKSTART_FRIEND.md",
    "docs/LICENSE_HISTORY.md",
    "docs/LICENSE_REVIEW.md",
    "config/panel/n03_panel_config.template.json",
    "README.md",
    "docs/README.en.md",
    "docs/CHANGELOG.md",
    "docs/THIRD_PARTY_NOTICES.md",
    "docs/INSTALL_AND_USAGE_zh.md",
    "docs/INSTALL_AND_USAGE_en.md",
]
# 哪些内部报告/开发残留不进包由 scripts/release_guard.py 的 DENY_PATHS 统一裁决，
# 这里不再复制第二份清单，避免两处策略漂移。
# .venv 由 install.cmd 在安装时生成，构建时被排除，因此这里只查内嵌依赖副本。
FORBIDDEN_DIRS = [".deps", "client_integration/.deps", "adapters/client_integration/.deps"]
# node_modules 只允许出现在固定版本的浏览器 bundle 里。
ALLOWED_NODE_MODULES = ["tools/browser/node_modules"]
# 构建设备痕迹；出现即说明候选树混入了私有内容。
FORBIDDEN_PATHS = [
    "evidence",
    "client_integration/evidence",
    "client_integration/.deps",
    "adapters/client_integration/evidence",
    "adapters/client_integration/.deps",
    "src/personal/workers/evidence",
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
    rep.add("CPython 3.12", sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12),
            sys.version.split()[0])


def check_structure(rep: Report) -> None:
    missing = [f for f in REQUIRED_FILES if not (ROOT / f).is_file()]
    rep.add("发行必需文件齐全", not missing, "missing: " + ", ".join(missing))

    present = [d for d in FORBIDDEN_DIRS if (ROOT / d).exists()]
    rep.add("无内嵌依赖副本", not present, "present: " + ", ".join(present))

    stray_modules = []
    for base, dirs, _ in os.walk(ROOT):
        if Path(base) == ROOT:
            dirs[:] = [d for d in dirs if d not in {"runtime", ".git", ".venv"}]
        if "node_modules" in dirs:
            relative = (Path(base) / "node_modules").relative_to(ROOT).as_posix()
            if relative not in ALLOWED_NODE_MODULES:
                stray_modules.append(relative)
            dirs.remove("node_modules")
    rep.add("node_modules 仅在固定浏览器 bundle 内", not stray_modules,
            "present: " + ", ".join(stray_modules[:5]))

    present = [p for p in FORBIDDEN_PATHS if (ROOT / p).exists()]
    rep.add("无设备证据目录", not present, "present: " + ", ".join(present))

    html = (ROOT / "ui/index.html").read_text(encoding="utf-8")
    tabs = ("home", "projects", "tasks", "ai", "workspace", "testing", "dev", "settings")
    rep.add("统一面板挂载样式", 'href="/styles.css"' in html)
    rep.add("统一工作台含八个导航入口",
            all(('data-view="%s"' % tab) in html for tab in tabs))

    gateway = (ROOT / "src/app/server/l05_server.py").read_text(encoding="utf-8")
    integration = (ROOT / "src/agenthub_integration/panel_modules.py").read_text(encoding="utf-8")
    rep.add("统一面板的项目、任务及测试端点均已挂载",
            all(route in gateway for route in ("/api/v040/", "/api/s03/", "/api/taskcenter/", "/api/l05/testing/"))
            and "/api/l05/testing/" in integration)


def check_private_paths(rep: Report) -> None:
    targets = ["src/personal", "scripts", "adapters/antigravity/src", "antigravity/src"]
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


def _guard_report(tag: str, mode: str = "tree") -> tuple[subprocess.CompletedProcess, dict]:
    """Run the release guard (the same rules the build uses) and parse its report."""
    out_dir = Path(tempfile.mkdtemp(prefix="ah-guard-" + tag + "-"))
    target = out_dir / "release_guard.json"
    proc = run([sys.executable, "-B", "-X", "utf8", "scripts/release_guard.py",
                "--source", str(ROOT), "--mode", mode, "--out", str(target)])
    try:
        report = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    return proc, report


def check_portability(rep: Report) -> None:
    if (ROOT / ".venv").exists():
        # 已安装树：.venv 里的 pyvenv.cfg 和 wizard 写下的 data_root.json 本来就是
        # 本机路径。发行卫生门禁属于“解压后的包”，构建时由 release_guard 强制执行。
        rep.add("发行卫生门禁（已安装树跳过）", True,
                "installed tree (.venv present); gate runs on the extracted package")
        return
    proc, report = _guard_report("gate")
    detail = ("%s findings, %s blocking" % (report.get("info_total"), report.get("blocking_total"))
              if report else (proc.stdout + proc.stderr).strip()[-400:])
    rep.add("发行卫生门禁无阻塞项",
            proc.returncode == 0 and report.get("ok") is True, detail)


def check_negative_control(rep: Report) -> None:
    """故意写入一个开发机路径，扫描器必须以失败退出，再删除。"""
    bad = ROOT / "tests/offline/_negative_control_probe.py"
    bad.parent.mkdir(parents=True, exist_ok=True)
    scope = bad.parent
    target = Path(tempfile.mkdtemp(prefix="ah-negative-")) / "portability.json"
    try:
        # 拼接而不是直接写字面量，避免公开仓库里出现维护者的开发目录。
        dev_root = "D:" + "\\" + "Agent" + "Hub" + "\\" + "lab"
        bad.write_text('DEV_ROOT = r"%s"\n' % dev_root, encoding="utf-8")
        # 只扫 tests/offline，避免被已安装树的 .venv 掩盖结论。
        proc = run([sys.executable, "-B", "-X", "utf8", "scripts/portability_scan.py",
                    "--root", str(scope), "--mode", "tree", "--json", str(target)])
        try:
            report = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = {}
        ok = proc.returncode == 1 and report.get("blocking_total", 0) >= 1
        rep.add("负向对照：注入私有路径会被扫描器拦下", ok,
                "exit=%d blocking=%s" % (proc.returncode, report.get("blocking_total")))
    finally:
        try:
            bad.unlink()
        except OSError:
            pass


def check_unittests(rep: Report) -> None:
    suites = [
        ("personal/面板单元测试", ["-m", "unittest", "discover", "-s", "tests", "-t", ".", "-q"]),
        ("Antigravity 适配器单元测试", ["-m", "unittest", "discover", "-s", "adapters/antigravity/tests", "-q"]),
    ]
    # worker 证据默认落在 personal/workers/evidence；测试必须写到临时目录，
    # 否则每跑一次回归都会在候选树里堆运行证据。
    with tempfile.TemporaryDirectory(prefix="agenthub-worker-state-") as worker_state, \
            tempfile.TemporaryDirectory(prefix="agenthub-test-data-") as test_data:
        env = {
            "AGENTHUB_PERSONAL_WORKERS_STATE": worker_state,
            "AGENTHUB_PERSONAL_WORKERS_EVIDENCE": worker_state + "/evidence",
            "AGENTHUB_DATA_ROOT_MODE": "test",
            "AGENTHUB_TEST_DATA_ROOT": test_data,
            "AGENTHUB_DATA_DIR": "",
            "PYTHONPATH": os.pathsep.join((str(ROOT), str(ROOT / "src"))),
        }
        for name, args in suites:
            proc = run([sys.executable, "-B", "-X", "utf8"] + args, timeout=600, extra_env=env)
            tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-4:])
            ok = proc.returncode == 0 and "FAILED" not in tail
            rep.add(name, ok, tail)
        leftover = list((ROOT / "src/personal/workers").glob("*")) if (ROOT / "src/personal/workers").exists() else []
        generated = [p.name for p in leftover if p.name in {"evidence", "runs"}]
        rep.add("单元测试未在候选树写入运行证据", not generated, "generated: " + ", ".join(generated))

        projects = ROOT / "projects"
        stray = []
        if projects.exists():
            stray = [p.name for p in projects.iterdir()
                     if p.is_dir() and re.match(r"^(imp_external_|cn_demo_)", p.name)]
        rep.add("单元测试未残留临时项目", not stray, "stray: " + ", ".join(stray))


def check_ui_static(rep: Report) -> None:
    skin = (ROOT / "src/personal/panel/skin.css").read_text(encoding="utf-8", errors="replace")
    rep.add("深色模式同时支持系统与手动开关",
            'prefers-color-scheme: dark' in skin and 'html[data-theme="dark"]' in skin)
    rep.add("hidden 属性不会被旧样式覆盖", "[hidden]" in skin and "display: none !important" in skin)
    rep.add("窄屏禁止整页横向溢出", "overflow-x: hidden" in skin)
    rep.add("统一面板有可执行的浏览器回归",
            (ROOT / "tests/panel_browser.test.cjs").is_file())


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

"""AgentHub V1.4 · 项目级工具与工作流整合。

只整合"真的会用到"的五类工具，不追求连接数量，也不修改全局 MCP：

  1. 本地测试        —— 真实执行项目 tests/（unittest），返回退出码与日志
  2. Git diff        —— 只读 `git diff --stat` / `git diff`，不提交、不推送
  3. 文件分析        —— 目录/扩展名/入口/测试/TODO 的确定性清点
  4. 项目级 MCP      —— 复用 scripts/v13_mcp_setup.py + v13_mcp_ping.py，
                        配置只写 <project>/.agents/mcp_config.json
  5. 五套工作流模板  —— 复用 personal/templates.py，不复制产物

所有工具都是"按需调用"，没有任何后台自动连接。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
STATE_NAME = ".agenthub_personal"
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", STATE_NAME, "runs",
             ".mypy_cache", ".pytest_cache", "dist", "build"}
TEXT_EXT = {".py", ".md", ".txt", ".json", ".toml", ".cfg", ".ini", ".yml", ".yaml",
            ".html", ".css", ".js", ".ts", ".c", ".h", ".cpp", ".rs", ".go", ".java"}


def _project(project) -> Path:
    path = Path(project).expanduser()
    if not path.is_absolute():
        path = WORKSPACE / path
    path = path.resolve()
    if not path.is_dir():
        raise FileNotFoundError("项目目录不存在: %s" % path)
    return path


def _run(cmd, cwd, timeout=120, env=None):
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              env=env or os.environ.copy())
        return {"exit_code": proc.returncode, "stdout": proc.stdout or "",
                "stderr": proc.stderr or ""}
    except FileNotFoundError as exc:
        return {"exit_code": None, "error": str(exc), "stdout": "", "stderr": ""}
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "error": "timeout after %ss" % timeout, "stdout": "", "stderr": ""}


# --------------------------------------------------------------------------
# 清单
# --------------------------------------------------------------------------
def inventory(project=None) -> dict:
    from personal import templates

    items = [
        {"id": "local_tests", "label": "本地测试", "kind": "local",
         "status": "READY", "detail": "python -m unittest discover -s tests -v",
         "writes": "results/tool_test_*.log（不覆盖 state 里的官方测试证据）"},
        {"id": "file_analysis", "label": "文件分析", "kind": "local",
         "status": "READY", "detail": "确定性清点目录、扩展名、入口、测试与 TODO",
         "writes": "无（只读）"},
    ]
    git_ok = bool(_run(["git", "--version"], WORKSPACE)["exit_code"] == 0)
    items.append({"id": "git_diff", "label": "Git diff", "kind": "local",
                  "status": "READY" if git_ok else "UNAVAILABLE",
                  "detail": "git diff --stat / git diff（只读）" if git_ok else "未检测到 git",
                  "writes": "无（只读）"})
    mcp_cfg = ""
    if project:
        try:
            candidate = _project(project) / ".agents" / "mcp_config.json"
            if candidate.is_file():
                mcp_cfg = str(candidate)
        except FileNotFoundError:
            pass
    items.append({"id": "project_mcp", "label": "项目级 MCP", "kind": "mcp",
                  "status": "CONFIGURED" if mcp_cfg else "READY_TO_CONFIGURE",
                  "detail": "ping / list_dir / read_text / sha256_file；只写项目 .agents/mcp_config.json",
                  "writes": "<project>/.agents/mcp_config.json"})
    tpl = templates.list_templates()
    items.append({"id": "workflows", "label": "五套工作流", "kind": "workflow",
                  "status": "READY", "detail": "%d 套模板可载入为可编辑 DAG" % len(tpl["templates"]),
                  "writes": "项目任务 DAG（state.steps）"})
    return {"schema": "agenthub.v14.tools/1", "tools": items,
            "workflows": tpl["templates"],
            "note": "只接入实际需要的工具；未修改全局 MCP，不连接外部网络。"}


# --------------------------------------------------------------------------
# 1. 本地测试
# --------------------------------------------------------------------------
def run_tests(project, timeout: int = 300) -> dict:
    path = _project(project)
    tests = path / "tests"
    if not tests.is_dir():
        return {"ok": False, "status": "NO_TESTS", "detail": "项目没有 tests/ 目录"}
    out_dir = path / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = __import__("datetime").datetime.now().strftime("%Y%m%d_%H%M%S")
    log = out_dir / ("tool_test_%s.log" % stamp)
    result = _run([sys.executable, "-B", "-X", "utf8", "-m", "unittest", "discover",
                   "-s", "tests", "-v"], path, timeout=timeout)
    body = (result.get("stdout") or "") + "\n" + (result.get("stderr") or "")
    log.write_text(body, encoding="utf-8")
    ran = next((ln.strip() for ln in body.splitlines() if ln.startswith("Ran ")), "")
    ok = result.get("exit_code") == 0
    return {"ok": ok, "status": "PASSED" if ok else "FAILED",
            "exit_code": result.get("exit_code"), "ran_line": ran,
            "log": str(log.relative_to(path)).replace(os.sep, "/"),
            "tail": "\n".join(body.splitlines()[-25:])}


# --------------------------------------------------------------------------
# 2. Git diff
# --------------------------------------------------------------------------
def git_diff(project, max_lines: int = 400) -> dict:
    path = _project(project)
    probe = _run(["git", "rev-parse", "--is-inside-work-tree"], path)
    if probe.get("exit_code") != 0:
        return {"ok": False, "status": "NOT_A_GIT_REPO",
                "detail": (probe.get("stderr") or probe.get("error") or "").strip()[:300]}
    stat = _run(["git", "diff", "--stat"], path)
    diff = _run(["git", "diff"], path)
    lines = (diff.get("stdout") or "").splitlines()
    return {"ok": True, "status": "OK",
            "stat": (stat.get("stdout") or "").strip(),
            "changed_files": len([ln for ln in (stat.get("stdout") or "").splitlines() if "|" in ln]),
            "diff_head": "\n".join(lines[:max_lines]),
            "truncated": len(lines) > max_lines,
            "line_count": len(lines)}


# --------------------------------------------------------------------------
# 3. 文件分析
# --------------------------------------------------------------------------
def analyze(project, limit: int = 4000) -> dict:
    path = _project(project)
    ext_counts, dirs, todo, tests_hit, entries = {}, set(), [], [], []
    files = 0
    total = 0
    for root, subdirs, names in os.walk(path):
        subdirs[:] = [d for d in subdirs if d not in SKIP_DIRS]
        rel_root = Path(root).relative_to(path)
        if rel_root.parts:
            dirs.add(rel_root.parts[0])
        for name in names:
            files += 1
            try:
                size = Path(root, name).stat().st_size
            except OSError:
                size = 0
            total += size
            suffix = Path(name).suffix.lower()
            ext_counts[suffix or "(no ext)"] = ext_counts.get(suffix or "(no ext)", 0) + 1
            if name.startswith("test_") or rel_root.parts[:1] == ("tests",):
                tests_hit.append(str(Path(rel_root, name)).replace(os.sep, "/"))
            if suffix == ".py" and name in ("main.py", "app.py", "__main__.py", "cli.py"):
                entries.append(str(Path(rel_root, name)).replace(os.sep, "/"))
            if size < 512 * 1024 and suffix in TEXT_EXT:
                try:
                    body = Path(root, name).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    body = ""
                for idx, line in enumerate(body.splitlines(), start=1):
                    if "TODO" in line or "FIXME" in line:
                        todo.append({"path": str(Path(rel_root, name)).replace(os.sep, "/"),
                                     "line": idx, "text": line.strip()[:120]})
        if files > limit:
            break
    return {"schema": "agenthub.v14.analysis/1",
            "path": str(path), "files": files, "bytes": total,
            "top_dirs": sorted(dirs)[:20],
            "extensions": dict(sorted(ext_counts.items(), key=lambda kv: kv[1], reverse=True)[:12]),
            "entry_candidates": entries[:10],
            "tests": tests_hit[:20], "test_count": len(tests_hit),
            "todos": todo[:20], "todo_count": len(todo),
            "truncated": files > limit}


# --------------------------------------------------------------------------
# 4. 项目级 MCP
# --------------------------------------------------------------------------
def mcp_setup(project, sandbox: str | None = None) -> dict:
    path = _project(project)
    root = Path(sandbox).resolve() if sandbox else path
    script = WORKSPACE / "scripts" / "v13_mcp_setup.py"
    if not script.is_file():
        return {"ok": False, "error": "缺少 scripts/v13_mcp_setup.py"}
    result = _run([sys.executable, "-B", "-X", "utf8", str(script),
                   "--project", str(path), "--sandbox", str(root)], WORKSPACE, timeout=120)
    return {"ok": result.get("exit_code") == 0, "exit_code": result.get("exit_code"),
            "stdout": (result.get("stdout") or "").strip()[-800:],
            "stderr": (result.get("stderr") or "").strip()[-400:],
            "config": str(path / ".agents" / "mcp_config.json")}


def mcp_probe(project, read_path: str = "hello.txt") -> dict:
    path = _project(project)
    script = WORKSPACE / "scripts" / "v13_mcp_ping.py"
    if not script.is_file():
        return {"ok": False, "error": "缺少 scripts/v13_mcp_ping.py"}
    output = path / "results" / "mcp_ping.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    result = _run([sys.executable, "-B", "-X", "utf8", str(script),
                   "--project", str(path), "--output", str(output),
                   "--read-path", read_path], WORKSPACE, timeout=90)
    doc = {}
    if output.is_file():
        try:
            doc = json.loads(output.read_text(encoding="utf-8-sig"))
        except ValueError:
            doc = {}
    return {"ok": bool(doc.get("ping_ok")), "exit_code": result.get("exit_code"),
            "tools": doc.get("tools", []), "ping_ok": doc.get("ping_ok"),
            "read_text_ok": doc.get("read_text_ok"),
            "evidence": str(output.relative_to(path)).replace(os.sep, "/") if output.is_file() else "",
            "error": (result.get("stderr") or result.get("error") or "").strip()[:400] if result.get("exit_code") else ""}


def dispatch(project, tool: str, payload: dict | None = None) -> dict:
    payload = payload or {}
    tool = str(tool or "").strip()
    if tool == "run_tests":
        return run_tests(project, int(payload.get("timeout") or 300))
    if tool == "git_diff":
        return git_diff(project)
    if tool == "analyze":
        return analyze(project)
    if tool == "mcp_setup":
        return mcp_setup(project, payload.get("sandbox"))
    if tool == "mcp_probe":
        return mcp_probe(project, str(payload.get("read_path") or "hello.txt"))
    raise ValueError("未知工具: %s（可用 run_tests/git_diff/analyze/mcp_setup/mcp_probe）" % tool)

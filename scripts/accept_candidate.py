"""Exercise an offline Windows installation from one verified candidate ZIP."""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

from verify_candidate import require, verify


class Panel:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"
        jar = http.cookiejar.CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(jar))
        text = self.get_page("/")
        meta = re.search(r'name="l05-state-token"\s+content="([^"]+)"', text)
        require(bool(meta and meta.group(1) != "__L05_STATE_TOKEN__") and bool(list(jar)),
                "Console did not establish a local session")
        self.token = meta.group(1)

    def get_page(self, path: str) -> str:
        with self.opener.open(self.base + path, timeout=15) as response:
            return response.read().decode("utf-8")

    def json(self, path: str, body: dict | None = None) -> dict:
        if body is None:
            document = json.loads(self.get_page(path))
        else:
            request = Request(self.base + path, json.dumps(body).encode(),
                              {"Content-Type": "application/json", "Origin": self.base,
                               "X-L05-Token": self.token})
            try:
                with self.opener.open(request, timeout=30) as response:
                    document = json.load(response)
            except HTTPError as error:
                code = json.load(error).get("code") or error.code
                raise ValueError(f"{path} refused: {code}") from None
        require(document.get("ok") is not False,
                f"{path} refused: {document.get('code', 'UNKNOWN')}")
        return document.get("data", document)

    def task_action(self, name: str, **payload) -> dict:
        return self.json("/api/taskcenter/action", {"action": name, "payload": payload})


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def accept(archive: Path, work: Path, *, full_tests: bool, port: int | None,
           approval_window: int = 0) -> dict:
    work.mkdir(parents=True, exist_ok=False)
    data_dir = work / "验收 数据"
    temp_dir = work / "temp"
    temp_dir.mkdir()
    report = {"checks": {}, "task_approval": "NOT_RUN", "task_execution": "NOT_RUN"}
    checks = report["checks"]
    inherited_python = {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"}
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("AGENTHUB_") and key.upper() not in inherited_python}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               AGENTHUB_DATA_DIR=str(data_dir), TEMP=str(temp_dir), TMP=str(temp_dir))
    port = port or free_port()
    env["AGENTHUB_PANEL_PORT"] = str(port)
    install_dir = work / "验收 安装"
    app = install_dir / archive.stem
    installed_python = app / ".venv" / "Scripts" / "python.exe"
    started = False

    def run(label: str, *command: str, timeout: int = 180) -> str:
        log_path = work / (label + ".log")
        started_at = time.monotonic()
        with log_path.open("wb") as log:
            try:
                result = subprocess.run(command, cwd=app, env=env, stdout=log,
                                        stderr=subprocess.STDOUT, timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                checks[label] = {"outcome": "FAIL", "reason": "timeout"}
                raise
        checks[label] = {"outcome": "PASS" if result.returncode == 0 else "FAIL",
                         "exit_code": result.returncode,
                         "duration_ms": round((time.monotonic() - started_at) * 1000)}
        require(result.returncode == 0, f"{label} failed with exit code {result.returncode}")
        return log_path.read_text(encoding="utf-8", errors="replace")

    def cmd(label: str, filename: str, *args: str, timeout: int = 180) -> str:
        return run(label, "cmd.exe", "/d", "/c", filename, *args, timeout=timeout)

    def source_digest(label: str) -> str:
        stdout = run(label, str(installed_python), "-c",
                     "from agenthub_runtime.version import source_digest; print(source_digest()['sha256'])")
        return stdout.strip().splitlines()[-1]

    try:
        report["candidate"] = verify(archive, install_dir)
        checks["zip_integrity"] = {"outcome": "PASS"}
        version = json.loads((app / "VERSION.json").read_text(encoding="utf-8-sig"))
        require(not (app / "config.json").exists(), "ZIP contains device-specific first-run configuration")
        cmd("install", "install.cmd", "--python", sys.executable, timeout=600)
        cmd("wizard", "wizard.cmd", "--client", "local", "--mode", "offline",
            "--data-root", str(data_dir), "--port", str(port), "--yes")
        require(source_digest("digest_after_wizard") == version["source_digest"], "Install changed source identity")

        started = True
        cmd("start", "start.cmd", "--port", str(port), "--no-browser")
        cmd("start_again", "start.cmd", "--port", str(port), "--no-browser")
        require("Already running" in (work / "start_again.log").read_text(encoding="utf-8", errors="replace"),
                "Second start did not report the running instance")
        panel = Panel(port)
        health = panel.json("/api/l05/health")
        model = panel.json("/api/v040/model")
        require(bool(health["ok"]) and model["build_id"] == version["build_id"] and model["source"] == "live",
                "Health or console identity is incorrect")
        require(all(name in model for name in ("home", "projects", "tasks", "ai", "workspace", "testing", "dev", "settings")),
                "Console model does not expose all eight views")
        for page in ("/projects", "/task_center.html", "/testing.html", "/devops.html", "/integration.html"):
            require("<html" in panel.get_page(page).lower(), f"Console page unavailable: {page}")
        checks["installed_pages"] = {"outcome": "PASS", "pages": 5, "views": 8}

        project = work / "示例 工程"
        project.mkdir()
        (project / "README.md").write_text("# Candidate smoke project\n\nCheck string normalization.\n", encoding="utf-8")
        (project / "src").mkdir()
        (project / "src" / "sample.py").write_text("def normalize(value):\n    return value.strip()\n", encoding="utf-8")
        plan = panel.json("/api/s03/action", {"action": "import-plan", "path": str(project),
                                             "import_mode": "attach", "name": "Candidate smoke project"})
        require(bool(plan["can_apply"]), "Project could not be imported")
        imported = panel.json("/api/s03/action", {"action": "import-apply", "token": plan["token"]})
        require(imported.get("status") == "READY" and imported.get("ok") is True
                and imported.get("task_ready") is True, "Import did not become task-ready")
        project_id = imported["project_id"]
        checks["project_import"] = {"outcome": "PASS", "project_id": project_id}

        form = panel.json("/api/taskcenter/form")
        alias = "s03-" + project_id.replace("_", "-").lower()
        source = next(s for s in form["sources"] if any(p["id"] == alias for p in s.get("projects", [])))
        composed = panel.task_action("draft-compose", source=source["id"], project_id=alias,
                                     goal="Verify the sample normalizes whitespace", template="A_quick_fix")
        if not composed["check"]["ok"]:
            (work / "draft_validation.json").write_text(json.dumps(composed["check"], ensure_ascii=False),
                                                         encoding="utf-8")
            raise ValueError("Task validation did not pass (see draft_validation.json)")
        draft = composed["draft"]
        staged = panel.task_action("draft-write", source=source["id"], draft=draft, staged_only=True)["result"]
        require(Path(staged["staged"]).is_file() and not staged.get("written"), "Stage-only draft was not saved")
        written = panel.task_action("draft-write", source=source["id"], draft=draft)["result"]
        require(bool(written["written"]) and Path(written["path"]).is_file(), "Validated task did not reach the inbox")
        task_id = draft["task_id"]
        cmd("task_scan", "agenthub-admin.cmd", "task-scan")
        task = json.loads(cmd("task_readback", "agenthub-admin.cmd", "task-show", task_id, "--json"))
        require(task["task"]["state"] == "RECEIVED", "Local ledger did not receive the task")
        checks["draft_roundtrip"] = {"outcome": "PASS", "task_id": task_id, "state": "RECEIVED"}
        if approval_window:
            pending = {"app": str(app), "task_id": task_id, "port": port,
                       "command": f"agenthub-admin.cmd task-approve {task_id}"}
            (work / "approval-pending.json").write_text(json.dumps(pending, ensure_ascii=False),
                                                        encoding="utf-8")
            print("Waiting for interactive local approval for " + task_id, flush=True)
            deadline = time.monotonic() + approval_window
            task_url = "/api/taskcenter/task?" + urlencode({"source": source["id"], "task_id": task_id})
            while time.monotonic() < deadline:
                task = panel.json(task_url)["task"]
                if task["state"] == "APPROVED":
                    report["task_approval"] = "PASS"
                    cmd("task_run", "agenthub-admin.cmd", "task-run", task_id)
                    result = json.loads(cmd("task_result", "agenthub-admin.cmd", "task-result", task_id, "--json"))
                    require(result["status"] == "SUCCEEDED" and bool(result.get("text"))
                            and len(result.get("sha256") or "") == 64,
                            "Local task result did not confirm success")
                    cmd("task_export", "agenthub-admin.cmd", "task-export", task_id, "--json")
                    report["task_execution"] = "PASS"
                    break
                if task["state"] != "RECEIVED":
                    break
                time.sleep(3)

        preview = panel.json("/api/taskcenter/report?" + urlencode({"scope": "full", "source": source["id"], "save": 1}))
        require(preview["save_ignored"] and preview["text"] and not preview.get("written"),
                "Task report preview did not stay read-only")
        task_report = panel.task_action("report-write", scope="full", source=source["id"])["result"]
        target = Path(task_report["path"])
        require(target.resolve().is_relative_to(data_dir) and digest(target) == task_report["sha256"]
                and task_id in task_report["text"] and target.read_text(encoding="utf-8") == task_report["text"],
                "Stored task report content or digest differs")
        checks["task_report"] = {"outcome": "PASS", "sha256": task_report["sha256"]}

        job = panel.json("/api/l05/testing/run",
                         {"target": "node_a", "channels": ["loopback"], "tools": False, "label": "candidate"})["job"]
        deadline = time.monotonic() + 180
        while job["status"] not in ("done", "failed") and time.monotonic() < deadline:
            time.sleep(1)
            job = panel.json("/api/l05/testing/job?" + urlencode({"id": job["id"]}))
        require(job["status"] == "done", "The bundled loopback testing job did not finish")
        query = urlencode({"run_id": job["run_id"]})
        result = panel.json("/api/l05/testing/run?" + query)
        testing_report = panel.json("/api/l05/testing/report?" + query)
        report_path = data_dir / "testing_studio" / "runs" / job["run_id"] / "REPORT.md"
        counts = result["counts"]
        require(result["run_id"] == job["run_id"] == testing_report["run_id"]
                and counts["total"] > 0 and counts["total"] == counts["pass"]
                and testing_report["markdown"] and testing_report["sha256"] == digest(report_path),
                "Loopback results or report digest did not match")
        checks["loopback_report"] = {"outcome": "TEST_ONLY", "run_id": job["run_id"],
                                     "counts": counts, "sha256": testing_report["sha256"]}

        doctor = json.loads(cmd("runtime_doctor", "runtime_doctor.cmd", "--json"))
        require(doctor.get("status") == "OK" and not doctor.get("issues"),
                "Installed runtime doctor reported unresolved issues")
        selector = work / "runtime-selector"
        selector.mkdir()
        env["AGENTHUB_RUNTIME_SELECTOR"] = str(selector)
        cmd("runtime_register", "runtime_switch.cmd", "register", "--profile", "dev", "--app-root", str(app))
        cmd("runtime_activate", "runtime_switch.cmd", "activate",
            "--profile", "dev", "--app-root", str(app))
        status = json.loads(cmd("runtime_status", "runtime_switch.cmd", "status", "--app-root", str(app)))
        active = status.get("active") or {}
        require(status.get("active_profile") == "dev" and active.get("drift") is False
                and active.get("build_id") == version["build_id"],
                "Runtime selector did not confirm the active candidate identity")
        require(source_digest("digest_after_execution") == version["source_digest"],
                "Running the console changed source identity")
        cmd("stop", "stop.cmd")
        started = False
        with socket.socket() as connection:
            require(connection.connect_ex(("127.0.0.1", port)) != 0, "Console port remained occupied")
        checks["port_released"] = {"outcome": "PASS"}
        if full_tests:
            cmd("installed_tests", "run_tests.cmd", timeout=1200)
        require(source_digest("digest_after_tests") == version["source_digest"],
                "Installed tests changed source identity")

        run("backup_restore", str(installed_python), "-c", """
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path('tools/af05_migration').resolve()))
from ahmig import backup
root = Path(os.environ['AGENTHUB_DATA_DIR'])
probe = root / 'acceptance-recovery.txt'
probe.write_bytes(b'before')
snapshot = backup.create(root, root.parent / 'snapshots', method='mirror')
assert backup.verify(snapshot['snapshot_dir'], expected_manifest_sha256=snapshot['manifest_sha256'])['ok']
probe.write_bytes(b'after')
restored = backup.restore(snapshot['snapshot_dir'], root)
assert restored['ok'] and restored['tree_matches_snapshot'] and probe.read_bytes() == b'before'
print('Verified snapshot and restored isolated data bytes')
""")
        report["outcome"] = ("PASS" if report["task_execution"] == "PASS"
                             else "PARTIAL" if approval_window else "SMOKE_PASS")
        return report
    except Exception:
        report["outcome"] = "FAIL"
        raise
    finally:
        try:
            if started:
                try:
                    cmd("cleanup_stop", "stop.cmd")
                except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                    print(f"Console cleanup failed: {error}", file=sys.stderr)
        finally:
            (work / "acceptance.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                                  encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--full-tests", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--approval-window", type=int, default=0,
                        help="Seconds to wait for an operator to approve the sample task in a separate local terminal")
    args = parser.parse_args()
    result = accept(args.archive.resolve(), args.work.resolve(), full_tests=args.full_tests,
                    port=args.port, approval_window=args.approval_window)
    print(json.dumps(result, ensure_ascii=False))
    if result["outcome"] == "PARTIAL":
        raise SystemExit(2)


if __name__ == "__main__":
    main()

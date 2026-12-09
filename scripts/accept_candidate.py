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


def _validate_execution_history(snapshot: dict, task_id: str, approval_digest: str,
                                version: dict) -> None:
    tasks, attempts = snapshot.get('tasks') or [], snapshot.get('attempts') or []
    require(len(tasks) == 1 and tasks[0].get('task_id') == task_id
            and tasks[0].get('state') == 'SUCCEEDED' and len(attempts) == 1,
            'Execution history must contain one successful task and one attempt')
    attempt = attempts[0]
    require(attempt.get('task_id') == task_id and attempt.get('outcome') == 'SUCCEEDED'
            and attempt.get('approval_digest') == approval_digest
            and attempt.get('build_id') == version['build_id']
            and attempt.get('source_digest') == version['source_digest'],
            'Execution history does not match approval and candidate identity')
    events = [event for event in snapshot.get('events') or []
              if event.get('task_id') == task_id
              and event.get('attempt_id') == attempt.get('attempt_id')]
    lifecycles = {event.get('lifecycle') for event in events}
    require(bool(attempt.get('attempt_id'))
            and {'EXECUTION_STARTED', 'RESULT_PUBLISHED'}.issubset(lifecycles),
            'Execution history is missing result publication for this task attempt')


def _validate_persisted_result(task_document: dict, result: dict, task_id: str,
                               expected_sha256: str) -> None:
    require(result.get('verified') is True and len(expected_sha256 or '') == 64
            and result.get('sha256') == expected_sha256
            and 'RESULT_PUBLISHED' in {
                event.get('lifecycle') for event in (task_document.get('ledger') or {}).get('events', [])
                if event.get('task_id') == task_id},
            'Restarted UI did not retain the verified result and execution history')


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


def _snapshot_identifier(snapshot: dict) -> str:
    """Return the backup id without assuming it is duplicated in create() output."""
    explicit = snapshot.get("snapshot_id")
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    snapshot_dir = snapshot.get("snapshot_dir")
    if snapshot_dir:
        identifier = Path(snapshot_dir).name
        if identifier:
            return identifier
    raise ValueError("Backup snapshot result has no usable snapshot identifier")


def _declare_synthetic_project(project_root: Path) -> None:
    """Declare the isolated acceptance project as synthetic and virtual-workers-only.

    The N04 bridge guard refuses any workflow that generates a ``virtual``
    (fake) worker unless the registered project marker explicitly declares both
    ``synthetic`` and ``fake_workers_only``.  The acceptance smoke project is
    such a fixture, so it must be declared honestly rather than relying on the
    ordinary-import default (both flags false).
    """
    marker_path = project_root / "project.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8-sig"))
    require(marker.get("schema") == "agenthub.n02.project/1",
            "Synthetic acceptance project marker has an unexpected schema")
    workflow = marker.setdefault("workflow", {})
    require(isinstance(workflow, dict), "Synthetic project workflow declaration must be an object")
    workflow["synthetic"] = True
    workflow["fake_workers_only"] = True
    marker_path.write_text(json.dumps(marker, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8", newline="\n")

def _backup_restore_probe(root: Path) -> dict:
    """Exercise AF05 in the installed interpreter, including rollback evidence."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "af05_migration"))
    from ahmig import backup
    probe = root / 'acceptance-recovery.txt'
    probe.write_bytes(b'before')
    snapshot = backup.create(root, root.parent / 'snapshots', method='mirror')
    require(backup.verify(snapshot['snapshot_dir'], expected_manifest_sha256=snapshot['manifest_sha256'])['ok'],
            "Backup snapshot verification failed")
    probe.write_bytes(b'after')
    restored = backup.restore(snapshot['snapshot_dir'], root)
    require(restored['ok'] and restored['tree_matches_snapshot'] and probe.read_bytes() == b'before',
            "Backup restore did not restore the original bytes")
    epoch_dir = root / '.ahmig'
    auth_epoch = epoch_dir / 'authorization_epoch.json'
    data_epoch = epoch_dir / 'data_epoch.json'
    tombstone = json.loads((epoch_dir / 'ROLLBACK_STATE.json').read_text(encoding='utf-8-sig'))
    require(not auth_epoch.exists() and not data_epoch.exists()
            and tombstone.get('state') == 'ROLLED_BACK'
            and tombstone.get('authorization_epoch') == 'ABSENT' and tombstone.get('data_epoch') is None,
            "Backup restore did not invalidate the authorization epoch")
    return {
        'ok': True,
        'snapshot_id': _snapshot_identifier(snapshot),
        'snapshot_manifest_sha256': snapshot['manifest_sha256'],
        'tree_matches_snapshot': restored['tree_matches_snapshot'],
        'probe_restored': probe.read_bytes() == b'before',
        'authorization_epoch': 'ABSENT',
        'data_epoch': 'ABSENT',
        'rollback_state': tombstone['state'],
    }


def accept(archive: Path, work: Path, *, full_tests: bool, port: int | None,
           approval_window: int = 0, browser_exe: Path | None = None) -> dict:
    work.mkdir(parents=True, exist_ok=False)
    empty_stdin = work / "empty-stdin.bin"
    empty_stdin.write_bytes(b"")
    data_dir = work / "验收 数据"
    temp_dir = work / "temp"
    temp_dir.mkdir()
    report = {"checks": {}, "task_approval": "NOT_RUN", "task_execution": "NOT_RUN",
              "project_workflow_evidence": "SYNTHETIC", "real_providers": "NOT_RUN"}
    checks = report["checks"]
    inherited_python = {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"}
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("AGENTHUB_") and key.upper() not in inherited_python}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               AGENTHUB_DATA_DIR=str(data_dir), TEMP=str(temp_dir), TMP=str(temp_dir))
    port = port or free_port()
    env["AGENTHUB_PANEL_PORT"] = str(port)
    bypass_vars = ("AGENTHUB_APPROVAL_TEST", "AGENTHUB_DATA_ROOT_MODE",
                   "AGENTHUB_TEST_DATA_ROOT")
    require(not any(name in env for name in bypass_vars),
            "Test-only authorization environment variable reached the candidate")
    checks["authorization_environment"] = {
        "outcome": "PASS", "test_variables_absent": list(bypass_vars)}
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

    def refuse(label: str, filename: str, *args: str, expected_code: str) -> str:
        log_path = work / (label + ".log")
        with log_path.open("wb") as log, empty_stdin.open("rb") as no_tty:
            result = subprocess.run(["cmd.exe", "/d", "/c", filename, *args],
                                    cwd=app, env=env, stdin=no_tty, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=180, check=False)
        output = log_path.read_text(encoding="utf-8", errors="replace")
        passed = (result.returncode != 0 and expected_code in output
                  and "确认短语:" not in output)
        checks[label] = {"outcome": "PASS" if passed else "FAIL",
                         "exit_code": result.returncode, "expected_refusal": expected_code,
                         "stdin": "zero-byte regular file; no approval text transmitted"}
        require(passed, f"{label} did not refuse with {expected_code}")
        return output

    def ledger_snapshot(label: str, task_id: str) -> dict:
        probe = (
            "import json,sqlite3,sys; from pathlib import Path; "
            "p=Path(sys.argv[1]).resolve(); db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True); "
            "db.row_factory=sqlite3.Row; "
            "tables=('tasks','approvals','attempts','events'); "
            "print(json.dumps({t:[dict(r) for r in db.execute('SELECT * FROM '+t+' WHERE task_id=? ORDER BY rowid',(sys.argv[2],))] for t in tables},default=str))")
        output = run(label, str(installed_python), "-c", probe,
                     str(data_dir / "n02" / "var" / "n02.db"), task_id)
        return json.loads(output.strip().splitlines()[-1])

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
        auth_epoch_file = data_dir / ".ahmig" / "authorization_epoch.json"
        data_epoch_file = data_dir / ".ahmig" / "data_epoch.json"
        require(auth_epoch_file.is_file() and data_epoch_file.is_file(),
                "First-run setup did not initialize both AF05 epochs")
        auth_epoch_sha = digest(auth_epoch_file)
        data_epoch_sha = digest(data_epoch_file)
        checks["first_run_af05_initialization"] = {
            "outcome": "PASS", "authorization_epoch_sha256": auth_epoch_sha,
            "data_epoch_sha256": data_epoch_sha}
        require(source_digest("digest_after_wizard") == version["source_digest"], "Install changed source identity")
        if full_tests:
            cmd("installed_tests", "run_tests.cmd", timeout=1200)
            require(source_digest("digest_after_tests") == version["source_digest"],
                    "Installed tests changed the candidate source identity")
            require(digest(auth_epoch_file) == auth_epoch_sha
                    and digest(data_epoch_file) == data_epoch_sha,
                    "Installed tests changed the isolated data-root epochs")
            checks["test_isolation"] = {"outcome": "PASS", "source_digest_stable": True,
                                        "authorization_epoch_stable": True}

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
        second_session = Panel(port)
        require(second_session.json("/api/l05/health").get("ok") is True,
                "A second independent console session could not read the service")
        checks["independent_api_sessions"] = {"outcome": "PASS", "sessions": 2}
        browser_args = ["--browser-exe", str(browser_exe)] if browser_exe else []
        browser = json.loads(run("browser_multitab", "node", "scripts/check_candidate_browser.cjs",
                                 "--port", str(port), "--build-id", version["build_id"], *browser_args))
        require(browser.get("outcome") == "PASS" and browser.get("evidence") == "REAL"
                and browser.get("tabs") == 2 and len(browser.get("rendered_views", [])) == 8
                and browser.get("build_id") == version["build_id"] and browser.get("source") == "live",
                "Installed browser evidence did not match the candidate")
        checks["browser_multitab_ui"] = browser

        project = work / "示例 工程"
        project.mkdir()
        (project / "README.md").write_text("""# Candidate smoke project

Fix the pricing discount order before tax.
""", encoding="utf-8")
        (project / "src").mkdir()
        (project / "tests").mkdir()
        (project / "src" / "pricing.py").write_text("""def subtotal(items):
    return sum(int(item['price']) * int(item['qty']) for item in items)

def total(items, tax_rate=0.1, discount=0.0):
    return round(subtotal(items) * (1 + float(tax_rate)) - float(discount), 2)
""", encoding="utf-8")
        (project / "tests" / "test_pricing.py").write_text("""import unittest
from src.pricing import total

class PricingTest(unittest.TestCase):
    def test_discount_is_applied_before_tax(self):
        self.assertEqual(total([{'price': 100, 'qty': 2}], discount=50), 165.0)

if __name__ == '__main__':
    unittest.main()
""", encoding="utf-8")
        plan = panel.json("/api/s03/action", {"action": "import-plan", "path": str(project),
                                             "import_mode": "attach", "name": "Candidate smoke project"})
        require(bool(plan["can_apply"]), "Project could not be imported")
        imported = panel.json("/api/s03/action", {"action": "import-apply", "token": plan["token"]})
        require(imported.get("status") == "READY" and imported.get("ok") is True
                and imported.get("task_ready") is True, "Import did not become task-ready")
        project_id = imported["project_id"]
        project_alias = "s03-" + project_id.replace("_", "-").lower()
        projected_marker = data_dir / "projects" / "_n02_views" / project_alias / "project.json"
        _declare_synthetic_project(projected_marker.parent)
        checks["project_import"] = {"outcome": "PASS", "project_id": project_id}

        form = panel.json("/api/taskcenter/form")
        alias = project_alias
        source = next(s for s in form["sources"] if any(p["id"] == alias for p in s.get("projects", [])))
        composed = panel.task_action("draft-compose", source=source["id"], project_id=alias,
                                     goal="Fix the pricing discount order so discount is applied before tax, then run the regression tests", template="A_quick_fix")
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
        task_url = "/api/taskcenter/task?" + urlencode({"source": source["id"], "task_id": task_id})
        refuse("unapproved_task_run", "agenthub-admin.cmd", "task-run", task_id,
               expected_code="APPROVAL_REQUIRED")
        refuse("approval_without_tty", "agenthub-admin.cmd", "task-approve", task_id,
               expected_code="requires a real console")
        before = ledger_snapshot("ledger_before_approval", task_id)
        pending_task = before["tasks"][0] if before["tasks"] else {}
        require(pending_task.get("state") == "RECEIVED" and not before["approvals"]
                and not before["attempts"] and not pending_task.get("execution_started_at"),
                "A refused unapproved task changed approval or execution state")
        ui_pending = panel.json(task_url)["task"]
        require(ui_pending.get("state") == "RECEIVED",
                "The UI does not show the backend's RECEIVED state")
        checks["preapproval_fail_closed"] = {"outcome": "PASS", "state": "RECEIVED",
                                              "approval_rows": 0, "attempt_rows": 0}
        if approval_window:
            pending = {"app": str(app), "task_id": task_id, "port": port,
                       "data_root": str(data_dir), "working_directory": str(app),
                       "command": f"agenthub-admin.cmd task-approve {task_id}",
                       "confirmation_phrase": "APPROVE %s %s %s" % (
                           task_id, pending_task["content_sha256"][:10], pending_task["template"])}
            (work / "approval-pending.json").write_text(json.dumps(pending, ensure_ascii=False),
                                                        encoding="utf-8")
            print("Waiting for interactive local approval for " + task_id, flush=True)
            deadline = time.monotonic() + approval_window
            while time.monotonic() < deadline:
                task = panel.json(task_url)["task"]
                if task["state"] == "APPROVED":
                    approved_status = json.loads(cmd(
                        "task_status_after_approval", "agenthub-admin.cmd",
                        "task-status", task_id, "--json"))
                    executable = approved_status.get("executable") or {}
                    require(executable.get("ok") and executable.get("code") == "APPROVED_AND_STABLE",
                            "Approval does not match the current task content and authorization epoch")
                    approved_ledger = ledger_snapshot("ledger_after_approval", task_id)
                    approved_task = approved_ledger["tasks"][0]
                    approvals = approved_ledger["approvals"]
                    require(approved_task.get("state") == "APPROVED" and len(approvals) == 1
                            and not approved_ledger["attempts"],
                            "Approval ledger is not a single approved task with no execution yet")
                    approval_row = approvals[0]
                    fields = ("content_sha256", "file_sha256", "input_digest",
                              "policy_digest", "project_identity", "task_key")
                    require(approval_row.get("decision") == "GRANTED"
                            and approval_row.get("task_id") == task_id
                            and approval_row.get("approved_by")
                            and approval_row.get("console", "").startswith("win32-console TTY")
                            and approval_row.get("approval_digest") == approved_task.get("approval_digest")
                            and all(approval_row.get(key) == approved_task.get(key) for key in fields)
                            and executable.get("authorization_epoch"),
                            "TTY approval evidence does not bind the task, content, policy and epoch")
                    report["approval_evidence"] = {
                        "approved_by": approval_row["approved_by"],
                        "console": approval_row["console"],
                        "approval_digest": approval_row["approval_digest"],
                        "content_sha256": approval_row["content_sha256"],
                        "authorization_epoch": executable["authorization_epoch"]}
                    report["task_approval"] = "PASS"
                    cmd("task_run", "agenthub-admin.cmd", "task-run", task_id)
                    result = json.loads(cmd("task_result", "agenthub-admin.cmd", "task-result", task_id, "--json"))
                    require(result["status"] == "SUCCEEDED" and bool(result.get("text"))
                            and len(result.get("sha256") or "") == 64,
                            "Local task result did not confirm success")
                    cmd("task_export", "agenthub-admin.cmd", "task-export", task_id, "--json")
                    after = ledger_snapshot("ledger_after_execution", task_id)
                    _validate_execution_history(after, task_id, approval_row["approval_digest"], version)
                    ui_done = panel.json(task_url)
                    ui_result = panel.json("/api/taskcenter/result?" + urlencode(
                        {"source": source["id"], "task_id": task_id}))
                    require(ui_done["task"].get("state") == "SUCCEEDED"
                            and (ui_done.get("ledger") or {}).get("state") == "SUCCEEDED"
                            and ui_result.get("verified") is True
                            and ui_result.get("sha256") == result["sha256"],
                            "UI result differs from the ledger")
                    # The workflow runs in an isolated N04 task workspace and
                    # exports its modified files to the outbox; it never mutates
                    # the imported source project.  Verify the declared files in
                    # the exported bundle, not in the source tree.
                    delivered = data_dir / "n02" / "outbox" / "results" / task_id / "files"
                    pricing = (delivered / "src" / "pricing.py").read_text(encoding="utf-8")
                    pricing_tests = (delivered / "tests" / "test_pricing.py").read_text(encoding="utf-8")
                    require("base = subtotal(items) - float(discount)" in pricing
                            and "test_total_with_discount" in pricing_tests,
                            "Approved quick-fix did not export its declared files")
                    checks["business_flow"] = {"outcome": "PASS", "task_id": task_id,
                                               "state": "SUCCEEDED", "attempts": 1,
                                               "result_sha256": result["sha256"]}
                    report["task_execution"] = "PASS"
                    refuse("task_run_replay", "agenthub-admin.cmd", "task-run", task_id,
                           expected_code="ALREADY_EXECUTED")
                    replayed = ledger_snapshot("ledger_after_replay_refusal", task_id)
                    require(len(replayed["attempts"]) == 1
                            and replayed["tasks"][0].get("state") == "SUCCEEDED",
                            "A refused duplicate task-run changed execution history")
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
        require(source_digest("digest_after_tests") == version["source_digest"],
                "Installed tests changed source identity")

        backup_output = run("backup_restore", str(installed_python), "-c",
                            "import json,os,sys; from pathlib import Path; "
                            "sys.path.insert(0, str(Path('scripts').resolve())); "
                            "from accept_candidate import _backup_restore_probe; "
                            "print(json.dumps(_backup_restore_probe(Path(os.environ['AGENTHUB_DATA_DIR'])), ensure_ascii=False))")
        backup_evidence = json.loads(backup_output.strip().splitlines()[-1])
        require(backup_evidence.get("ok") is True
                and backup_evidence.get("tree_matches_snapshot") is True
                and backup_evidence.get("probe_restored") is True
                and backup_evidence.get("authorization_epoch") == "ABSENT"
                and backup_evidence.get("data_epoch") == "ABSENT"
                and backup_evidence.get("rollback_state") == "ROLLED_BACK",
                "Backup restore did not restore bytes or record the expected rollback tombstone")
        checks["backup_restore"] = {
            "outcome": "PASS",
            "snapshot_id": backup_evidence["snapshot_id"],
            "snapshot_manifest_sha256": backup_evidence["snapshot_manifest_sha256"],
            "probe_restored": True,
            "authorization_epoch": "ABSENT",
            "data_epoch": "ABSENT",
            "rollback_state": "ROLLED_BACK",
        }
        meta = json.loads((data_dir / "data_root.meta.json").read_text(encoding="utf-8-sig"))
        require(meta.get("build_id") == version["build_id"],
                "Data-root identity no longer matches this candidate")
        cmd("restart_after_restore", "start.cmd", "--port", str(port), "--no-browser")
        started = True
        restarted_panel = Panel(port)
        restarted_health = restarted_panel.json("/api/l05/health")
        restarted_model = restarted_panel.json("/api/v040/model")
        expected_state = "SUCCEEDED" if report["task_execution"] == "PASS" else "RECEIVED"
        restarted_task = restarted_panel.json(task_url)
        require(restarted_health.get("ok") and restarted_model.get("build_id") == version["build_id"]
                and restarted_task["task"].get("state") == expected_state
                and (restarted_task.get("ledger") or {}).get("state") == expected_state,
                "A new UI session did not read back the persisted task after restart")
        tombstone = json.loads((data_dir / ".ahmig" / "ROLLBACK_STATE.json").read_text(encoding="utf-8-sig"))
        require(not auth_epoch_file.exists() and not data_epoch_file.exists()
                and tombstone.get("state") == "ROLLED_BACK"
                and tombstone.get("authorization_epoch") == "ABSENT"
                and tombstone.get("data_epoch") is None,
                "Restart recreated AF05 epochs or lost the rollback tombstone")
        rollback_status = json.loads(cmd("task_status_after_rollback", "agenthub-admin.cmd",
                                         "task-status", task_id, "--json"))
        rollback_executable = rollback_status.get("executable") or {}
        require(rollback_executable.get("ok") is False,
                "Task remained executable after rollback removed its authorization epoch")
        if report["task_approval"] == "PASS":
            require(rollback_executable.get("code") == "AUTHORIZATION_EPOCH_ROLLED_BACK",
                    "Previously approved task did not fail closed after epoch rollback")
        checks["rollback_fail_closed"] = {
            "outcome": "PASS",
            "task_execution_allowed": False,
            "code": rollback_executable.get("code"),
            "rollback_state": "ROLLED_BACK",
        }
        if expected_state == "SUCCEEDED":
            persisted_result = restarted_panel.json("/api/taskcenter/result?" + urlencode(
                {"source": source["id"], "task_id": task_id}))
            _validate_persisted_result(restarted_task, persisted_result, task_id,
                                       checks["business_flow"]["result_sha256"])
        require(source_digest("digest_after_restart") == version["source_digest"],
                "Repeated startup changed the candidate source identity")
        checks["restart_and_persistence"] = {"outcome": "PASS", "task_state": expected_state,
                                             "authorization_epoch_reset_on_rollback": True}
        cmd("final_stop", "stop.cmd")
        started = False
        with socket.socket() as connection:
            require(connection.connect_ex(("127.0.0.1", port)) != 0,
                    "Console port remained occupied after final stop")
        checks["final_stop"] = {"outcome": "PASS"}
        report["outcome"] = ("PASS" if report["task_execution"] == "PASS"
                             and checks["browser_multitab_ui"]["outcome"] == "PASS" else "PARTIAL")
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
    parser.add_argument("--browser-exe", type=Path,
                        help="Browser executable for the live two-tab check (defaults to installed Edge)")
    parser.add_argument("--approval-window", type=int, default=0,
                        help="Seconds to wait for an operator to approve the sample task in a separate local terminal")
    parser.add_argument("--ci-non-interactive", action="store_true",
                        help="Accept automated subset only; emits PARTIAL_NO_TTY, never PASS")
    args = parser.parse_args()
    if args.ci_non_interactive and args.approval_window:
        parser.error("CI subset cannot wait for human approval")
    result = accept(args.archive.resolve(), args.work.resolve(), full_tests=args.full_tests,
                    port=args.port, approval_window=args.approval_window,
                    browser_exe=args.browser_exe.resolve() if args.browser_exe else None)
    if args.ci_non_interactive and result["outcome"] == "PARTIAL":
        result["outcome"] = "PARTIAL_NO_TTY"
        (args.work / "acceptance.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    if result["outcome"] != "PASS" and not (args.ci_non_interactive and result["outcome"] == "PARTIAL_NO_TTY"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()

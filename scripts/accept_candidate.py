"""Exercise an offline Windows installation from one verified candidate ZIP."""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import re
import socket
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

from verify_candidate import require, verify
from acceptance_session import save_session, load_session, session_lock, write_launchers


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


def isolated_recovery_probe(live: Path, destination: Path) -> dict:
    """Restore only a stopped disposable copy; preserve the live authorization."""
    require(not live.is_symlink() and not (getattr(live.lstat(), 'st_file_attributes', 0) & 0x400),
            'Recovery copy refuses a linked data root')
    live, destination = live.resolve(), destination.resolve()
    require(not destination.is_relative_to(live) and not live.is_relative_to(destination),
            'Recovery copy must be separate from the live data root')
    for directory, folders, files in os.walk(live, followlinks=False):
        for name in folders + files:
            path = Path(directory) / name
            info = path.lstat()
            require(not path.is_symlink() and not (getattr(info, 'st_file_attributes', 0) & 0x400),
                    'Recovery copy refuses links and reparse points')
    shutil.copytree(live, destination)
    result = _backup_restore_probe(destination)
    result['scope'] = 'DISPOSABLE_COPY'
    return result


def _record_successful_task(report):
    """Discard pause-only hints after the ledger and result have been verified."""
    report["task_execution"] = "PASS"
    report["observed_task_state"] = "SUCCEEDED"
    report.pop("next_step", None)
    report.pop("executable", None)


def accept(archive: Path, work: Path, *, full_tests: bool, port: int | None,
           approval_window: int = 0, browser_exe: Path | None = None,
           resume: bool = False, prepare: bool = False) -> dict:
    work = work.resolve()
    if not resume:
        work.mkdir(parents=True, exist_ok=False)
    require(work.is_dir(), 'Acceptance session directory does not exist')
    with session_lock(work):
        return _accept(archive, work, full_tests=full_tests, port=port,
                       approval_window=approval_window, browser_exe=browser_exe,
                       resume=resume, prepare=prepare)


def _accept(archive: Path, work: Path, *, full_tests: bool, port: int | None,
            approval_window: int, browser_exe: Path | None, resume: bool, prepare: bool) -> dict:
    session = load_session(work, archive) if resume else None
    run_dir = work / 'runs' / uuid.uuid4().hex
    run_dir.mkdir(parents=True)
    empty_stdin = work / "empty-stdin.bin"
    empty_stdin.write_bytes(b"")
    data_dir = work / "验收 数据"
    temp_dir = work / "temp"
    temp_dir.mkdir(exist_ok=True)
    report = session['report'] if session else {"checks": {}, "task_approval": "NOT_RUN", "task_execution": "NOT_RUN",
              "project_workflow_evidence": "SYNTHETIC", "real_providers": "NOT_RUN"}
    checks = report["checks"]
    inherited_python = {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"}
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("AGENTHUB_", "L05_")) and key.upper() not in inherited_python}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               AGENTHUB_DATA_DIR=str(data_dir), TEMP=str(temp_dir), TMP=str(temp_dir))
    port = session['port'] if session else (port or free_port())
    env["AGENTHUB_PANEL_PORT"] = str(port)
    bypass_vars = ("AGENTHUB_APPROVAL_TEST", "AGENTHUB_DATA_ROOT_MODE",
                   "AGENTHUB_TEST_DATA_ROOT")
    require(not any(name in env for name in bypass_vars),
            "Test-only authorization environment variable reached the candidate")
    checks["authorization_environment"] = {
        "outcome": "PASS", "test_variables_absent": list(bypass_vars)}
    install_dir = work / "验收 安装"
    app = install_dir / archive.stem
    if session:
        require(Path(session['app']).resolve() == app.resolve()
                and Path(session['data_root']).resolve() == data_dir.resolve(),
                'Session installation paths differ from this candidate')
    installed_python = app / ".venv" / "Scripts" / "python.exe"
    started = False

    def log_path_for(label: str) -> Path:
        path = run_dir / (label + '.log')
        return path if not path.exists() else run_dir / (label + '-' + uuid.uuid4().hex + '.log')

    def run(label: str, *command: str, timeout: int = 180) -> str:
        log_path = log_path_for(label)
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
                         "raw_log": log_path.relative_to(work).as_posix(),
                         "duration_ms": round((time.monotonic() - started_at) * 1000)}
        require(result.returncode == 0, f"{label} failed with exit code {result.returncode}")
        return log_path.read_text(encoding="utf-8", errors="replace")

    def cmd(label: str, filename: str, *args: str, timeout: int = 180) -> str:
        return run(label, "cmd.exe", "/d", "/c", filename, *args, timeout=timeout)

    def refuse(label: str, filename: str, *args: str, expected_code: str) -> str:
        log_path = log_path_for(label)
        with log_path.open("wb") as log, empty_stdin.open("rb") as no_tty:
            result = subprocess.run(["cmd.exe", "/d", "/c", filename, *args],
                                    cwd=app, env=env, stdin=no_tty, stdout=log,
                                    stderr=subprocess.STDOUT, timeout=180, check=False)
        output = log_path.read_text(encoding="utf-8", errors="replace")
        passed = (result.returncode != 0 and expected_code in output
                  and "确认短语:" not in output)
        checks[label] = {"outcome": "PASS" if passed else "FAIL",
                         "exit_code": result.returncode, "expected_refusal": expected_code,
                         "raw_log": log_path.relative_to(work).as_posix(),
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
                     "import sys; from pathlib import Path; "
                     "sys.path.insert(0, str(Path.cwd() / 'src')); "
                     "from agenthub_runtime.version import source_digest; "
                     "print(source_digest()['sha256'])")
        return stdout.strip().splitlines()[-1]

    try:
        if not resume:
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
            require("Already running" in (run_dir / "start_again.log").read_text(encoding="utf-8", errors="replace"),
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
        else:
            require(session['status'] == 'WAITING_APPROVAL', 'Only a pending session can resume')
            report['candidate'] = verify(archive)
            version = json.loads((app / 'VERSION.json').read_text(encoding='utf-8-sig'))
            require(version == session['version'], 'Installed candidate version changed')
            require(source_digest('digest_before_resume') == version['source_digest'],
                    'Installed candidate source changed; refusing resume')
            task_id = session['task_id']
            source = {'id': session['source_id']}
            task_url = '/api/taskcenter/task?' + urlencode({'source': source['id'], 'task_id': task_id})
            auth_epoch_file = data_dir / '.ahmig' / 'authorization_epoch.json'
            data_epoch_file = data_dir / '.ahmig' / 'data_epoch.json'
            auth_epoch_sha = session['epochs']['authorization_epoch.json']
            data_epoch_sha = session['epochs']['data_epoch.json']
            started = True
            cmd('resume_start', 'start.cmd', '--port', str(port), '--no-browser')
            panel = Panel(port)
            pending_task = json.loads(cmd('resume_task_readback', 'agenthub-admin.cmd',
                                          'task-show', task_id, '--json'))['task']

        session = {
            'schema': 'agenthub.acceptance-session/1', 'status': 'WAITING_APPROVAL',
            'archive_sha256': digest(archive), 'app': str(app), 'data_root': str(data_dir),
            'version': version, 'port': port, 'task_id': task_id, 'source_id': source['id'],
            'epochs': {'authorization_epoch.json': auth_epoch_sha, 'data_epoch.json': data_epoch_sha},
            'report': report,
        }
        save_session(work, session)
        if approval_window or prepare or resume:
            pending = {"app": str(app), "task_id": task_id, "port": port,
                       "data_root": str(data_dir), "working_directory": str(app),
                       "command": f"agenthub-admin.cmd task-approve {task_id}",
                       "confirmation_phrase": "APPROVE %s %s %s" % (
                           task_id, pending_task["content_sha256"][:10], pending_task["template"])}
            (work / "approval-pending.json").write_text(json.dumps(pending, ensure_ascii=False),
                                                        encoding="utf-8")
            write_launchers(work, app, archive, data_dir, task_id)
            print("Waiting for interactive local approval for " + task_id, flush=True)
            deadline = time.monotonic() + approval_window
            first_poll = True
            while first_poll or time.monotonic() < deadline:
                first_poll = False
                task = panel.json(task_url)["task"]
                if task["state"] in {"APPROVED", "SUCCEEDED"}:
                    already_executed = task['state'] == 'SUCCEEDED'
                    approved_status = json.loads(cmd(
                        "task_status_after_approval", "agenthub-admin.cmd",
                        "task-status", task_id, "--json"))
                    executable = approved_status.get("executable") or {}
                    require(already_executed or (executable.get("ok") and executable.get("code") == "APPROVED_AND_STABLE"),
                            "Approval does not match the current task content and authorization epoch")
                    approved_ledger = ledger_snapshot("ledger_after_approval", task_id)
                    approved_task = approved_ledger["tasks"][0]
                    approvals = approved_ledger["approvals"]
                    require(approved_task.get("state") == task['state'] and len(approvals) == 1
                            and len(approved_ledger["attempts"]) == (1 if already_executed else 0),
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
                            and (already_executed or executable.get("authorization_epoch")),
                            "TTY approval evidence does not bind the task, content, policy and epoch")
                    report["approval_evidence"] = {
                        "approved_by": approval_row["approved_by"],
                        "console": approval_row["console"],
                        "approval_digest": approval_row["approval_digest"],
                        "content_sha256": approval_row["content_sha256"],
                        "authorization_epoch": executable.get("authorization_epoch"),
                        "recovered_completed_attempt": already_executed}
                    report["task_approval"] = "PASS"
                    if not already_executed:
                        report["task_execution"] = "UNCONFIRMED"
                        report.pop("next_step", None)
                        report["observed_task_state"] = task["state"]
                        cmd("task_run", "agenthub-admin.cmd", "task-run", task_id)
                    result = json.loads(cmd("task_result", "agenthub-admin.cmd", "task-result", task_id, "--json"))
                    require(result["status"] == "SUCCEEDED" and bool(result.get("text"))
                            and len(result.get("sha256") or "") == 64,
                            "Local task result did not confirm success")
                    cmd("task_export", "agenthub-admin.cmd", "task-export", task_id, "--json")
                    history = json.loads(cmd('task_history', 'agenthub-admin.cmd',
                                             'task-history', task_id, '--json'))
                    require(history.get('ok') and history.get('task_id') == task_id
                            and (history.get('current') or {}).get('state') == 'SUCCEEDED'
                            and len(history.get('attempts') or []) == 1
                            and history['attempts'][0].get('approval_digest') == approval_row['approval_digest'],
                            'Public task history does not match the completed approval and attempt')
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
                    _record_successful_task(report)
                    session['report'] = report
                    save_session(work, session)
                    refuse("task_run_replay", "agenthub-admin.cmd", "task-run", task_id,
                           expected_code="ALREADY_EXECUTED")
                    replayed = ledger_snapshot("ledger_after_replay_refusal", task_id)
                    require(len(replayed["attempts"]) == 1
                            and replayed["tasks"][0].get("state") == "SUCCEEDED",
                            "A refused duplicate task-run changed execution history")
                    break
                if task["state"] != "RECEIVED":
                    break
                if prepare or approval_window == 0:
                    break
                time.sleep(min(3, max(0, deadline - time.monotonic())))

        if report['task_execution'] != 'PASS' and (approval_window or prepare or resume):
            state = panel.json(task_url)['task']['state']
            pending_status = json.loads(cmd('pause_task_status', 'agenthub-admin.cmd',
                                            'task-status', task_id, '--json'))
            report['executable'] = pending_status.get('executable') or {}
            observed = pending_status.get('task') or {}
            state = observed.get('state') or state
            if state in {'RECEIVED', 'APPROVED'}:
                try:
                    expires = datetime.fromisoformat(str(observed['expires_at']).replace('Z', '+00:00'))
                    require(expires.tzinfo is not None, 'Unverified expiry')
                    if expires <= datetime.now(timezone.utc):
                        report['executable'] = {'ok': False, 'code': 'DRAFT_EXPIRED'}
                except (KeyError, TypeError, ValueError):
                    report['executable'] = {'ok': False, 'code': 'EXPIRY_UNVERIFIED'}
            blocked = state not in {'RECEIVED', 'APPROVED', 'RUNNING', 'SUCCEEDED'}
            if state in {'RECEIVED', 'APPROVED'} and report['executable'].get('code') not in {
                    'APPROVAL_REQUIRED', 'APPROVED_AND_STABLE', 'ALREADY_EXECUTED'}:
                blocked = True
            outcome = ('BLOCKED' if blocked else 'WAITING_APPROVAL' if state == 'RECEIVED'
                       else 'IN_PROGRESS' if state == 'RUNNING' else 'READY_TO_RESUME')
            report.update(outcome=outcome, observed_task_state=state,
                          next_step=('Inspect task-status and retain the ledger. Rejected, invalidated, expired or terminal tasks need a new task; uncertain attempts need reconciliation.' if blocked else
                                     'Observe the existing attempt, then open resume-acceptance.cmd; do not repeat task-run.' if state == 'RUNNING' else
                                     'Open resume-acceptance.cmd to verify the existing approval/attempt; do not approve again.' if state in {'APPROVED', 'SUCCEEDED'} else
                                     'Open approve-task.cmd in a real Windows console. It resumes verification after successful human approval; neither runner supplies the confirmation answer.'))
            session['status'] = 'BLOCKED' if blocked else 'WAITING_APPROVAL'
            session['report'] = report
            save_session(work, session)
            print('Session paused; task, ledger and authorization epochs preserved.', flush=True)
            return report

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
        selector.mkdir(exist_ok=True)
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

        before_recovery = {p.relative_to(data_dir).as_posix(): digest(p)
                           for p in data_dir.rglob('*') if p.is_file()}
        recovery_root = work / 'recovery-probes' / run_dir.name / 'data'
        backup_output = run('backup_restore', str(installed_python), '-c',
                            'import json,sys; from pathlib import Path; '
                            "sys.path.insert(0, str(Path('scripts').resolve())); "
                            'from accept_candidate import isolated_recovery_probe; '
                            'print(json.dumps(isolated_recovery_probe(Path(sys.argv[1]),Path(sys.argv[2]))))',
                            str(data_dir), str(recovery_root))
        backup_evidence = json.loads(backup_output.strip().splitlines()[-1])
        require(backup_evidence.get('ok') and backup_evidence.get('tree_matches_snapshot')
                and backup_evidence.get('authorization_epoch') == 'ABSENT'
                and backup_evidence.get('scope') == 'DISPOSABLE_COPY',
                'Disposable recovery probe failed')
        require(before_recovery == {p.relative_to(data_dir).as_posix(): digest(p)
                                    for p in data_dir.rglob('*') if p.is_file()},
                'Recovery probe changed the live task data root')
        checks['backup_restore'] = dict(backup_evidence, outcome='PASS', live_data_unchanged=True)
        revoked = run('recovery_epoch_gate', str(installed_python), '-c',
                      "import sys; sys.path.insert(0,'src'); from n02 import epoch_gate; "
                      "r=epoch_gate.status(sys.argv[1]); import json; print(json.dumps(r))",
                      str(recovery_root))
        revoked = json.loads(revoked.strip().splitlines()[-1])
        require(not revoked.get('ok'), 'Restored copy unexpectedly retained execution authorization')
        checks['rollback_fail_closed'] = {'outcome': 'PASS', 'scope': 'DISPOSABLE_COPY',
                                          'code': revoked.get('code'), 'task_execution_allowed': False}
        require(digest(auth_epoch_file) == auth_epoch_sha and digest(data_epoch_file) == data_epoch_sha,
                'The live authorization epoch changed during recovery testing')
        cmd('restart_after_restore', 'start.cmd', '--port', str(port), '--no-browser')
        started = True
        restarted_panel = Panel(port)
        restarted_health = restarted_panel.json('/api/l05/health')
        restarted_model = restarted_panel.json('/api/v040/model')
        expected_state = 'SUCCEEDED' if report['task_execution'] == 'PASS' else 'RECEIVED'
        restarted_task = restarted_panel.json(task_url)
        require(restarted_health.get('ok') and restarted_model.get('build_id') == version['build_id']
                and restarted_task['task'].get('state') == expected_state
                and (restarted_task.get('ledger') or {}).get('state') == expected_state,
                'Restart did not retain task history')
        if expected_state == "SUCCEEDED":
            persisted_result = restarted_panel.json("/api/taskcenter/result?" + urlencode(
                {"source": source["id"], "task_id": task_id}))
            _validate_persisted_result(restarted_task, persisted_result, task_id,
                                       checks["business_flow"]["result_sha256"])
        require(source_digest("digest_after_restart") == version["source_digest"],
                "Repeated startup changed the candidate source identity")
        checks["restart_and_persistence"] = {"outcome": "PASS", "task_state": expected_state,
                                             "live_authorization_epoch_preserved": True, "recovery_scope": "DISPOSABLE_COPY"}
        cmd("final_stop", "stop.cmd")
        started = False
        with socket.socket() as connection:
            require(connection.connect_ex(("127.0.0.1", port)) != 0,
                    "Console port remained occupied after final stop")
        checks["final_stop"] = {"outcome": "PASS"}
        report["outcome"] = ("PASS" if report["task_execution"] == "PASS"
                             and checks["browser_multitab_ui"]["outcome"] == "PASS" else "PARTIAL")
        session['status'] = 'COMPLETE'
        session['report'] = report
        save_session(work, session)
        return report
    except Exception as error:
        report["outcome"] = "FAIL"
        report['failure_reason'] = str(error)
        raise
    finally:
        try:
            if started:
                try:
                    cmd("cleanup_stop", "stop.cmd")
                except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                    print(f"Console cleanup failed: {error}", file=sys.stderr)
        finally:
            (run_dir / "acceptance.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            (work / "acceptance.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                                  encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--full-tests", action="store_true")
    parser.add_argument("--prepare", action="store_true", help="Prepare and pause without a human waiting deadline")
    parser.add_argument("--resume", action="store_true", help="Continue the existing session; never reinstall or reset approvals")
    parser.add_argument("--port", type=int)
    parser.add_argument("--browser-exe", type=Path,
                        help="Browser executable for the live two-tab check (defaults to installed Edge)")
    parser.add_argument("--approval-window", type=int, default=0,
                        help="Seconds to wait for an operator to approve the sample task in a separate local terminal")
    parser.add_argument("--ci-non-interactive", action="store_true",
                        help="Accept automated subset only; emits PARTIAL_NO_TTY, never PASS")
    args = parser.parse_args()
    if args.approval_window < 0:
        parser.error("Approval window must be nonnegative")
    if args.ci_non_interactive and (args.approval_window or args.prepare or args.resume):
        parser.error("CI subset cannot wait for human approval")
    result = accept(args.archive.resolve(), args.work.resolve(), full_tests=args.full_tests,
                    port=args.port, approval_window=args.approval_window,
                    browser_exe=args.browser_exe.resolve() if args.browser_exe else None,
                    resume=args.resume, prepare=args.prepare)
    if args.ci_non_interactive and result["outcome"] == "PARTIAL":
        result["outcome"] = "PARTIAL_NO_TTY"
        (args.work / "acceptance.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    if result["outcome"] != "PASS" and not (args.ci_non_interactive and result["outcome"] == "PARTIAL_NO_TTY"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()

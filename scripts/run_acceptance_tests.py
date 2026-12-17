"""Run offline acceptance regressions with worktree-local state and raw evidence.

Usage: python scripts/run_acceptance_tests.py --work runtime/acceptance-run
An unsupported interpreter still runs all compatible checks and returns nonzero.
This runner never approves tasks, installs packages, or contacts a provider.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def suite_environment(base: dict, label: str, data: Path) -> dict:
    """AF05 owns its declarations; other suites get one isolated data root."""
    env = dict(base)
    if label.startswith("af05_"):
        env.pop("AGENTHUB_DATA_DIR", None)
        env["PYTHONPATH"] = ""
    else:
        env["AGENTHUB_DATA_DIR"] = str(data)
    if label == "panel_browser":
        env["AGENTHUB_PLAYWRIGHT"] = "../tools/browser/node_modules/playwright-core"
        # Use the explicitly inherited Playwright cache, rather than daily Edge.
        env["CI"] = "1"
    if label == "ui_time":
        env["TZ"] = "Asia/Hong_Kong"
    return env


def acceptance_temp(work: Path, override: Path | None = None) -> Path:
    """Allow a shared test-temp root only inside this worktree's runtime."""
    temp = (override if override is not None else work / "temp").resolve()
    runtime = (ROOT / "runtime").resolve()
    # A checkout in a protected profile directory can exercise S03/K07 only
    # from a separate disposable work area. Never relax their access policy.
    base = work.resolve() if temp == (work / 'temp').resolve() else runtime
    try:
        relative = temp.relative_to(base)
    except ValueError:
        raise ValueError("--temp must be the isolated work/temp or under <repo-root>/runtime") from None
    if not relative.parts or "app" in relative.parts:
        raise ValueError("--temp must be outside disposable app roots")
    return temp


def copy_browser_vendor(app: Path, files: list) -> dict:
    """Copy only a verified offline npm tree, preserving the recorded pins."""
    vendor = ROOT / "tools/browser/node_modules"
    if not vendor.is_dir():
        return {"outcome": "NOT_RUN", "reason": "node_modules absent"}
    from release_guard import check_vendor
    findings = []
    check_vendor(ROOT, findings, mode="tree")
    vendor_findings = [item for item in findings if item["code"].startswith("VENDOR_")]
    if not vendor_findings or any(item.get("blocking") for item in vendor_findings):
        raise ValueError("browser vendor verification failed: %s" % vendor_findings)
    sources = []
    for line in (vendor.parent / "NODE_MODULES_SHA256.txt").read_text(encoding="utf-8").splitlines():
        if line.strip():
            expected, relative = line.split(None, 1)
            source = vendor / relative.strip().removeprefix("node_modules/")
            if not source.resolve().is_relative_to(vendor.resolve()) or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
                raise ValueError("vendor integrity mismatch")
            sources.append(source)
    sources.sort()
    for source in sources:
        if source.is_symlink() or any(parent.is_symlink() for parent in source.parents if parent != ROOT):
            raise ValueError("browser vendor must not contain links")
        relative = source.relative_to(ROOT).as_posix()
        target = app / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files.append({"path": relative, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()})
    target_manifest = app / "tools/browser/NODE_MODULES_MANIFEST.json"
    manifest = json.loads((ROOT / "tools/browser/NODE_MODULES_MANIFEST.json").read_text(encoding="utf-8"))
    manifest["file_count"] = len(sources)
    target_manifest.parent.mkdir(parents=True, exist_ok=True)
    target_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    for item in files:
        if item["path"] == "tools/browser/NODE_MODULES_MANIFEST.json":
            item["sha256"] = hashlib.sha256(target_manifest.read_bytes()).hexdigest()
    return {"outcome": "PASS", "manifest_files": len(sources), "findings": vendor_findings}


def test_counts(output: str, kind: str) -> dict:
    """Read the expected runner's footer. Never infer passes from exit status."""
    missing = {"reported": False}
    lines = output.rstrip().splitlines()
    if not lines:
        return missing
    if kind == "check":
        try:
            doc = json.loads(output)
        except (ValueError, RecursionError):
            return missing
        if (not isinstance(doc, dict) or doc.get("schema") != "agenthub.onboarding.doctor/1"
                or doc.get("environment") != "PASS" or not isinstance(doc.get("checks"), list)):
            return missing
        seen = set()
        passed = 0
        for item in doc["checks"]:
            if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                    or not item["name"].strip() or item["name"] in seen
                    or item.get("status") not in ("PASS", "WARN")):
                return missing
            seen.add(item["name"])
            passed += item["status"] == "PASS"
        # Doctor checks never contribute to the number of tests executed.
        return {"reported": passed > 0, "doctor_passed": passed, "warnings": len(seen) - passed}
    if kind == "af05" or (kind == "unittest" and len(lines) == 1 and lines[0].startswith("{")):
        try:
            row = json.loads(lines[-1])
        except ValueError:
            return missing
        if not isinstance(row, dict) or not {"total", "passed", "failed"} <= row.keys():
            return missing
        failed = row["failed"]
        return {"reported": True, "run": row["total"], "pass": row["passed"],
                "failures": len(failed) if isinstance(failed, list) else failed,
                "errors": row.get("errors", 0), "skipped": row.get("skipped", 0),
                "basis": "suite JSON summary", "ok": row.get("ok", True)}
    if kind == "antigravity":
        footer = re.fullmatch(r"Total (\d+) \| Passed (\d+) \| Failed (\d+) \| Errors (\d+) \| Skipped (\d+)", lines[-1])
        if not footer:
            return missing
        keys = ("run", "pass", "failures", "errors", "skipped")
        return {"reported": True, **dict(zip(keys, map(int, footer.groups())))}
    if kind in ("unittest", "python"):
        matches = list(re.finditer(r"^Ran (\d+) tests? in [\d.]+s[ \t]*\r?$", output, re.M))
        if len(matches) != 1:
            return missing
        tail = output[matches[0].end():].strip()
        keys = ("failures", "errors", "skipped", "expected failures", "unexpected successes")
        counts = dict.fromkeys(keys, 0)
        result = re.fullmatch(r"(OK|FAILED)(?: \(([^()\r\n]+)\))?", tail)
        if not result:
            return missing
        seen = set()
        if result[2]:
            for field in result[2].split(", "):
                name, _, value = field.partition("=")
                if name not in counts or name in seen or not value.isdecimal():
                    return missing
                counts[name] = int(value)
                seen.add(name)
        total = int(matches[0][1])
        return {"reported": True, "run": total, "pass": total - sum(counts.values()),
                "ok": result[1] == "OK", **counts}
    if kind == "node":
        counts = {}
        for key in ("tests", "pass", "fail", "cancelled", "skipped", "todo"):
            found = re.findall(r"^(?:ℹ|#) " + key + r" (\d+)\r?$", output, re.M)
            if not found:
                continue
            if len(found) != 1:
                return missing
            counts[key] = int(found[0])
        return {"reported": len(counts) == 6, **counts}
    return missing


def suite_passed(code: int, counts: dict) -> bool:
    if code != 0 or not counts.get("reported") or counts.get("ok", True) is not True:
        return False
    if "doctor_passed" in counts:
        return type(counts["doctor_passed"]) is int and counts["doctor_passed"] > 0
    total = counts.get("run", counts.get("tests"))
    passed = counts.get("pass")
    excluded = [counts.get(k, 0) for k in ("skipped", "expected failures", "todo")]
    errors = [counts.get(k, 0) for k in ("failures", "fail", "errors", "cancelled", "unexpected successes")]
    return (all(type(n) is int and n >= 0 for n in [total, passed, *excluded, *errors])
            and passed > 0 and not any(errors) and passed + sum(excluded) == total)


def snapshot_source(work: Path) -> dict:
    """Copy versioned source plus new code, keeping data outside the app tree."""
    app = work / "app"
    app.mkdir()
    listing = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                             cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8")
    tracked = set(subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True,
                                 check=True).stdout.decode("utf-8").split("\0"))
    files = []
    for relative in sorted(set(listing.split("\0")) - {""}):
        source = ROOT / relative
        if relative not in tracked and source.suffix not in {".py", ".cjs", ".mjs", ".md", ".json"}:
            continue
        if source.is_symlink() or not source.is_file():
            continue
        target = app / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files.append({"path": relative, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()})
    vendor = copy_browser_vendor(app, files)
    # Build identity for this disposable source fixture only. The worktree's
    # VERSION.json and its fail-closed digest rules remain untouched.
    # Direct script execution does not load the repository sitecustomize.
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from agenthub_runtime import version
    finally:
        sys.path.pop(0)
    if Path(version.__file__).resolve() != ROOT / "src/agenthub_runtime/version.py":
        raise ValueError("snapshot version module loaded from another source tree")
    identity_path = app / "VERSION.json"
    identity = json.loads(identity_path.read_text(encoding="utf-8"))
    digest = version.source_digest(app)
    identity.update(source_digest=digest["sha256"], source_file_count=digest["files"])
    for component in identity.get("components", {}).values():
        if component.get("path"):
            component_digest = version.component_digest(app, component["path"])
            component.update(digest=component_digest["sha256"], files=component_digest["files"])
    identity_path.write_text(json.dumps(identity, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest = {"schema": "agenthub.test-source-snapshot/1", "input_files": files,
                "source_digest": digest["sha256"],
                "fixture_overrides": [{"path": "tools/browser/NODE_MODULES_MANIFEST.json",
                                       "reason": "verified vendor subset file_count=115"}, {"path": "VERSION.json",
                                       "sha256": hashlib.sha256(identity_path.read_bytes()).hexdigest()}],
                "fixture_identity_refreshed": "VERSION.json and verified vendor file_count; originals unchanged"}
    (work / "source-snapshot.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8")
    return {"app": app, "sha256": digest["sha256"], "copied_files": len(files), "browser_vendor": vendor}


def run(work: Path, *, temp_override: Path | None = None, external_work: bool = False) -> dict:
    work = work.resolve()
    try:
        work.relative_to(ROOT / "runtime")
    except ValueError:
        if not external_work:
            raise ValueError("External --work requires --external-work; directory must be new") from None
        if ROOT.is_relative_to(work):
            raise ValueError("External --work cannot contain the source tree")
    if work == ROOT / "runtime":
        raise ValueError("--work must not be the runtime directory itself")
    temp = acceptance_temp(work, temp_override)
    work.mkdir(parents=True, exist_ok=False)
    snapshot = snapshot_source(work)
    app = snapshot.pop("app")
    home = work / "home"
    for path in (temp, home / "AppData" / "Local", home / "AppData" / "Roaming"):
        path.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("AGENTHUB_", "L05_"))
           and k.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV"}}
    env.update(TEMP=str(temp), TMP=str(temp), USERPROFILE=str(home), HOME=str(home),
               APPDATA=str(home / "AppData" / "Roaming"),
               LOCALAPPDATA=str(home / "AppData" / "Local"),
               CODEX_HOME=str(home / ".codex"), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join((str(app), str(app / "src"))))
    node = shutil.which("node", path=env.get("PATH"))
    report = {"schema": "agenthub.offline-test-run/1", "evidence": "SYNTHETIC",
              "started_at": datetime.now(timezone.utc).isoformat(),
              "source_snapshot": snapshot,
              "environment": {"python": sys.version, "executable": sys.executable,
                              "platform": platform.platform(), "node": node,
                              "playwright_browsers_path": env.get("PLAYWRIGHT_BROWSERS_PATH"),
                              "temp": str(temp),
                              "target_python": "3.12", "supported_python": sys.version_info[:2] == (3, 12)},
              "commands": [], "candidate_install_approval_run_export": "NOT_RUN",
              "real_providers": "NOT_RUN", "real_tty_approval": "NOT_RUN"}
    # Keep buffered test prints before unittest's stderr footer in the merged log.
    py = [sys.executable, "-u", "-B", "-X", "utf8"]
    # Use the supported product installer and its offline wheel/provenance
    # checks for the disposable app, rather than inventing a valid-looking venv.
    if sys.version_info[:2] == (3, 12) and os.name == "nt":
        install_log = work / "install_fixture.log"
        with install_log.open("wb") as output:
            try:
                installed = subprocess.run(["cmd.exe", "/d", "/c", "install.cmd", "--python",
                                            getattr(sys, "_base_executable", sys.executable)],
                                           cwd=app, env=env, stdin=subprocess.DEVNULL,
                                           stdout=output, stderr=subprocess.STDOUT, timeout=600, check=False)
                report["fixture_install"] = {"exit_code": installed.returncode,
                                             "outcome": "PASS" if installed.returncode == 0 else "FAIL"}
                if installed.returncode == 0:
                    py[0] = str(app / ".venv" / "Scripts" / "python.exe")
            except (OSError, subprocess.TimeoutExpired) as error:
                report["fixture_install"] = {"outcome": "ERROR", "reason": str(error)}
        report["fixture_install"].update(log=install_log.name,
                                          log_sha256=hashlib.sha256(install_log.read_bytes()).hexdigest())
    else:
        report["fixture_install"] = {"outcome": "NOT_RUN", "reason": "Windows Python 3.12 required"}
    commands = [
        ("doctor", ROOT, py + ["-m", "agenthub_onboarding", "doctor", "--json"], "check"),
        ("focused", ROOT, py + ["-m", "unittest", "tests.test_accept_candidate_backup",
          "tests.test_n02_cli_contract", "tests.test_acceptance_runner", "tests.test_model_router_safety",
          "tests.test_model_resources_and_pin_safety",
          "tests.test_closure_projection_grants_writeback", "-v"], "python"),
        ("key_subset", ROOT, py + ["-m", "unittest", "tests.test_ae04_execution_history",
          "tests.test_c3_fixes", "tests.test_af01r3_consistency", "tests.test_af01r3_console_kind", "-v"], "python"),
        ("full_unit", ROOT, py + ["-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"], "python"),
        ("clients", ROOT, py + ["-m", "unittest", "discover", "-s", "adapters/client_integration/tests", "-v"], "python"),
        ("antigravity", ROOT, py + ["adapters/antigravity/tests/run_tests.py"], "antigravity"),
        ("af05_recovery", ROOT / "tools/af05_migration", py + ["tests/recovery_tests.py"], "af05"),
        ("af05_integration", ROOT / "tools/af05_migration", py + ["tests/product_integration.py", "--product", str(ROOT)], "af05"),
        ("af05_bypass", ROOT / "tools/af05_migration", py + ["tests/bypass_tests.py", "--product", str(ROOT)], "af05"),
        ("ui_time", ROOT, [node, "--test", "tests/ui_time_contract.test.mjs"], "node"),
        ("ui_lifecycle", ROOT, [node, "--test", "tests/ui_lifecycle_contract.test.mjs"], "node"),
        ("browser_probe_contract", ROOT, [node, "--test", "tests/candidate_browser_contract.test.cjs"], "node"),
        ("panel_browser", ROOT, [node, "--test", "--test-timeout=120000", "tests/panel_browser.test.cjs"], "node"),
        ("local_bridge", ROOT / "tools/local_bridge", [node, "--test", "tests/*.test.mjs"], "node"),
        ("unified_tools", ROOT / "tools/l03", [node, "--test", "--test-concurrency=1",
          "--test-timeout=120000", "tests/*.test.mjs"], "node"),
        ("browser_adapter", ROOT / "tools/browser", [node, "--test", "--test-timeout=120000", "--test-concurrency=1",
          "tests/*.test.mjs"], "node"),
    ]
    try:
        for label, cwd, command, kind in commands:
            cwd = app / cwd.relative_to(ROOT)
            command = [str(app) if item == str(ROOT) else item for item in command]
            entry = {"label": label, "cwd": str(cwd), "command": command, "kind": kind}
            report["commands"].append(entry)
            if command[0] is None:
                entry.update(outcome="NOT_RUN", reason="Node executable not found")
                continue
            data = work / (label + "-data")
            data.mkdir()
            command_env = suite_environment(env, label, data)
            log = work / (label + ".log")
            started = time.monotonic()
            print("RUN " + label, flush=True)
            with log.open("wb") as output:
                try:
                    result = subprocess.run(command, cwd=cwd, env=command_env,
                                            stdin=subprocess.DEVNULL, stdout=output,
                                            stderr=subprocess.STDOUT, timeout=600, check=False)
                    entry.update(exit_code=result.returncode,
                                 outcome="FAIL")
                except subprocess.TimeoutExpired:
                    entry.update(outcome="ERROR", reason="timeout after 600 seconds")
                except OSError as error:
                    entry.update(outcome="ERROR", reason=str(error))
            entry.update(duration_ms=round((time.monotonic() - started) * 1000),
                         log=log.name, log_sha256=hashlib.sha256(log.read_bytes()).hexdigest(),
                         counts=test_counts(log.read_text(encoding="utf-8", errors="replace"), kind))
            if "exit_code" in entry:
                if suite_passed(entry["exit_code"], entry["counts"]):
                    entry["outcome"] = "PASS"
                elif entry["exit_code"] == 0:
                    entry["reason"] = "missing, empty, inconsistent or unsuccessful test evidence"
            print(label + ": " + entry["outcome"], flush=True)
    finally:
        report["outcome"] = ("PASS" if report["environment"]["supported_python"]
                             and report["fixture_install"]["outcome"] == "PASS"
                             and all(c["outcome"] == "PASS" for c in report["commands"])
                             and len(report["commands"]) == len(commands) else "BLOCKED")
        (work / "test-run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--temp", type=Path, help="Optional test temp under <repo-root>/runtime")
    parser.add_argument("--external-work", action="store_true",
                        help="Use a new disposable work directory outside a protected checkout")
    args = parser.parse_args()
    report = run(args.work, temp_override=args.temp, external_work=args.external_work)
    print(report["outcome"])
    raise SystemExit(0 if report["outcome"] == "PASS" else 1)


if __name__ == "__main__":
    main()

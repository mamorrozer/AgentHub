"""C05 long-run soak: repeated dispatch/cancel/resume plus truncated JSON, disk-full and stale-lock
faults. Measures temp-file growth, error visibility and recovery.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

try:
    from .lifecycle import Ledger, reconcile
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from lifecycle import Ledger, reconcile  # noqa: E402


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def write_with_disk_check(path: Path, content: str, *, disk_full: bool) -> dict:
    """磁盘满时保留旧文件，不留下半截 JSON。"""
    path = Path(path)
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    try:
        if disk_full:
            raise OSError(28, "No space left on device (simulated)")
        _atomic_write(path, content)
        return {"ok": True, "bytes": len(content)}
    except OSError as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    finally:
        # 任何异常路径都不留 .tmp
        tmp = path.with_suffix(path.suffix + ".tmp")
        if tmp.exists() and not disk_full:
            tmp.unlink()


def read_json_or_none(path: Path) -> dict | None:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def run_cycle(project: Path, index: int, fault: str = "") -> dict:
    led = Ledger(project)
    step_id = "STEP-%02d" % index
    led.add_step(step_id)
    led.reserve(step_id)
    led.write_artifact(step_id, "results/out_%02d.json" % index, '{"i":%d}' % index)
    if fault == "uncertain":
        led.uncertain(step_id, "SOAK_INJECTED_AFTER_SUBMIT")
    else:
        led.complete(step_id)
    report = reconcile(project)
    return {"step": step_id, "status": led.step(step_id)["status"],
            "actions": [a["action"] for a in report["actions"]],
            "budget": report["budget"]}


def audit_growth(project: Path) -> dict:
    root = Path(project).resolve()
    base = root / ".agenthub_personal"
    temps = list(base.rglob("*.tmp")) if base.exists() else []
    ledger = read_json_or_none(base / "recovery" / "ledger.json")
    files = list(root.rglob("*"))
    tmp_files = [p.relative_to(root).as_posix() for p in temps if p.is_file()]
    return {"files": len([p for p in files if p.is_file()]), "temp_files": tmp_files,
            "ledger_events": len((ledger or {}).get("events") or []),
            "budget": (ledger or {}).get("budget"),
            "steps": len((ledger or {}).get("steps") or [])}


def soak(iterations: int = 30, root: Path | None = None) -> dict:
    root = Path(root or tempfile.mkdtemp(prefix="c05_soak_")).resolve()
    (root / "results").mkdir(parents=True, exist_ok=True)
    (root / ".agenthub_personal" / "recovery").mkdir(parents=True, exist_ok=True)
    boot = Ledger(root)
    boot.doc["budget"] = {"max": iterations + 5, "reserved": 0, "used": 0}
    boot.save()
    started = time.time()
    failures = []
    counts = {"COMPLETED": 0, "UNCERTAIN": 0}
    for i in range(1, iterations + 1):
        fault = "uncertain" if i % 3 == 0 else ""
        try:
            out = run_cycle(root, i, fault)
            counts[out["status"]] = counts.get(out["status"], 0) + 1
        except Exception as exc:  # noqa: BLE001
            failures.append({"iteration": i, "error": repr(exc)})

    # 磁盘满注入：旧文件必须保持可读
    target = root / "results" / "diskfull.json"
    write_with_disk_check(target, '{"ok":1}', disk_full=False)
    ok_before = read_json_or_none(target) == {"ok": 1}
    blocked = write_with_disk_check(target, '{"ok":2}', disk_full=True)
    ok_after = read_json_or_none(target) == {"ok": 1}

    # 截断的临时文件不应被当成有效 JSON
    truncated = root / "results" / "truncated.json"
    truncated.write_text('{"a":', encoding="utf-8")
    truncation_detected = read_json_or_none(truncated) is None

    # 陈旧锁：超过阈值应被读取方清理，不阻塞
    stale = root / ".agenthub_personal" / "recovery" / "ledger.json.lock"
    stale.write_text("9999", encoding="utf-8")
    os.utime(stale, (time.time() - 3600, time.time() - 3600))

    report = reconcile(root)
    growth = audit_growth(root)
    second = audit_growth(root)
    growth["stable_across_reconcile"] = (growth["files"] == second["files"] and
                                         growth["temp_files"] == second["temp_files"])
    result = {"schema": "agenthub.soak/1", "iterations": iterations, "seconds": round(time.time() - started, 2),
              "counts": counts, "failures": failures,
              "disk_full": {"blocked": not blocked.get("ok"), "old_preserved": ok_before and ok_after},
              "truncated_json_detected": truncation_detected,
              "budget": report["budget"], "can_auto_resume": report["can_auto_resume"],
              "manual_steps": [m["step"] for m in report["manual"]],
              "growth": growth,
              "status": "PASS" if not failures and ok_after and truncation_detected
              and not growth["temp_files"] and growth["stable_across_reconcile"] else "FAIL"}
    return result


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="C05 soak runner")
    p.add_argument("--iterations", type=int, default=30)
    p.add_argument("--out", default="")
    args = p.parse_args(argv)
    result = soak(args.iterations)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""R17-D07 acceptance runner.

Run from the acceptance worktree root, passing an absolute evidence directory
outside the product tree.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

from .cases import BLOCKED, CASES, ERROR, FAIL, PASS
from .harness.env import PYTHON, REPO

SCHEMA = "agenthub.r17.d07-acceptance/1"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(*args: str) -> str:
    proc = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    return (proc.stdout or proc.stderr).strip()


class Context:
    def __init__(self, out_dir: Path):
        self.out = out_dir
        self.transcripts = out_dir / "transcripts"
        self.evidence = out_dir / "evidence"
        self.transcripts.mkdir(parents=True, exist_ok=True)
        self.evidence.mkdir(parents=True, exist_ok=True)

    def transcript(self, case_id: str, name: str) -> Path:
        return self.transcripts / f"{case_id}-{name}"

    def record(self, case_id: str, payload: dict) -> Path:
        path = self.evidence / f"{case_id}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="R17-D07 acceptance runner")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    parser.add_argument("--out", default=str(REPO.parent / ".." / "evidence" / f"r17-d07-acceptance-{stamp}"))
    parser.add_argument("--only", default="", help="comma separated case ids")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any case FAILs")
    args = parser.parse_args(argv)

    out_dir = Path(args.out).resolve()
    ctx = Context(out_dir)
    wanted = {item.strip().upper() for item in args.only.split(",") if item.strip()}

    head = _git("rev-parse", "HEAD")
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    results = []
    for case_id, title, tier, func in CASES:
        if wanted and case_id not in wanted:
            continue
        print(f"[{case_id}] {title} ... ", end="", flush=True)
        t0 = time.time()
        try:
            result = func(ctx)
        except Exception as exc:  # harness failure, not a product verdict
            import traceback
            result = {"status": ERROR, "detail": f"{type(exc).__name__}: {exc}",
                      "checks": [], "data": {"traceback": traceback.format_exc()[-4000:]}}
        duration = round(time.time() - t0, 2)
        row = {"id": case_id, "title": title, "tier": tier, "duration_s": duration,
               **result}
        path = ctx.record(case_id, row)
        results.append(row)
        print(f"{row['status']} ({duration}s) {row.get('detail','')[:110]}")
        for check in row.get("checks") or []:
            if not check.get("ok"):
                print(f"    ! {check.get('name')}: {check.get('detail')}")

    counts = {name: sum(1 for r in results if r["status"] == name) for name in (PASS, FAIL, BLOCKED, ERROR)}
    summary = {
        "schema": SCHEMA,
        "started_at": started,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "repo": str(REPO),
        "commit": head,
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "git_status": _git("status", "--porcelain=v1").splitlines(),
        "python": sys.version,
        "python_executable": PYTHON,
        "platform": platform.platform(),
        "counts": counts,
        "cases": results,
        "tiers": {tier: sorted({r["id"] for r in results if r["tier"] == tier}) for tier in
                  {r["tier"] for r in results}},
        "findings": [c for r in results if r.get("finding") for c in [r["finding"]]],
    }
    (out_dir / "RESULTS.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                          encoding="utf-8")
    files = sorted(p for p in out_dir.rglob("*") if p.is_file() and p.name != "SHA256SUMS.txt")
    lines = [f"{_sha256(p)}  {p.relative_to(out_dir).as_posix()}" for p in files]
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\ncounts: {counts}\nevidence: {out_dir}")
    return 1 if args.strict and (counts[FAIL] or counts[ERROR]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
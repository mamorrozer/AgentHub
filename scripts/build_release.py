#!/usr/bin/env python3
"""Build the clean AgentHub release staging tree, manifest and checksums.

This is the release build rule for v0.4.0-preview.  It deliberately fails closed
when the source still contains a real online budget or a non-empty K07 project
list, except for the runtime sample state that is excluded from the package.

Run from the distribution root:

    python scripts/build_release.py --stage ..\\_stage_v040 --zip ..\\AgentHub_v0.4.0-preview.zip
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

VERSION = "0.4.0-preview"
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
PLAYWRIGHT_CORE = "1.64.0"
PYTHON_MIN = "3.12"
NODE_MIN = "22"

# Directory names that are never release content, wherever they appear.
EXCLUDE_NAMES = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".agenthub_personal",
    ".n01_backup", ".mypy_cache", ".ruff_cache",
}

# Root-relative directories (or prefixes) that hold runtime state.
EXCLUDE_REL_DIRS = {
    "data",
    "projects",
    "workers",
    "runs",
    "evidence",
    "runtime",
    "private",
    "secrets",
    "panel/state",
    "scripts/state",
    "workspace/evidence",
    "workspace/runtime",
    "modules/s05_browser_workspace/var",
    "modules/s05_browser_workspace/evidence",
    "modules/s08_desktop_workspace/runtime",
    "modules/s08_desktop_workspace/evidence",
    "modules/s08_desktop_workspace/tools",
    ".context_store",
    "workspace/V14词频统计",
    "workspace/imp__ext_sample",
    "tools/local_bridge/var",
    "tools/l03/evidence",
    "tools/l03/var",
    "tools/l03/V14词频统计",
    "tools/browser/profiles",
    "tools/browser/downloads",
    "tools/browser/logs",
    "tools/browser/evidence",
    "tools/browser/uploads",
    "tools/browser/var",
}

EXCLUDE_FILE_NAMES = {
    "budget_overrides.json",
    "audit.jsonl",
    "events.jsonl",
    "operations.jsonl",
    "controller.jsonl",
    "l02_events.jsonl",
    "guest_actions.jsonl",
    "guest_audit.jsonl",
    "state.lock",
    "session_index.json",
    "STATE.json",
    "RELEASE_NOTES_v0.2.0-preview.md",
    "REPORT_v0.2.0-preview.md",
    "RELEASE_DRAFT.md",
}
EXCLUDE_SUFFIXES = {".sqlite", ".sqlite3", ".db", ".pyc", ".log"}

REQUIRED_FILES = {
    "install.cmd", "install-browser.cmd", "start.cmd", "stop.cmd",
    "agenthub.cmd", "agenthub-admin.cmd", "START_HERE.md", "README.md", "README.en.md",
    "CHANGELOG.md", "THIRD_PARTY_NOTICES.md", "VERSION.json",
    "config/project_mcp_v030.json", "docs/Q01_DEPLOYMENT.md",
    "agenthub_ux/__init__.py", "ui/start.html", "ui/start.js",
    "panel/n03_panel_config.json",
    "scripts/build_release.py", "app/server/l05_server.py",
    "GITHUB_RELEASE_CHECKLIST.md", "RELEASE_NOTES_v0.4.0-preview.md",
    "licenses/playwright-core-LICENSE", "licenses/playwright-core-NOTICE",
    "tools/browser/package.json", "tools/browser/package-lock.json",
    # v0.4.0 unified modules
    "agenthub_integration/panel_modules.py",
    "agenthub_task_center/panel_api.py",
    "agenthub_projects/api.py",
    "agenthub_model_router/cli.py",
    "agenthub_context/cli.py",
    "testing_studio/agenthub_testing/cli.py",
    "agenthub_devops/cli.py",
    "modules/s05_browser_workspace/agenthub_browser_workspace/service.py",
    "modules/s08_desktop_workspace/agenthub_desktop_workspace/cli.py",
    "config/task_center.template.json",
    "ui/integration.html",
    # v0.4.0 V02 final integration
    "agenthub_integration/model.py",
    "agenthub_integration/project_bridge.py",
    "agenthub_project_identity/__init__.py",
    "agenthub_project_identity/resolver.py",
    "ui/index.html", "ui/app.js", "ui/core.js", "ui/views.js",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def ignored(src: Path, names: list[str], source: Path) -> set[str]:
    rel_dir = Path(src).relative_to(source)
    out = set()
    for name in names:
        if name in EXCLUDE_NAMES or name.startswith("_merge_backup"):
            out.add(name)
            continue
        child = (rel_dir / name).as_posix()
        if child in EXCLUDE_REL_DIRS:
            out.add(name)
            continue
        if any(child.startswith(prefix + "/") for prefix in EXCLUDE_REL_DIRS):
            out.add(name)
            continue
        if name in EXCLUDE_FILE_NAMES:
            out.add(name)
            continue
        if Path(name).suffix.lower() in EXCLUDE_SUFFIXES:
            out.add(name)
    return out


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def clean_k07(path: Path) -> None:
    doc = load_json(path)
    doc["schema"] = "ah-lb.config/2"
    doc["revision"] = "v0.4.0-preview-clean"
    doc["projects"] = []
    doc.setdefault("defaults", {})
    doc.setdefault("agentHub", {})
    doc["agentHub"]["enabled"] = False
    doc["agentHub"]["registry"] = ""
    doc["agentHub"]["releaseRoot"] = ""
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_defaults(root: Path) -> None:
    quota = load_json(root / "config" / "quota_policy.json")
    for client, buckets in (quota.get("budgets") or {}).items():
        if client == "local":
            continue
        for bucket, value in (buckets or {}).items():
            if value != 0:
                raise SystemExit(f"REFUSE: online budget {client}/{bucket}={value} is not zero")
    if quota.get("approvals"):
        raise SystemExit("REFUSE: quota approvals are not empty")

    workers = load_json(root / "config" / "worker_policy.json")
    for client, cfg in (workers.get("defaults") or {}).items():
        if isinstance(cfg, dict) and cfg.get("enabled") is True:
            raise SystemExit(f"REFUSE: worker {client} is enabled by default")

    projects = load_json(root / "tools" / "local_bridge" / "config" / "projects.json")
    if projects.get("projects"):
        raise SystemExit("REFUSE: K07 projects.json is not empty in the release source")


def build(source: Path, stage: Path, version: str) -> dict:
    if stage.exists():
        shutil.rmtree(stage)
    shutil.copytree(source, stage, ignore=lambda s, n: ignored(s, n, source))

    clean_k07(stage / "tools" / "local_bridge" / "config" / "projects.json")
    check_defaults(stage)

    # The frozen digest must describe the packaged tree, not the lab source
    # tree that still holds excluded runtime folders.  Recompute it after the
    # copy/clean step so VERSION.json and the ZIP agree exactly.
    from agenthub_runtime import version as runtime_version
    digest = runtime_version.source_digest(stage)
    version_path = stage / "VERSION.json"
    version_doc = json.loads(version_path.read_text(encoding="utf-8-sig"))
    version_doc["source_digest"] = digest["sha256"]
    version_doc["source_file_count"] = digest["files"]
    version_doc["source_origin"] = "release-package"
    version_doc["built_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    version_path.write_text(json.dumps(version_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    missing = sorted(rel for rel in REQUIRED_FILES if not (stage / rel).is_file())
    if missing:
        raise SystemExit("REFUSE: missing required release files: " + ", ".join(missing))

    files = []
    for path in sorted(stage.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(stage).as_posix()
        if rel in {"MANIFEST.json", "SHA256SUMS"}:
            continue
        files.append({"path": rel, "bytes": path.stat().st_size, "sha256": sha256(path)})

    manifest = {
        "schema": "agenthub.release.manifest/1",
        "product": "AgentHub",
        "version": version,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "python": PYTHON_MIN,
        "node": NODE_MIN,
        "playwright_core": PLAYWRIGHT_CORE,
        "file_count": len(files),
        "runtime_excluded": sorted(EXCLUDE_REL_DIRS),
        "security_defaults": {
            "online_workers": "disabled",
            "online_budget": 0,
            "file_read_authorization": "empty",
            "panel_budget_endpoints": 410,
        },
        "files": files,
    }
    (stage / "MANIFEST.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    sums = []
    for path in sorted(stage.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(stage).as_posix()
        if rel == "SHA256SUMS":
            continue
        sums.append(f"{sha256(path)}  {rel}")
    (stage / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")
    return manifest


def make_zip(stage: Path, zip_path: Path) -> str:
    if zip_path.exists():
        zip_path.unlink()
    # A release ZIP always owns one top-level folder named after the archive;
    # extracting it must never scatter files into the destination directory.
    prefix = zip_path.stem + "/"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                z.write(path, prefix + path.relative_to(stage).as_posix())
    return sha256(zip_path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--stage", type=Path, required=True)
    ap.add_argument("--zip", type=Path, default=None)
    ap.add_argument("--version", default=VERSION)
    args = ap.parse_args()

    source = args.source.resolve()
    stage = args.stage.resolve()
    manifest = build(source, stage, args.version)
    print(f"STAGE  {stage}")
    print(f"FILES  {manifest['file_count']}")
    print(f"VERSION {manifest['version']}")
    if args.zip:
        digest = make_zip(stage, args.zip.resolve())
        args.zip.with_suffix(args.zip.suffix + ".sha256").write_text(
            f"{digest}  {args.zip.name}\n", encoding="utf-8")
        print(f"ZIP    {args.zip}")
        print(f"SHA256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

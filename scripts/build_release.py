#!/usr/bin/env python3
"""Build the clean AgentHub release staging tree, manifest and checksums.

This is the release build rule for v0.4.1 (hygiene patch).  It deliberately
fails closed when the source still contains a real online budget, a non-empty
K07 project list, a developer leftover or a machine path.  The policy itself
lives in ``scripts/release_guard.py`` so the build and the portability scanner
cannot drift apart.

Run from the distribution root:

    # test candidate - licence still undecided, name must say so
    python scripts/build_release.py --edition candidate \\
        --version 0.4.1-preview-candidate --stage ..\\_stage_candidate \\
        --zip ..\\AgentHub_v0.4.1-preview-candidate.zip

    # official release - refuses until the project licence is decided
    python scripts/build_release.py --edition official --version 0.4.1-preview \\
        --stage ..\\_stage_v041 --zip ..\\AgentHub_v0.4.1-preview.zip
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _extra in (str(_ROOT / "src"), str(_ROOT)):
    if _extra not in sys.path:
        sys.path.insert(0, _extra)

from agenthub_runtime.version import (  # noqa: E402
    DIGEST_EXCLUDE_DIRS as DIGEST_EXCLUDE_DIRS_FOR_MANIFEST,
    DIGEST_EXCLUDE_REL as DIGEST_EXCLUDE_REL_FOR_MANIFEST,
)
from release_guard import (  # noqa: E402
    DENY_PATHS, DENY_PREFIXES, DENY_REASONS, EXCLUDE_DIR_NAMES, EXCLUDE_FILE_NAMES,
    EXCLUDE_REL_DIRS, EXCLUDE_SUFFIXES, PLAYWRIGHT_VERSION, guard,
)

def _default_product_version() -> str:
    try:
        doc = json.loads((_ROOT / "VERSION.json").read_text(encoding="utf-8-sig"))
        ver = str(doc.get("version") or "").strip()
        if ver and ver.upper() != "UNKNOWN":
            return ver
    except Exception:
        pass
    return "0.6.1-preview-candidate"


VERSION = _default_product_version()
PYTHON_MIN = "3.12"
NODE_MIN = "22"

REQUIRED_FILES = {
    "install.cmd", "install-browser.cmd", "start.cmd", "stop.cmd",
    "agenthub.cmd", "agenthub-admin.cmd", "START_HERE.md", "README.md", "README.en.md",
    "CHANGELOG.md", "THIRD_PARTY_NOTICES.md", "VERSION.json",
    "config/project_mcp_v030.json", "docs/QUICKSTART_FRIEND.md",
    "src/agenthub_ux/__init__.py", "ui/start.html", "ui/start.js",
    "config/panel/n03_panel_config.template.json",
    "scripts/build_release.py", "src/app/server/l05_server.py",
    "docs/releases/GITHUB_RELEASE_CHECKLIST.md", "docs/releases/RELEASE_NOTES_v0.4.0-preview.md",
    "docs/licenses/playwright-core-LICENSE", "docs/licenses/playwright-core-NOTICE",
    "tools/browser/package.json", "tools/browser/package-lock.json",
    # v0.4.0 unified modules
    "src/agenthub_integration/panel_modules.py",
    "src/agenthub_task_center/panel_api.py",
    "src/agenthub_projects/api.py",
    "src/agenthub_model_router/cli.py",
    "src/agenthub_context/cli.py",
    "src/testing_studio/agenthub_testing/cli.py",
    "src/agenthub_devops/cli.py",
    "src/modules/s05_browser_workspace/agenthub_browser_workspace/service.py",
    "src/modules/s08_desktop_workspace/agenthub_desktop_workspace/cli.py",
    "config/task_center.template.json",
    "ui/integration.html",
    # v0.4.0 V02 final integration
    "src/agenthub_integration/model.py",
    "src/agenthub_integration/project_bridge.py",
    "src/agenthub_project_identity/__init__.py",
    "src/agenthub_project_identity/resolver.py",
    # R17 two-layer orchestration core & B01/B03/B06 integration
    "src/agenthub_orchestration/__init__.py",
    "src/agenthub_orchestration/contracts.py",
    "src/agenthub_orchestration/lifecycle.py",
    "src/agenthub_orchestration/compat.py",
    "src/agenthub_orchestration/control_plane.py",
    "src/agenthub_orchestration/dispatch.py",
    "src/agenthub_orchestration/local.py",
    "src/agenthub_orchestration/resources.py",
    "src/agenthub_orchestration/runtime.py",
    "src/agenthub_model_router/resource_binding.py",
    "src/engine/_orphan_recovery.py",
    "src/engine/execution_supervisor.py",
    "src/engine/_fixture_job.py",
    "src/engine/launch_port.py",
    "src/engine/host_broker_wiring.py",
    "src/engine/_fixture_broker.py",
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
        if name in EXCLUDE_DIR_NAMES or name.startswith("_merge_backup") \
                or name.startswith(".venv"):
            out.add(name)
            continue
        child = (rel_dir / name).as_posix()
        # User packages do not need local experiment paths or raw trial records.
        if child == "docs/evidence" or child in EXCLUDE_REL_DIRS or child in DENY_PATHS:
            out.add(name)
            continue
        if any(child.startswith(prefix + "/") for prefix in EXCLUDE_REL_DIRS):
            out.add(name)
            continue
        if child in DENY_PREFIXES or any(child.startswith(prefix + "/") for prefix in DENY_PREFIXES):
            out.add(name)
            continue
        if name in EXCLUDE_FILE_NAMES:
            out.add(name)
            continue
        if Path(name).suffix.lower() in EXCLUDE_SUFFIXES:
            out.add(name)
            continue
        # Developer leftovers are dropped by the build *and* refused by the
        # guard, so a stage can never carry them silently.
        if Path(name).suffix.lower() in {".bak", ".exe", ".dll", ".pyd", ".orig", ".rej"}:
            out.add(name)
    return out


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


# Each shipped bundle carries its own integrity list.  The rules below mirror
# the bundle's own generator (tools/local_bridge/scripts/build-manifest.mjs,
# tools/l03/tools/hash_manifest.mjs) so a rebuilt stage stays verifiable, and
# the lists are regenerated *after* policy exclusions so they never point at a
# file the package no longer ships.
BUNDLE_RULES = {
    "tools/browser": {
        "skip_dirs": {"node_modules", "var", ".git"},
        "skip_files": {"manifest.json", "SHA256SUMS.txt",
                       "NODE_MODULES_MANIFEST.json", "NODE_MODULES_SHA256.txt"},
        "json_manifest": "manifest.json",
    },
    "tools/local_bridge": {
        "skip_dirs": {"var", "node_modules", ".git"},
        "skip_files": {"SHA256SUMS.txt", "manifest.json",
                       "config/projects.json", "config/demo.json",
                       "evidence/RAW_TEST_LOG.txt", "evidence/TEST_RESULTS.json",
                       "evidence/MCP_TOOL_LIST.json", "evidence/SOURCE_MANIFEST.json"},
        "json_manifest": "",
    },
    "tools/l03": {
        "skip_dirs": {"var", "evidence", "node_modules", ".git"},
        "skip_files": {"SHA256SUMS.txt"},
        "json_manifest": "",
    },
}


def bundle_files(bundle: Path, rule: dict) -> list[str]:
    rows = []
    for dirpath, dirnames, filenames in os.walk(bundle):
        rel_dir = Path(dirpath).relative_to(bundle).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames[:] = sorted(d for d in dirnames if d not in rule["skip_dirs"])
        for name in filenames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            if name in rule["skip_files"] or rel in rule["skip_files"]:
                continue
            rows.append(rel)
    return sorted(rows)


def refresh_bundles(stage: Path) -> dict:
    """Rebuild the shipped integrity lists from the staged tree."""
    summary = {}
    for bundle_rel, rule in BUNDLE_RULES.items():
        bundle = stage / bundle_rel
        if not bundle.is_dir():
            continue
        files = bundle_files(bundle, rule)
        sums = [f"{sha256(bundle / rel)}  {rel}" for rel in files]
        (bundle / "SHA256SUMS.txt").write_text("\n".join(sums) + "\n", encoding="utf-8")
        if rule["json_manifest"]:
            manifest = [{"path": rel, "sha256": sha256(bundle / rel),
                         "bytes": (bundle / rel).stat().st_size} for rel in files]
            (bundle / rule["json_manifest"]).write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        summary[bundle_rel] = len(files)
    return summary


def clean_k07(path: Path, version: str) -> None:
    # A clean checkout never ran the local bridge, so projects.json does not
    # exist there: it is gitignored machine state.  Seeding it from the shipped
    # example keeps `git clone` + build working; the package must carry a
    # cleaned project list either way, so the example is the right template.
    if path.is_file():
        doc = load_json(path)
    else:
        example = path.with_name("projects.example.json")
        if not example.is_file():
            raise SystemExit("REFUSE: 缺少 tools/local_bridge/config/projects.example.json，"
                             "无法生成发行用的项目列表")
        doc = load_json(example)
    doc["schema"] = "ah-lb.config/2"
    doc["revision"] = f"{version}-clean"
    doc["projects"] = []
    doc.setdefault("defaults", {})
    doc.setdefault("agentHub", {})
    doc["agentHub"]["enabled"] = False
    doc["agentHub"]["registry"] = ""
    doc["agentHub"]["releaseRoot"] = ""
    path.parent.mkdir(parents=True, exist_ok=True)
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


def refresh_identity(stage: Path, version: str, build_id: str, channel: str) -> None:
    """Write the candidate identity and make the digests describe this tree.

    ``VERSION.json`` is excluded from the source digest, so the order is
    compute-then-write and a built tree never reports itself as modified.

    The digest helpers live in the *staged* tree, not in the source checkout
    that runs this script, so the stage root is put on ``sys.path`` for the
    duration of the call.  Bytecode writing is disabled: a build must not
    create ``__pycache__`` inside the tree it is about to hash and package.
    """
    stage_str = str(stage.resolve())
    stage_src_str = str((stage / "src").resolve())
    previously = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, stage_src_str)
    sys.path.insert(0, stage_str)
    try:
        from agenthub_runtime import profile, version as runtime_version

        version_path = stage / "VERSION.json"
        doc = json.loads(version_path.read_text(encoding="utf-8-sig"))
        doc["product"] = "AgentHub"
        doc["version"] = version
        doc["channel"] = channel
        doc["build_id"] = build_id
        doc["python_requires"] = ">=3.12,<3.13"
        for component in profile.COMPONENTS:
            record = (doc.get("components") or {}).get(component["id"]) or {}
            digest = runtime_version.component_digest(stage, component["path"])
            record["path"] = component["path"]
            record["digest"] = digest["sha256"]
            record["files"] = digest["files"]
            doc.setdefault("components", {})[component["id"]] = record
        digest = runtime_version.source_digest(stage)
        doc["source_digest"] = digest["sha256"]
        doc["source_file_count"] = digest["files"]
        doc["source_origin"] = "release-package"
        doc["built_at"] = (datetime.now(timezone.utc).replace(microsecond=0)
                           .isoformat().replace("+00:00", "Z"))
        version_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                                encoding="utf-8")
    finally:
        for _p in (stage_str, stage_src_str):
            try:
                sys.path.remove(_p)
            except ValueError:
                pass
        for name in [n for n in list(sys.modules) if n == "agenthub_runtime"
                     or n.startswith("agenthub_runtime.")]:
            sys.modules.pop(name, None)
        sys.dont_write_bytecode = previously


def stage_user_docs(stage: Path) -> None:
    """Keep the established ZIP entry points while tracking documents under docs/."""
    for name in ("README.en.md", "START_HERE.md", "THIRD_PARTY_NOTICES.md", "CHANGELOG.md"):
        source = stage / "docs" / name
        target = stage / name
        text = source.read_text(encoding="utf-8")
        if name in ("README.en.md", "CHANGELOG.md"):
            # Rebase local Markdown and inline HTML links one directory up.
            def rebase(match):
                prefix, url = match.groups()
                if url.startswith(("#", "/")) or ":" in url:
                    return match.group()
                return prefix + (url[3:] if url.startswith("../") else "docs/" + url)
            text = re.sub(r'(href="|src="|\]\()([^")]+)', rebase, text)
        # A rebuilt/installed tree already carries the materialized copy.  It
        # is safe only when byte-identical to the docs/ source; a differing
        # root document is still a hard refusal.
        if target.exists() and target.read_text(encoding="utf-8") != text:
            raise SystemExit(f"REFUSE: duplicate root document: {name}")
        if not target.exists():
            target.write_text(text, encoding="utf-8")


def build(source: Path, stage: Path, version: str, *, edition: str,
          build_id: str, channel: str) -> dict:
    if stage.exists():
        raise SystemExit("REFUSE: stage already exists; choose a new stage to preserve evidence")
    shutil.copytree(source, stage, ignore=lambda s, n: ignored(s, n, source))

    stage_user_docs(stage)

    # Materialize root forwarding shims for secondary launchers stored in scripts/bin/
    # so extracted release packages preserve 100% legacy root *.cmd compatibility.
    bin_dir = stage / "scripts" / "bin"
    if bin_dir.is_dir():
        for cmd_file in sorted(bin_dir.glob("*.cmd")):
            shim = stage / cmd_file.name
            if not shim.exists():
                shim.write_text(
                    f'@echo off\r\ncall "%~dp0scripts\\bin\\{cmd_file.name}" %*\r\nexit /b %ERRORLEVEL%\r\n',
                    encoding="utf-8",
                )

    clean_k07(stage / "tools" / "local_bridge" / "config" / "projects.json", version)
    check_defaults(stage)

    missing = sorted(rel for rel in REQUIRED_FILES if not (stage / rel).is_file())
    if missing:
        raise SystemExit("REFUSE: missing required release files: " + ", ".join(missing))

    vendor_manifest = stage / "tools/browser/NODE_MODULES_MANIFEST.json"
    if vendor_manifest.is_file():
        vendor_doc = load_json(vendor_manifest)
        vendor_doc["file_count"] = sum(1 for p in (vendor_manifest.parent / "node_modules").rglob("*") if p.is_file())
        vendor_manifest.write_text(json.dumps(vendor_doc, indent=2) + "\n", encoding="utf-8")
    refresh_bundles(stage)
    refresh_identity(stage, version, build_id, channel)

    # Hygiene gate: the staged tree itself must be publishable.
    report = guard(stage, mode="package", require_license=edition == "official")
    if not report["ok"]:
        codes = sorted({f["code"] for f in report["findings"] if f.get("blocking")})
        paths = sorted({f["path"] for f in report["findings"] if f.get("blocking")})[:12]
        raise SystemExit("REFUSE: release hygiene gate failed: %s (%s)"
                         % (", ".join(codes), ", ".join(paths)))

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
        "edition": edition,
        "build_id": build_id,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "python": PYTHON_MIN,
        "node": NODE_MIN,
        "playwright_core": PLAYWRIGHT_VERSION,
        "file_count": len(files),
        "runtime_excluded": sorted(p for p in EXCLUDE_REL_DIRS if p != ".github"),
        "repo_only_excluded": [".github"],
        "denied_paths": sorted(DENY_PATHS),
        "excluded_detail": [
            {"path": path, "category": DENY_REASONS[path][0], "reason": DENY_REASONS[path][1]}
            for path in sorted(DENY_PATHS)
        ],
        "digest_excluded_dirs": sorted(DIGEST_EXCLUDE_DIRS_FOR_MANIFEST),
        "digest_excluded_rel": sorted(DIGEST_EXCLUDE_REL_FOR_MANIFEST),
        "license": report["license"],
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
        raise SystemExit("REFUSE: archive already exists; choose a new output path")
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
    ap.add_argument("--build-id", default="")
    ap.add_argument("--channel", default="")
    ap.add_argument("--edition", choices=["candidate", "official"], default="official")
    args = ap.parse_args()

    version = args.version.strip()
    if args.edition == "candidate" and "candidate" not in version.lower():
        raise SystemExit("REFUSE: a candidate build must carry 'candidate' in --version "
                         "(keeps it from competing with an official release)")
    if args.edition == "official" and "candidate" in version.lower():
        raise SystemExit("REFUSE: an official build cannot use a candidate version string")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    build_id = args.build_id.strip() or f"{version}-{stamp}"
    channel = args.channel.strip() or ("candidate" if args.edition == "candidate" else "preview")

    source = args.source.resolve()
    stage = args.stage.resolve()
    manifest = build(source, stage, version, edition=args.edition,
                     build_id=build_id, channel=channel)
    print(f"EDITION {manifest['edition']}")
    print(f"STAGE  {stage}")
    print(f"FILES  {manifest['file_count']}")
    print(f"VERSION {manifest['version']}")
    print(f"BUILD  {manifest['build_id']}")
    print(f"LICENSE {manifest['license'].get('status')}")
    if args.zip:
        digest = make_zip(stage, args.zip.resolve())
        args.zip.with_suffix(args.zip.suffix + ".sha256").write_text(
            f"{digest}  {args.zip.name}\n", encoding="utf-8")
        print(f"ZIP    {args.zip}")
        print(f"SHA256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

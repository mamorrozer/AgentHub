"""Release hygiene policy and guard for AgentHub (P02/P03, AB02 increment).

One module owns *what may never be published*.  ``scripts/build_release.py``
imports the policy to build the staging tree, ``scripts/portability_scan.py``
uses the same deny lists, and this CLI proves the result:

    python scripts/release_guard.py --source <tree> --mode package
    python scripts/release_guard.py --source <tree> --mode tree
    python scripts/release_guard.py --emit-policy policy.json

Modes
-----
``tree``     the repository/source tree: excluded material may still live here
             (internal reports, runtime state), so only non-excluded machine
             paths and committed residue block.
``package``  a staged release tree: nothing excluded may be present at all.

Fail-closed: a finding with ``blocking: true`` means the package must not be
built or shipped.  The project declares the MIT License in root ``LICENSE``;
with no ``LICENSE`` the state is ``UNRESOLVED`` and an official build is refused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import portability_scan  # noqa: E402

PLAYWRIGHT_VERSION = "1.64.0"
PLAYWRIGHT_PACKAGE = "node_modules/playwright-core"
PLAYWRIGHT_HOME = "tools/browser/node_modules"
PLAYWRIGHT_HASH_LIST = "tools/browser/NODE_MODULES_SHA256.txt"

# Recorded hashes for the only wheels that may travel with the package.
EXPECTED_WHEELS = {
    "cryptography-50.0.2-cp311-abi3-win_amd64.whl":
        "7afa5a6602a9f29af1f3a2965f831bae7c9d5d597b7cbb716d41ab3b7d89879c",
    "cffi-2.1.1-cp312-cp312-win_amd64.whl":
        "f53e442b08449d42821fa4a4fba000095af9f62742a500f978a9f557ec44339a",
    "pycparser-3.12-py3-none-any.whl":
        "a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e",
}

# Never release content, wherever it appears.
EXCLUDE_DIR_NAMES = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".agenthub_personal",
    ".n01_backup", ".mypy_cache", ".ruff_cache",
    # Installer artefacts: the bounded install keeps a copy of the previous
    # virtualenv and a checkpoint/log tree next to it.  Both carry the build
    # machine's absolute paths and must never reach a package.
    ".af04_state", ".af04_backup", ".ahmig", ".venv.previous",
    # D06: local site staging and acceptance screenshots belong to the
    # showcase tooling (docs/website/preview.ps1), never to a package.
    ".preview", ".shots",
}

# Root-relative directories that hold runtime state.
EXCLUDE_REL_DIRS = {
    "data", "projects", "workers", "runs", "evidence", "runtime", "private",
    "secrets", "panel/state", "config/panel/state", "scripts/state", "workspace/evidence",
    "workspace/runtime", "src/workspace/evidence", "src/workspace/runtime",
    "modules/s05_browser_workspace/var", "modules/s05_browser_workspace/evidence",
    "src/modules/s05_browser_workspace/var", "src/modules/s05_browser_workspace/evidence",
    "modules/s08_desktop_workspace/runtime", "modules/s08_desktop_workspace/evidence",
    "modules/s08_desktop_workspace/tools", "src/modules/s08_desktop_workspace/runtime",
    "src/modules/s08_desktop_workspace/evidence", "src/modules/s08_desktop_workspace/tools",
    ".context_store", "workspace/V14词频统计", "workspace/imp__ext_sample",
    "src/workspace/V14词频统计", "src/workspace/imp__ext_sample",
    "tools/local_bridge/var", "tools/l03/evidence", "tools/l03/var",
    "tools/l03/V14词频统计", "tools/browser/profiles", "tools/browser/downloads",
    "tools/browser/logs", "tools/browser/evidence", "tools/browser/uploads",
    "tools/browser/var",
    ".github", "tools/browser/node_modules/.bin",
    # Internal host-lifecycle qualification logs remain in the repository but
    # are not product documentation and may contain machine-specific paths.
    "docs/host_lifecycle_evidence",
}

EXCLUDE_FILE_NAMES = {
    "budget_overrides.json", "audit.jsonl", "events.jsonl", "operations.jsonl",
    "controller.jsonl", "l02_events.jsonl", "guest_actions.jsonl",
    "guest_audit.jsonl", "state.lock", "session_index.json", "STATE.json",
    "RELEASE_NOTES_v0.2.0-preview.md", "REPORT_v0.2.0-preview.md", "RELEASE_DRAFT.md",
}

EXCLUDE_SUFFIXES = {".sqlite", ".sqlite3", ".db", ".pyc", ".log"}

# Named files that are dev residue, internal process material or runtime output.
DENY_PATHS = {
    "antigravity/tests/TEST_RESULTS.json",
    "client_integration/tests/TEST_RESULTS.json",
    "adapters/antigravity/tests/TEST_RESULTS.json",
    "adapters/client_integration/tests/TEST_RESULTS.json",
    ".agent_task_codex.txt",
    # internal acceptance/delivery reports - excluded from the package, kept in
    # the repository so the historical evidence is not destroyed
    "docs/V05_INTEGRATION_RESULTS.json",
    "docs/J05_FINAL_ACCEPTANCE_REPORT.md",
    "docs/UI_ACCEPTANCE_REPORT.md",
    "docs/INSTALL_EXPERIENCE_REPORT.md",
    "docs/PORTABILITY_REPORT.md",
    "docs/P02_CORRECTIONS.md",
    "docs/Q01_DEPLOYMENT.md",
    "docs/PRODUCTION_HOST_LIFECYCLE_TEST_REPORT.md",
    "docs/security_qualification/RAW_TEST_LOG.txt",
    "docs/security_qualification/RESULT.json",
    "docs/host_lifecycle_evidence/RESULT.json",
    "RESULT.json",
    "tools/browser/REPORT_K06.md",
    "tools/l03/REPORT_L03.md",
    "tools/local_bridge/K07_REPORT.md",
    # stale v0.3.0 deployment material that describes files not in this package
    "docs/DEPLOY_GUIDE_v0.3.0.md",
    "docs/DEPLOY_CHECKLIST.md",
    # dev residue / author-machine snapshots
    "src/personal/controller/cli.py.l04.bak",
    "src/testing_studio/tools/snap1_probe.exe",
    "panel/n03_panel_config.json",
    "config/panel/n03_panel_config.json",
    # runtime-generated state that must be created per machine
    "config.json", "config.local.json", "first_run.receipt.json", "config/data_root.json",
    "config/panel_port.json",
    "tools/local_bridge/config/demo.json",
    "tools/browser/node_modules/.package-lock.json",
    # NOTE (AD02): tools/local_bridge/config/projects.json is deliberately NOT
    # denied here.  The package has to ship it, because build_release.clean_k07()
    # rewrites it to an empty project list before staging.  Only the source
    # digest excludes that path, so the per-machine rewrite after install cannot
    # drift the program-root identity.  Denying it here would break the build.
    # superseded root file: a licence chooser in the repository root reads like
    # a licence grant; the history now lives under docs/
    "LICENSE_OPTIONS.md",
}

DENY_PREFIXES = {"docs/internal", "docs/archive", "docs/audit"}

# Why each DENY_PATHS entry is excluded.  Every path in DENY_PATHS must have an
# entry here, and guard() refuses to run otherwise, so a release manifest can
# always explain every file it left out instead of just listing a bare set.
DENY_REASONS = {
    "antigravity/tests/TEST_RESULTS.json":
        ("test_runtime", "generated test results contain machine-specific runtime facts"),
    "client_integration/tests/TEST_RESULTS.json":
        ("test_runtime", "generated test results contain machine-specific runtime facts"),
    "adapters/antigravity/tests/TEST_RESULTS.json":
        ("test_runtime", "generated test results contain machine-specific runtime facts"),
    "adapters/client_integration/tests/TEST_RESULTS.json":
        ("test_runtime", "generated test results contain machine-specific runtime facts"),
    ".agent_task_codex.txt":
        ("internal_process", "worktree implementation instructions are not product content"),
    "docs/V05_INTEGRATION_RESULTS.json":
        ("internal_report", "integration evidence index references local external evidence and is not product documentation"),
    "docs/J05_FINAL_ACCEPTANCE_REPORT.md":
        ("internal_report", "J05 acceptance report is development process material, not product docs"),
    "docs/UI_ACCEPTANCE_REPORT.md":
        ("internal_report", "UI acceptance report is development process material, not product docs"),
    "docs/INSTALL_EXPERIENCE_REPORT.md":
        ("internal_report", "install experience study is internal process material"),
    "docs/PORTABILITY_REPORT.md":
        ("internal_report", "portability study is internal process material"),
    "docs/P02_CORRECTIONS.md":
        ("internal_report", "P02 correction log is internal process material"),
    "docs/Q01_DEPLOYMENT.md":
        ("internal_report", "Q01 deployment note is internal process material"),
    "docs/PRODUCTION_HOST_LIFECYCLE_TEST_REPORT.md":
        ("internal_report", "host lifecycle qualification report is internal evidence, not product documentation"),
    "docs/security_qualification/RAW_TEST_LOG.txt":
        ("test_runtime", "raw security qualification log contains machine-specific runtime paths"),
    "docs/security_qualification/RESULT.json":
        ("internal_report", "generated security qualification result is internal evidence"),
    "docs/host_lifecycle_evidence/RESULT.json":
        ("internal_report", "generated host lifecycle delivery report contains local worktree paths"),
    "RESULT.json":
        ("internal_report", "generated host lifecycle delivery report contains local worktree paths"),
    "tools/browser/REPORT_K06.md":
        ("internal_report", "K06 module report is internal process material"),
    "tools/l03/REPORT_L03.md":
        ("internal_report", "L03 module report is internal process material"),
    "tools/local_bridge/K07_REPORT.md":
        ("internal_report", "K07 module report is internal process material"),
    "docs/DEPLOY_GUIDE_v0.3.0.md":
        ("stale_doc", "describes v0.3.0 files that are not in this package"),
    "docs/DEPLOY_CHECKLIST.md":
        ("stale_doc", "v0.3.0 deployment checklist; superseded by docs/INSTALL_AND_USAGE_*.md"),
    "src/personal/controller/cli.py.l04.bak":
        ("dev_residue", "editor backup of a superseded controller CLI"),
    "src/testing_studio/tools/snap1_probe.exe":
        ("dev_residue", "compiled probe binary from the developer machine"),
    "panel/n03_panel_config.json":
        ("runtime_generated", "written by the N03 panel on first run, per machine"),
    "config/panel/n03_panel_config.json":
        ("runtime_generated", "written by the N03 panel on first run, per machine"),
    "config.json":
        ("runtime_generated", "root configuration written by the first-run wizard; keep config.example.json as the template"),
    "config.local.json":
        ("runtime_generated", "local settings for the current installation"),
    "first_run.receipt.json":
        ("runtime_generated", "first-run wizard receipt for the current installation"),
    "config/data_root.json":
        ("runtime_generated", "binds the current installation to its external data directory"),
    "config/panel_port.json":
        ("runtime_generated", "records the port used by the current installation"),
    "tools/browser/node_modules/.package-lock.json":
        ("build_metadata", "npm-generated installation metadata; the pinned package lock is shipped separately"),
    "tools/local_bridge/config/demo.json":
        ("runtime_generated", "generated by `node tools/init-demo.mjs` on first use"),
    "LICENSE_OPTIONS.md":
        ("license", "a licence chooser in the root reads like a licence grant; history lives under docs/"),
}


def _assert_deny_reasons() -> None:
    """每条 DENY_PATHS 都必须有原因，否则发行清单无法解释自己。"""
    missing = sorted(DENY_PATHS - set(DENY_REASONS))
    extra = sorted(set(DENY_REASONS) - DENY_PATHS)
    if missing or extra:
        raise SystemExit("REFUSE: DENY_REASONS 与 DENY_PATHS 不一致 (missing=%s extra=%s)"
                         % (missing, extra))

# Runtime-generated files: correct to ship a template/generator, wrong to ship
# the generated result.
RUNTIME_GENERATED = {
    "config/panel/n03_panel_config.json": "generated by `python -m agenthub_n03 panel` on first run",
    "tools/local_bridge/config/demo.json": "generated by `node tools/init-demo.mjs`",
    "tools/browser/var/": "browser evidence/downloads/uploads/profiles",
    "render/": "client configs rendered by scripts/render_client_configs.py",
}

# Documents must state the package facts the guard verifies.
DOC_RULES = (
    {
        "path": "THIRD_PARTY_NOTICES.md",
        "must_contain": ["cryptography", "cffi", "pycparser", "playwright-core",
                         "1.64.0", "ThirdPartyNotices.txt", "webp_codec.LICENSE",
                         "utilsBundle.js.LICENSE", "serverRegistry.js.LICENSE"],
        "must_not_contain": ["v0.3.0-dev", "The two projects under"],
    },
    {
        "path": "docs/LICENSE_HISTORY.md",
        "must_contain": ["wheels/"],
        "must_not_contain": ["不随源码树分发"],
    },
    {
        "path": "docs/LICENSE_REVIEW.md",
        "must_contain": ["wheels/"],
        "must_not_contain": ["不随包分发"],
    },
    {
        "path": "START_HERE.md",
        "must_not_contain": ["包内保留 5 份内部任务报告"],
    },
    {
        "path": "README.en.md",
        "must_not_contain": ["RESULT.json", "docs/DEPLOY_GUIDE_v0.3.0.md"],
    },
)

CREDENTIAL_NAMES = ("auth.json", "credentials.json", "token.json", ".netrc")
RESIDUE_SUFFIXES = {".bak", ".exe", ".dll", ".pyd", ".orig", ".rej"}
STATE_FILES = ("panel/state/projects.json", "panel/state/session_index.json")

POLICY_SCHEMA = "agenthub.release-policy/1"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def walk_files(root: Path):
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(root).parts:
            yield path


def is_excluded(rel_path: str) -> bool:
    if rel_path in DENY_PATHS:
        return True
    for prefix in DENY_PREFIXES:
        if rel_path == prefix or rel_path.startswith(prefix + "/"):
            return True
    for prefix in EXCLUDE_REL_DIRS:
        if rel_path == prefix or rel_path.startswith(prefix + "/"):
            return True
    parts = rel_path.split("/")
    if any(part in EXCLUDE_DIR_NAMES or part.startswith("_merge_backup") for part in parts):
        return True
    _, _, filename = rel_path.rpartition("/")
    if filename in EXCLUDE_FILE_NAMES:
        return True
    return Path(filename).suffix.lower() in EXCLUDE_SUFFIXES


def policy_snapshot() -> dict:
    """Machine-readable policy: the single source the build and scanner share."""
    return {
        "schema": POLICY_SCHEMA,
        "generated_by": "scripts/release_guard.py",
        "exclude_dir_names": sorted(EXCLUDE_DIR_NAMES),
        "exclude_rel_dirs": sorted(EXCLUDE_REL_DIRS),
        "exclude_file_names": sorted(EXCLUDE_FILE_NAMES),
        "exclude_suffixes": sorted(EXCLUDE_SUFFIXES),
        "deny_paths": sorted(DENY_PATHS),
        "deny_path_reasons": {path: {"category": cat, "reason": why}
                              for path, (cat, why) in sorted(DENY_REASONS.items())},
        "deny_prefixes": sorted(DENY_PREFIXES),
        "runtime_generated": dict(sorted(RUNTIME_GENERATED.items())),
        "allow_vendor": {
            "playwright_core": {
                "path": PLAYWRIGHT_HOME,
                "version": PLAYWRIGHT_VERSION,
                "hash_list": PLAYWRIGHT_HASH_LIST,
                "rule": "version must equal %s and every file must match the recorded hash"
                        % PLAYWRIGHT_VERSION,
            },
            "wheels": {
                "path": "wheels",
                "files": {name: digest for name, digest in sorted(EXPECTED_WHEELS.items())},
                "rule": "exactly these pinned wheels, nothing else",
            },
        },
        "license": {
            "project_license": "MIT",
            "license_file": "LICENSE",
            "rule": "MIT License declared in root LICENSE file",
            "official_build_gate": "LICENSE required; Apache-2.0 additionally requires NOTICE",
        },
        "doc_rules": [dict(rule) for rule in DOC_RULES],
    }


# --------------------------------------------------------------------- checks
def check_residue(root: Path, findings: list, mode: str) -> None:
    for path in walk_files(root):
        rel_path = rel(root, path)
        if path.suffix.lower() in RESIDUE_SUFFIXES:
            findings.append({
                "code": "DEV_RESIDUE", "path": rel_path, "severity": "BLOCKER",
                "blocking": mode == "package" or not is_excluded(rel_path),
                "detail": "suffix %s must never ship (editor backup or compiled binary)"
                          % path.suffix.lower(),
            })
        if rel_path in DENY_PATHS:
            findings.append({
                "code": "DENIED_PATH", "path": rel_path, "severity": "BLOCKER",
                "blocking": mode == "package",
                "detail": "policy excludes this file from the release package",
            })
    for prefix in sorted(DENY_PREFIXES):
        if (root / prefix).exists():
            findings.append({
                "code": "DENIED_PREFIX", "path": prefix, "severity": "BLOCKER",
                "blocking": mode == "package",
                "detail": "policy excludes this directory from the release package",
            })
    for name in ("panel/state", "scripts/state"):
        if (root / name).exists():
            findings.append({"code": "SHIPPED_STATE_DIR", "path": name,
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "runtime state must not be published"})
    for name in (".venv", "venv", ".deps", "client_integration/.deps"):
        if (root / name).exists():
            findings.append({"code": "SHIPPED_VENV", "path": name, "severity": "BLOCKER",
                             "blocking": True,
                             "detail": "shipped venv/vendored deps make a first run "
                                       "look like the developer's machine"})
    for rel_path in STATE_FILES:
        if (root / rel_path).is_file():
            findings.append({"code": "SHIPPED_PERSONAL_STATE", "path": rel_path,
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "private project registry is developer state"})
    for name in CREDENTIAL_NAMES:
        for path in root.rglob(name):
            if ".git" in path.relative_to(root).parts:
                continue
            findings.append({"code": "CREDENTIAL_FILE", "path": rel(root, path),
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "credential file must never ship"})


def read_hash_list(path: Path, prefix: str) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, target = line.partition("  ")
        target = target.strip().replace("\\", "/")
        rows[prefix + target] = digest.strip().lower()
    return rows


def check_vendor(root: Path, findings: list, *, mode: str) -> None:
    """Vendored dependencies must be complete and match their recorded hashes."""
    vendor = root / PLAYWRIGHT_HOME
    if not vendor.is_dir():
        findings.append({"code": "VENDOR_MISSING", "path": PLAYWRIGHT_HOME,
                         "severity": "BLOCKER", "blocking": True,
                         "detail": "bundled playwright-core is required for Browser MCP"})
    else:
        package_json = vendor / "playwright-core" / "package.json"
        try:
            version = json.loads(package_json.read_text(encoding="utf-8-sig")).get("version")
        except (OSError, ValueError) as exc:
            version = None
            findings.append({"code": "VENDOR_VERSION", "path": rel(root, package_json),
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "cannot read package.json: %s" % exc})
        if version and version != PLAYWRIGHT_VERSION:
            findings.append({"code": "VENDOR_VERSION", "path": rel(root, package_json),
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "vendored version %s is not the pinned %s"
                                       % (version, PLAYWRIGHT_VERSION)})
        hash_list = root / PLAYWRIGHT_HASH_LIST
        if not hash_list.is_file():
            findings.append({"code": "VENDOR_HASH_LIST_MISSING", "path": PLAYWRIGHT_HASH_LIST,
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "no recorded hash list for the vendored tree"})
        else:
            expected = read_hash_list(hash_list, "tools/browser/")
            actual = {rel(root, path): sha256(path) for path in vendor.rglob("*")
                      if path.is_file() and (mode == "package" or not is_excluded(rel(root, path)))}
            missing = sorted(set(expected) - set(actual))
            unlisted = sorted(set(actual) - set(expected))
            mismatched = sorted(path for path in set(expected) & set(actual)
                                if expected[path] != actual[path])
            if missing:
                findings.append({"code": "VENDOR_INCOMPLETE", "path": PLAYWRIGHT_HOME,
                                 "severity": "BLOCKER", "blocking": True,
                                 "detail": "%d recorded files are missing" % len(missing),
                                 "files": missing[:20]})
            if unlisted:
                findings.append({"code": "VENDOR_UNLISTED", "path": PLAYWRIGHT_HOME,
                                 "severity": "BLOCKER", "blocking": True,
                                 "detail": "%d files are not in the recorded hash list" % len(unlisted),
                                 "files": unlisted[:20]})
            if mismatched:
                findings.append({"code": "VENDOR_MISMATCH", "path": PLAYWRIGHT_HOME,
                                 "severity": "BLOCKER", "blocking": True,
                                 "detail": "%d files differ from the recorded hash" % len(mismatched),
                                 "files": mismatched[:20]})
            if actual and expected and version == PLAYWRIGHT_VERSION and not (
                    missing or unlisted or mismatched):
                findings.append({"code": "VENDOR_OK", "path": PLAYWRIGHT_HOME,
                                 "severity": "INFO", "blocking": False,
                                 "detail": "%d files match %s" % (len(actual), PLAYWRIGHT_VERSION)})

    wheels = root / "wheels"
    actual_wheels = {}
    if wheels.is_dir():
        for path in wheels.rglob("*.whl"):
            actual_wheels[path.name] = sha256(path)
    if not actual_wheels:
        findings.append({"code": "WHEELS_MISSING", "path": "wheels/", "severity": "BLOCKER",
                         "blocking": True,
                         "detail": "the three pinned wheels are required for offline install"})
    else:
        unexpected = sorted(set(actual_wheels) - set(EXPECTED_WHEELS))
        absent = sorted(set(EXPECTED_WHEELS) - set(actual_wheels))
        bad = sorted(name for name in set(EXPECTED_WHEELS) & set(actual_wheels)
                     if EXPECTED_WHEELS[name] != actual_wheels[name])
        if unexpected or absent or bad:
            findings.append({"code": "WHEEL_SET", "path": "wheels/", "severity": "BLOCKER",
                             "blocking": True,
                             "detail": "wheel set must be exactly the three pinned files",
                             "unexpected": unexpected, "missing": absent, "hash_mismatch": bad})
        else:
            findings.append({"code": "WHEELS_OK", "path": "wheels/", "severity": "INFO",
                             "blocking": False,
                             "detail": "%d pinned wheels match their recorded hashes"
                                        % len(actual_wheels)})


def license_state(root: Path) -> dict:
    """Report the licence facts; this module never chooses a licence."""
    licence = root / "LICENSE"
    notice = root / "NOTICE"
    doc: dict = {"path": "LICENSE", "present": licence.is_file(),
                 "notice_present": notice.is_file(), "spdx": None,
                 "status": "UNRESOLVED"}
    if not licence.is_file():
        doc["rule"] = "no LICENSE in this tree: redistribution is not authorised yet"
        return doc
    head = licence.read_text(encoding="utf-8", errors="replace")[:400]
    if "Apache License" in head and "Version 2.0" in head:
        doc.update({"spdx": "Apache-2.0", "status": "DECLARED"})
    elif "MIT License" in head:
        doc.update({"spdx": "MIT", "status": "DECLARED"})
    else:
        doc.update({"status": "UNRECOGNISED"})
    if doc["spdx"] == "Apache-2.0" and not doc["notice_present"]:
        doc["status"] = "DECLARED_WITHOUT_NOTICE"
    return doc


def check_license(root: Path, findings: list, require_license: bool) -> dict:
    state = license_state(root)
    doc: dict = {"code": "LICENSE_UNRESOLVED", "path": "LICENSE", "severity": "BLOCKER",
                 "blocking": bool(require_license), "detail": state.get("rule", "")}
    if state["status"] == "DECLARED":
        doc = {"code": "LICENSE_OK", "path": "LICENSE", "severity": "INFO",
               "blocking": False, "detail": "%s declared" % state["spdx"]}
    elif state["status"] == "DECLARED_WITHOUT_NOTICE":
        doc = {"code": "LICENSE_NOTICE_MISSING", "path": "NOTICE", "severity": "BLOCKER",
               "blocking": True, "detail": "Apache-2.0 requires a NOTICE file"}
    findings.append(doc)
    return state


def check_docs(root: Path, findings: list, *, mode: str = "package") -> None:
    """Package facts must not contradict each other in shipped documentation."""
    for rule in DOC_RULES:
        location = rule["path"]
        if mode == "tree" and location in {"THIRD_PARTY_NOTICES.md", "START_HERE.md", "README.en.md"}:
            location = "docs/" + location
        path = root / location
        if not path.is_file():
            findings.append({"code": "DOC_FACT_MISSING", "path": location,
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "document required by the release policy is absent"})
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        absent = [token for token in rule.get("must_contain", ()) if token not in text]
        if absent:
            findings.append({"code": "DOC_FACT_MISSING", "path": location,
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "missing required statement(s): %s" % ", ".join(absent)})
        contradicted = [token for token in rule.get("must_not_contain", ()) if token in text]
        if contradicted:
            findings.append({"code": "DOC_FACT_CONTRADICTION", "path": location,
                             "severity": "BLOCKER", "blocking": True,
                             "detail": "document contradicts package facts: %s"
                                       % ", ".join(contradicted)})


def guard(root: Path, *, mode: str = "package", require_license: bool = False) -> dict:
    _assert_deny_reasons()
    root = Path(root).resolve()
    findings: list[dict] = []
    check_residue(root, findings, mode)
    check_vendor(root, findings, mode=mode)
    state = check_license(root, findings, require_license)
    check_docs(root, findings, mode=mode)

    scan = portability_scan.scan_tree(
        root, mode=mode, deny_paths=DENY_PATHS, deny_prefixes=DENY_PREFIXES,
        exclude_fn=is_excluded)
    for item in scan["findings"]:
        if not item.get("blocking"):
            continue
        findings.append({
            "code": item["kind"] if item["kind"] != "MACHINE_PATH" else "MACHINE_PATH",
            "path": item.get("file", ""),
            "line": item.get("line", 0),
            "severity": "BLOCKER",
            "blocking": True,
            "detail": "%s %s" % (item.get("class", ""), item.get("token") or item.get("detail", "")),
        })

    blocking = [f for f in findings if f.get("blocking")]
    info = [f for f in findings if not f.get("blocking")]
    return {
        "schema": "agenthub.release-guard/2",
        "source": str(root),
        "mode": mode,
        "ok": not blocking,
        "blocking_total": len(blocking),
        "info_total": len(info),
        "license": state,
        "policy": policy_snapshot(),
        "findings": findings,
        "portability": {key: scan[key] for key in
                        ("files_scanned", "findings_total", "blocking_total",
                         "acknowledged_total", "excluded_total", "by_class")},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub release hygiene guard")
    parser.add_argument("--source", default=str(ROOT))
    parser.add_argument("--out", default="")
    parser.add_argument("--mode", default="package", choices=["tree", "package"])
    parser.add_argument("--require-license", action="store_true",
                        help="official build: refuse when the project licence is undecided")
    parser.add_argument("--emit-policy", default="",
                        help="write the policy snapshot to this path and exit")
    args = parser.parse_args(argv)

    if args.emit_policy:
        Path(args.emit_policy).write_text(
            json.dumps(policy_snapshot(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8")
        print("policy: %s" % args.emit_policy)
        return 0

    doc = guard(Path(args.source), mode=args.mode, require_license=args.require_license)
    text = json.dumps(doc, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    return 0 if doc["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

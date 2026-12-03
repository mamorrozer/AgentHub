#!/usr/bin/env python3
"""Generate a GitHub release DRAFT.  Nothing is pushed, no network is used."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

ROOT = Path.cwd()
RELEASE = ROOT / "release"
RESULTS = ROOT / "results"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    manifest = json.loads((RELEASE / "package_manifest.json").read_text(
        encoding="utf-8-sig"))
    outcome = json.loads((RESULTS / "test_outcome.json").read_text(
        encoding="utf-8-sig"))
    privacy = json.loads((RESULTS / "privacy_report.json").read_text(
        encoding="utf-8-sig"))
    version = manifest.get("version") or "0.0.0"
    tag = "v%s-n04-demo" % version
    zip_info = manifest["package"]
    assets = [
        {"name": Path(zip_info["path"]).name, "path": zip_info["path"],
         "sha256": zip_info["sha256"], "bytes": zip_info["bytes"]},
        {"name": "package_manifest.json",
         "path": "release/package_manifest.json",
         "sha256": sha256_file(RELEASE / "package_manifest.json")},
        {"name": "RESULT.json", "path": "RESULT.json",
         "sha256": sha256_file(ROOT / "RESULT.json")
         if (ROOT / "RESULT.json").is_file() else ""},
    ]
    body = [
        "# AgentHub N04 demo %s" % version,
        "",
        "Generator: AgentHub N04 workflow layer (lab / virtual workers only).",
        "",
        "## Evidence",
        "",
        "- Source freeze: `%s` (%d files)" % (
            manifest["gates"]["freeze"]["digest"],
            manifest["gates"]["freeze"]["file_count"]),
        "- Targeted tests: %d ran / %d passed / %d failed (exit %s)" % (
            outcome.get("ran", 0), outcome.get("passed", 0),
            outcome.get("failed", 0), outcome.get("exit_code")),
        "- Privacy scan: %s (%s findings)" % (
            "PASS" if privacy.get("passed") else "FAIL",
            privacy.get("finding_count")),
        "- Package sha256: `%s`" % zip_info["sha256"],
        "",
        "## Assets",
        "",
    ]
    body += ["- %s (sha256 %s)" % (asset["name"], asset["sha256"][:16] + "...")
             for asset in assets]
    body += [
        "",
        "## Limits",
        "",
        "- This draft was produced offline; no GitHub push was performed.",
        "- Fake workers simulate model output; the Local steps are real.",
        "",
    ]
    draft = {
        "schema": "n04.github-release-draft/1",
        "repository": "TBD-LAB",
        "tag": tag,
        "name": "AgentHub N04 demo %s" % version,
        "draft": True,
        "prerelease": True,
        "push": False,
        "network": False,
        "assets": assets,
        "body_markdown": "release/GITHUB_RELEASE_DRAFT.md",
        "gh_command_preview": (
            "gh release create %s --draft --prerelease --title \"AgentHub N04 demo %s\" "
            "--notes-file release/GITHUB_RELEASE_DRAFT.md" % (tag, version)),
        "command_executed": False,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (RELEASE / "GITHUB_RELEASE_DRAFT.md").write_text(
        "\n".join(body), encoding="utf-8", newline="\n")
    (RELEASE / "release_draft.json").write_text(
        json.dumps(draft, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8", newline="\n")
    print(json.dumps({"tag": tag, "push": False, "draft": True},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

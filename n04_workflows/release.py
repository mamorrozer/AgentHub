# -*- coding: utf-8 -*-
"""N04-level release draft: assemble the release task evidence, never push.

The release task already writes its own draft inside its workspace.  This module
adds the project-level index (task ids, digests, artifact hashes) and emits the
final draft under ``<N04>/release/``.  ``push`` is hard-coded to false and no
network command is executed.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from n04_workflows import hashing


class ReleaseError(RuntimeError):
    pass


def generate(root, task_id: str) -> dict:
    root = Path(root).resolve()
    ws = root / "tasks" / task_id
    draft = hashing.read_json(ws / "release" / "release_draft.json", {})
    manifest = hashing.read_json(ws / "release" / "package_manifest.json", {})
    result = hashing.read_json(ws / "RESULT.json", {})
    if not draft or not manifest:
        raise ReleaseError("release task %s has no draft/manifest" % task_id)
    if result.get("status") != "COMPLETED":
        raise ReleaseError("release task is not COMPLETED: %s" % result.get("status"))
    if draft.get("push") is not False or draft.get("draft") is not True:
        raise ReleaseError("release draft must be draft-only with push=false")

    out = root / "release"
    out.mkdir(parents=True, exist_ok=True)
    body = (ws / "release" / "GITHUB_RELEASE_DRAFT.md").read_text(
        encoding="utf-8")
    body += (
        "\n## Project evidence\n\n"
        "- Task: `%s` (status `%s`)\n"
        "- Run ID: `%s`\n"
        "- Source digest: `%s`\n"
        "- Delivery digest: `%s`\n"
        "- Package sha256: `%s`\n"
        "- Result: `%s`\n"
        % (task_id, result.get("status"), result.get("run_id"),
           (result.get("baseline") or {}).get("source_digest"),
           (result.get("delivery") or {}).get("digest"),
           (manifest.get("package") or {}).get("sha256"),
           result.get("delivery_paths", {}).get("result"))
    )
    (out / "GITHUB_RELEASE_DRAFT.md").write_text(body, encoding="utf-8",
                                                newline="\n")
    assets = []
    for asset in draft.get("assets") or []:
        name = asset.get("name")
        rel = asset.get("path")
        source = ws / rel if rel else None
        target = None
        if source and source.is_file():
            target = out / "assets" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        digest = asset.get("sha256") or ""
        size = asset.get("bytes")
        if source and source.is_file():
            digest = digest or hashing.sha256_file(source)
            size = source.stat().st_size
        assets.append({"name": name,
                       "source": str(source) if source else "",
                       "copy": str(target) if target else "",
                       "sha256": digest,
                       "bytes": size,
                       "exists": bool(source and source.is_file())})
    final = dict(draft)
    final.update({
        "task_id": task_id,
        "source": str(ws),
        "result_path": str(ws / "RESULT.json"),
        "assets": assets,
        "body_markdown": str(out / "GITHUB_RELEASE_DRAFT.md"),
        "push": False,
        "draft": True,
        "prerelease": True,
        "network": False,
        "command_executed": False,
        "generated_at": hashing.now(),
    })
    hashing.write_json(out / "release_draft.json", final)
    return {"draft": str(out / "GITHUB_RELEASE_DRAFT.md"),
            "descriptor": str(out / "release_draft.json"),
            "tag": final.get("tag"), "assets": len(assets),
            "push": False}

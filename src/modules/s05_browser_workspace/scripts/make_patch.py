"""Build the incremental patch (all files are new) and a SHA256 manifest.

The S05 workspace is a standalone module: relative to the reference baseline it
only adds files, so the patch is the union of "new file" unified diffs. Binary
evidence images are not embedded in the diff; they are listed with their hashes
in patch/MANIFEST.json.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATCH_DIR = os.path.join(ROOT, "patch")
SKIP_DIRS = {".git", "var", "evidence", "patch", "__pycache__"}
SKIP_EXT = {".pyc", ".log", ".png", ".jpg", ".jpeg", ".gif"}
TEXT_EXT = {".py", ".mjs", ".js", ".html", ".css", ".json", ".md", ".cmd", ".css", ".txt"}


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    os.makedirs(PATCH_DIR, exist_ok=True)
    files, binaries = [], []
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            path = os.path.join(base, name)
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
            if os.path.splitext(name)[1].lower() in SKIP_EXT:
                binaries.append({"path": rel, "sha256": sha256(path), "bytes": os.path.getsize(path)})
            elif name in ("SHA256SUMS",):
                continue
            else:
                files.append((rel, path))

    chunks = []
    for rel, path in files:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
        diff = list(difflib.unified_diff([], lines, fromfile="/dev/null", tofile="b/" + rel, lineterm=""))
        chunks.append("diff --git a/%s b/%s\nnew file mode 100644\n%s\n" % (rel, rel, "\n".join(diff)))
    patch_path = os.path.join(PATCH_DIR, "S05_browser_workspace.patch")
    with open(patch_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(chunks))

    manifest = {"module": "agenthub_browser_workspace", "version": "0.1.0",
                "patch": os.path.relpath(patch_path, ROOT).replace("\\", "/"),
                "files": [{"path": rel, "sha256": sha256(path), "bytes": os.path.getsize(path)}
                          for rel, path in files],
                "binaryAssets": binaries}
    with open(os.path.join(PATCH_DIR, "MANIFEST.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")

    lines = []
    for entry in manifest["files"] + binaries:
        lines.append("%s  %s" % (entry["sha256"], entry["path"]))
    with open(os.path.join(ROOT, "SHA256SUMS"), "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")

    print(json.dumps({"ok": True, "textFiles": len(files), "binaries": len(binaries),
                      "patch": patch_path}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

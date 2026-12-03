# -*- coding: utf-8 -*-
"""把 N01 补丁安全应用到主线源码树。

默认 dry-run；``--apply`` 才写文件，并且：
  1. 先按 manifest 校验主线文件哈希（避免在已漂移的主线上盲打补丁）；
  2. 只新增 N01 文件、只替换 4 个集成点，不删除任何文件；
  3. 修改前把原文件备份到 ``.n01_backup/``；
  4. 应用后校验目标文件哈希等于候选版本哈希。
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_patch(text: str) -> dict[str, list[dict]]:
    """返回 {relpath: [hunk, ...]}；hunk 保留原始行（含前缀）。"""
    files: dict[str, list[dict]] = {}
    current = None
    hunk = None
    for raw in text.splitlines(keepends=True):
        if raw.startswith("diff --git "):
            current = raw.split(" b/")[-1].strip()
            files.setdefault(current, [])
            hunk = None
            continue
        match = HUNK_RE.match(raw.rstrip("\n"))
        if match and current:
            hunk = {"old_start": int(match.group(1)),
                    "old_count": int(match.group(2) or 1),
                    "new_start": int(match.group(3)),
                    "new_count": int(match.group(4) or 1),
                    "lines": []}
            files[current].append(hunk)
            continue
        if hunk is not None and raw[:1] in {" ", "+", "-", "\\"}:
            hunk["lines"].append(raw)
    for path, hunks in files.items():
        for item in hunks:
            item["old"] = [line[1:] for line in item["lines"] if line[:1] in {" ", "-"}]
            item["new"] = [line[1:] for line in item["lines"] if line[:1] in {" ", "+"}]
    return files


def apply_hunks(text: str, hunks: list[dict], rel: str) -> str:
    lines = text.splitlines(keepends=True)
    offset = 0
    for hunk in hunks:
        old = hunk["old"]
        new = hunk["new"]
        target = hunk["old_start"] - 1 + offset
        window = range(max(0, target - 80), min(len(lines), target + 80) + 1)
        start = None
        for candidate in window:
            if lines[candidate:candidate + len(old)] == old:
                start = candidate
                break
        if start is None:
            raise SystemExit("补丁上下文不匹配：%s hunk@%d" % (rel, hunk["old_start"]))
        lines[start:start + len(old)] = new
        offset += len(new) - len(old)
    return "".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mainline", required=True)
    parser.add_argument("--patch", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--candidate", default=None,
                        help="候选源码树（新增文件来源）；默认取补丁同级的 ../tree")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--no-manifest-build", action="store_true")
    parser.add_argument("--build-id", default=None)
    args = parser.parse_args(argv)
    mainline = Path(args.mainline).resolve()
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    patch_text = Path(args.patch).read_text(encoding="utf-8")
    candidate = (Path(args.candidate).resolve() if args.candidate
                 else Path(args.patch).resolve().parent.parent / "tree")
    hunks_by_file = parse_patch(patch_text)
    plan = {"mainline": str(mainline), "apply": bool(args.apply), "add": [], "update": [],
            "modify": [], "conflicts": [], "already_applied": []}

    for item in manifest["added"]:
        target = mainline / item["path"]
        if target.exists():
            if target.is_file() and _sha(target) == item["sha256"]:
                plan["already_applied"].append(item["path"])
            elif item["path"] == "VERSION.json":
                # 版本清单是构建产物，内容随构建时间变化；存在即视为已接入。
                plan["already_applied"].append(item["path"])
            else:
                # N01 自有文件（路径唯一）：允许用新版本覆盖旧版本。
                plan["update"].append(item["path"])
        else:
            plan["add"].append(item["path"])

    for item in manifest["modified"]:
        target = mainline / item["path"]
        if not target.is_file():
            plan["conflicts"].append({"path": item["path"], "reason": "主线缺少该文件"})
            continue
        current = _sha(target)
        if current == item["candidate_sha256"]:
            plan["already_applied"].append(item["path"])
        elif current == item["baseline_sha256"]:
            plan["modify"].append(item["path"])
        else:
            plan["conflicts"].append({"path": item["path"],
                                      "reason": "主线文件已漂移（既非基线也非候选）"})

    if plan["conflicts"]:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 2
    if not args.apply:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        print("dry-run：未写入任何文件；加 --apply 才执行。")
        return 0

    backup = mainline / ".n01_backup" / datetime.now().strftime("%Y%m%d-%H%M%S")
    backup.mkdir(parents=True, exist_ok=True)
    written = []
    for rel in plan["add"]:
        target = mainline / rel
        source = candidate / rel
        if not source.is_file():
            raise SystemExit("候选源文件缺失：%s" % source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        written.append(rel)
    for rel in plan["update"]:
        target = mainline / rel
        source = candidate / rel
        shutil.copy2(target, backup / rel.replace("/", "__"))
        shutil.copy2(source, target)
        written.append(rel)
    for rel in plan["modify"]:
        target = mainline / rel
        shutil.copy2(target, backup / rel.replace("/", "__"))
        with target.open("r", encoding="utf-8", newline="") as fh:
            original = fh.read()
        patched = apply_hunks(original, hunks_by_file[rel], rel)
        with target.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(patched)
        written.append(rel)
        expected = next(i["candidate_sha256"] for i in manifest["modified"] if i["path"] == rel)
        if _sha(target) != expected:
            raise SystemExit("应用后哈希不符：%s（已备份到 %s）" % (rel, backup))

    if not args.no_manifest_build:
        build_id = args.build_id or (datetime.now().strftime("%Y%m%d-%H%M") + "-N01-apply")
        builder = mainline / "scripts" / "build_version_manifest.py"
        if builder.is_file():
            subprocess.run([sys.executable, "-B", "-X", "utf8", str(builder),
                            "--channel", "dev", "--build-id", build_id],
                           cwd=str(mainline), check=False)
    print(json.dumps({"ok": True, "written": written, "backup": str(backup)},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

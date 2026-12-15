#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把仓库根的 `website/` 迁到 `docs/website/`（R17-D06 可复用迁移步骤）。

A09-R2 把展示站放在仓库根的 `website/`。D06 把它整体移进 `docs/website/`，
使根目录不再为站点付出一个顶级条目，并让它和 `docs/assets/` 的架构图相邻。
本脚本把这次迁移做成可重放的步骤：如果目标分支（例如总控 D01 的核心集成分支）
仍然是旧布局，直接跑一遍即可，不需要手工改路径。

做的事：

1. `git mv website docs/website`（不是 git 仓库时退化为 `shutil.move`）；
2. 把站点内部与 workflow 里以 `website/` 开头的路径改写成 `docs/website/`；
3. `index.html` 的图片兜底路径 `../docs/assets/` 改成 `../assets/`（站点深了一层）；
4. `showcase_sync.py` / `preview.ps1` 改成用 `VERSION.json` 向上定位仓库根，
   不再假设站点固定在根目录下；
5. 重算 `VERSION.json` 的 `source_digest`（`scripts/refresh_identity.py --write`）；
6. 跑一次 `showcase_sync.py`，把 `status.js`、`index.html` 回退文本、README 状态块重写成一致。

用法::

    python scripts/migrate_showcase_layout.py --dry-run   # 只报告将要做什么
    python scripts/migrate_showcase_layout.py --apply     # 真执行

幂等：已经迁过的树会报告 `ALREADY_MIGRATED` 并直接返回 0。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

TEXT_SUFFIXES = {".html", ".css", ".js", ".json", ".md", ".ps1", ".py", ".yml", ".yaml", ".cmd"}

# 站点内部以 website/ 开头的引用：只改写前面不是 docs/ 的那些。
SITE_PATH_RE = re.compile(r"(?<!docs/)website/")

SYNC_OLD_ROOT = "REPO_ROOT = WEB_ROOT.parent"
SYNC_NEW_ROOT = '''def find_repo_root(start: Path) -> Path:
    """向上找到含 VERSION.json 的目录。

    站点原在仓库根的 website/，D06 迁到 docs/website/；用 VERSION.json 定位
    仓库根，层级再变也不会悄悄读写错文件。
    """
    for candidate in (start, *start.parents):
        if (candidate / "VERSION.json").is_file():
            return candidate
    raise SystemExit(f"[REPO_ROOT_NOT_FOUND] 未找到 VERSION.json：{start}")


REPO_ROOT = find_repo_root(WEB_ROOT)'''

PREVIEW_OLD = """$repoRoot = Split-Path -Parent $PSScriptRoot
$assetsSrc = Join-Path $repoRoot 'docs/assets'"""
PREVIEW_NEW = """# 站点位于 docs/website/：docs 目录是它的父目录，仓库根再往上一层。
# 用 VERSION.json 定位仓库根，站点层级再变也不会读错 docs/assets。
$docsRoot = Split-Path -Parent $PSScriptRoot
$repoRoot = $docsRoot
while ($repoRoot -and -not (Test-Path -LiteralPath (Join-Path $repoRoot 'VERSION.json'))) {
    $repoRoot = Split-Path -Parent $repoRoot
}
if (-not $repoRoot) { throw "未能从 $PSScriptRoot 向上找到 VERSION.json" }
$assetsSrc = Join-Path $repoRoot 'docs/assets'"""


def log(msg: str) -> None:
    print(msg, flush=True)


def run(cmd: list[str], root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def rewrite_text_files(root: Path, apply: bool) -> list[tuple[str, int]]:
    """把站点目录与 .github/workflows 里的旧路径改写成新路径。"""
    changed: list[tuple[str, int]] = []
    targets = [root / ".github" / "workflows" / "pages.yml"]
    site = root / "docs" / "website"
    if site.is_dir():
        targets += [p for p in site.rglob("*") if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES]

    for path in targets:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        new = SITE_PATH_RE.sub("docs/website/", text)
        if path.name == "index.html":
            new = new.replace('data-fallback="../docs/assets/', 'data-fallback="../assets/')
        if new == text:
            continue
        hits = len(SITE_PATH_RE.findall(text))
        changed.append((str(path.relative_to(root)).replace("\\", "/"), hits))
        if apply:
            path.write_text(new, encoding="utf-8")
    return changed


def patch_repo_root_discovery(root: Path, apply: bool) -> list[str]:
    """让 showcase_sync.py / preview.ps1 用 VERSION.json 定位仓库根。"""
    done: list[str] = []
    sync = root / "docs" / "website" / "scripts" / "showcase_sync.py"
    if sync.is_file():
        text = sync.read_text(encoding="utf-8")
        if SYNC_OLD_ROOT in text:
            text = text.replace(SYNC_OLD_ROOT, SYNC_NEW_ROOT)
            done.append("docs/website/scripts/showcase_sync.py")
            if apply:
                sync.write_text(text, encoding="utf-8")
        else:
            log("[SKIP] showcase_sync.py 已按 VERSION.json 定位仓库根")

    preview = root / "docs" / "website" / "preview.ps1"
    if preview.is_file():
        text = preview.read_text(encoding="utf-8")
        if PREVIEW_OLD in text:
            text = text.replace(PREVIEW_OLD, PREVIEW_NEW)
            done.append("docs/website/preview.ps1")
            if apply:
                preview.write_text(text, encoding="utf-8")
        else:
            log("[SKIP] preview.ps1 已按 VERSION.json 定位仓库根")
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 website/ 迁到 docs/website/")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--apply", action="store_true", help="真正写入")
    parser.add_argument("--dry-run", action="store_true", help="只报告（默认行为）")
    args = parser.parse_args(argv)
    apply = args.apply and not args.dry_run

    root = args.root.resolve()
    old = root / "website"
    new = root / "docs" / "website"

    if not old.is_dir() and new.is_dir():
        log("[ALREADY_MIGRATED] %s 已存在，根目录没有 website/" % new)
        return 0
    if not old.is_dir():
        log("[NOTHING_TO_DO] 既没有 website/ 也没有 docs/website/")
        return 2
    if new.exists():
        log("[REFUSE] 目标已存在：%s；请先人工确认是否半途迁移过" % new)
        return 2

    mode = "APPLY" if apply else "DRY-RUN"
    log("[%s] %s -> %s" % (mode, old, new))
    if apply:
        moved = run(["git", "mv", "website", "docs/website"], root)
        if moved.returncode != 0:
            log("[WARN] git mv 失败（可能不是 git 仓库），改用 shutil.move：%s"
                % (moved.stderr or "").strip()[:200])
            shutil.move(str(old), str(new))

    for rel, hits in rewrite_text_files(root, apply):
        log("[REWRITE] %s（%d 处 website/ 前缀）" % (rel, hits))
    for rel in patch_repo_root_discovery(root, apply):
        log("[PATCH] %s 改为 VERSION.json 定位仓库根" % rel)

    if not apply:
        log("[%s] 未写入任何文件；确认后加 --apply" % mode)
        return 0

    refresh = root / "scripts" / "refresh_identity.py"
    if refresh.is_file():
        result = run([sys.executable, str(refresh), "--write"], root)
        digest = "?"
        try:
            digest = json.loads(result.stdout)["source_digest"]
        except Exception:  # noqa: BLE001 - 失败也要把输出留给人工
            log(result.stdout + result.stderr)
        log("[DIGEST] VERSION.json source_digest=%s" % digest)

    sync = new / "scripts" / "showcase_sync.py"
    if sync.is_file():
        result = run([sys.executable, str(sync)], root)
        log((result.stdout or result.stderr).strip())

    log("[DONE] 接下来人工确认：docs/MODULE_MAP.md 的根目录条目数、"
        "docs/website/README.md 的路径说明、以及 .github/workflows/pages.yml 的组装步骤。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
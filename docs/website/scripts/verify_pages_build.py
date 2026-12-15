#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本地复刻 `.github/workflows/pages.yml` 的 build 步骤（不部署、不联网）。

目的：证明站点迁到 `docs/website/` 之后，workflow 的组装规则、子路径引用和两道
卡口仍然成立。用 Python 而不是 bash 写，是因为 Windows 的 `core.autocrlf` 会把
`.sh` 转成 CRLF，而仓库不想为了一个本地校验脚本再加一条根目录条目。

用法::

    python docs/website/scripts/verify_pages_build.py

成功时打印 `PAGES_BUILD_OK`，退出码 0；任何一项不符就以非 0 退出。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]          # docs/website
ROOT = WEB.parents[1]                              # 仓库根
SITE = ROOT / "_site"
ASSETS = ROOT / "docs" / "assets"

IMAGES = ("agenthub-architecture.png", "agenthub-workbench.jpg", "agenthub-testing.jpg")
TOOLING = ("scripts", "preview.ps1", "README.md", ".gitignore", ".preview", ".shots")


def fail(message: str) -> None:
    print("[FAIL] %s" % message)
    sys.exit(1)


def main() -> int:
    if not (WEB / "index.html").is_file():
        fail("docs/website/index.html 不存在，站点没有迁到位")

    print("[1/4] 状态单一来源校验")
    sync = WEB / "scripts" / "showcase_sync.py"
    result = subprocess.run([sys.executable, str(sync), "--check"], cwd=str(ROOT),
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    print("      " + (result.stdout or result.stderr).strip().replace("\n", "\n      "))
    if result.returncode != 0:
        fail("showcase_sync --check 有漂移")

    print("[2/4] 组装 _site")
    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir()
    for item in WEB.iterdir():
        if item.name in TOOLING:
            continue
        target = SITE / item.name
        if item.is_dir():
            shutil.copytree(item, target, ignore=shutil.ignore_patterns(".gitignore", ".preview", ".shots"))
        else:
            shutil.copy2(item, target)
    for name in (".gitignore", "assets/img/.gitignore"):
        (SITE / name).unlink(missing_ok=True)

    img = SITE / "assets" / "img"
    img.mkdir(parents=True, exist_ok=True)
    for name in IMAGES:
        source = ASSETS / name
        if not source.is_file():
            fail("缺少 docs/assets/%s，页面会出现破图" % name)
        shutil.copy2(source, img / name)
    demo = ASSETS / "agenthub-demo.mp4"
    if demo.is_file():
        media = SITE / "assets" / "media"
        media.mkdir(parents=True, exist_ok=True)
        shutil.copy2(demo, media / "agenthub-demo.mp4")
        print("      演示录像已包含")
    else:
        print("      仓库内没有 agenthub-demo.mp4，演示区块会自动隐藏")
    (SITE / ".nojekyll").write_text("", encoding="utf-8")

    staged = sorted(p for p in SITE.rglob("*") if p.is_file())
    print("      产物 %d 个文件 / %.1f MB" % (len(staged), sum(p.stat().st_size for p in staged) / 2**20))

    print("[3/4] 校验子路径引用")
    for rel in ("index.html", "assets/css/site.css", "assets/js/site.js", "assets/js/i18n.js",
                "assets/data/status.js", "assets/img/agenthub-architecture.png"):
        if not (SITE / rel).is_file():
            fail("产物缺少 %s" % rel)
    html = (SITE / "index.html").read_text(encoding="utf-8")
    if re.search(r'(?:src|href)="/[^/]', html):
        fail("发现站点根绝对路径，/AgentHub/ 子路径会 404")
    if "https://mamorrozer.github.io/AgentHub/" not in html:
        fail("canonical 没有指向项目子路径")
    print("      子路径引用与 canonical 正确")

    print("[4/4] 边界检查")
    for name in ("scripts", "preview.ps1", "README.md", "docs", ".gitignore"):
        if (SITE / name).exists():
            fail("工具或仓库文档泄漏进发布产物：%s" % name)
    leaked = [p.name for p in SITE.rglob("*") if p.name in (".gitignore", "preview.ps1")]
    if leaked:
        fail("产物里仍有非站点文件：%s" % ", ".join(sorted(set(leaked))))

    print("PAGES_BUILD_OK  %s" % SITE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
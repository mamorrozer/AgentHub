#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""展示状态单一来源同步器（R17-D06：站点位于 docs/website/）。

状态只写在 `docs/website/status.json` 一处，本脚本把它下发到：

1. `docs/website/assets/data/status.js`——站点运行时读取的 `window.AGENTHUB_STATUS`；
2. `docs/website/index.html` 里 `<span data-status="key">…</span>` 的静态回退文本；
3. `README.md` / `README.en.md` 中 `SHOWCASE:STATUS` 标记块。

用法（在仓库根目录执行）：

    python docs/website/scripts/showcase_sync.py            # 写入全部产物
    python docs/website/scripts/showcase_sync.py --check    # 只校验，不写；有漂移则 exit 1

`--check` 供 GitHub Pages workflow 与发布前检查使用：文档、首页、运行时
数据三处口径不一致时直接失败，而不是把旧数字发出去。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

WEB_ROOT = Path(__file__).resolve().parents[1]  # docs/website


def find_repo_root(start: Path) -> Path:
    """向上找到含 VERSION.json 的目录。

    站点原在仓库根的 website/，D06 迁到 docs/website/；用 VERSION.json 定位
    仓库根，层级再变也不会悄悄读写错文件。
    """
    for candidate in (start, *start.parents):
        if (candidate / "VERSION.json").is_file():
            return candidate
    raise SystemExit(f"[REPO_ROOT_NOT_FOUND] 未找到 VERSION.json：{start}")


REPO_ROOT = find_repo_root(WEB_ROOT)
STATUS_PATH = WEB_ROOT / "status.json"
DATA_JS_PATH = WEB_ROOT / "assets" / "data" / "status.js"
INDEX_PATH = WEB_ROOT / "index.html"
VERSION_PATH = REPO_ROOT / "VERSION.json"

BEGIN_MARK = "<!-- SHOWCASE:STATUS:BEGIN -->"
END_MARK = "<!-- SHOWCASE:STATUS:END -->"

STATUS_SPAN_RE = re.compile(
    r'(<span\b[^>]*\bdata-status="(?P<key>[^"]+)"[^>]*>)(?P<value>[^<]*)(</span>)'
)


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def flatten(data: dict, prefix: str = "") -> dict:
    flat: dict[str, object] = {}
    for key, value in data.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten(value, name + "."))
        else:
            flat[name] = value
    return flat


def render_status_js(status: dict) -> str:
    payload = json.dumps(status, ensure_ascii=False, indent=2, sort_keys=True)
    return (
        "/* 本文件由 docs/website/scripts/showcase_sync.py 生成，请勿手改。\n"
        "   状态源：docs/website/status.json */\n"
        "window.AGENTHUB_STATUS = "
        + payload
        + ";\n"
    )


def patch_index(html: str, flat: dict) -> tuple[str, list[str]]:
    missing: list[str] = []
    seen: set[str] = set()

    def replace(match: re.Match) -> str:
        key = match.group("key")
        seen.add(key)
        if key not in flat:
            missing.append(key)
            return match.group(0)
        value = str(flat[key])
        return match.group(1) + value + match.group(4)

    return STATUS_SPAN_RE.sub(replace, html), missing


def readme_block(status: dict, lang: str) -> str:
    version = status["version"]
    release = status["release"]
    counts = status["counts"]
    site = status["site"]

    if lang == "en":
        body = [
            "**Showcase status** (auto-synced from `docs/website/status.json`, "
            "do not edit by hand)",
            "",
            f"- In development: `{version['current']}` ({version['channel']}, "
            f"build `{version['build_id']}`)",
            f"- Last published: `{release['latest_published']}` ({release['published_at']}) — "
            "0.5.0 and later are local candidates, not releases",
            f"- Console views {counts['console_views']} · Worker MCP tools "
            f"{counts['worker_tools']} · Controller MCP tools {counts['controller_tools']} "
            f"· data-root migration cases {counts['migration_cases']} "
            f"· test functions {counts['test_functions']} in "
            f"{counts['test_files']} files (source count, not a full run)",
            f"- Online showcase: <{site['url']}>",
        ]
    else:
        body = [
            "**展示状态**（由 `docs/website/status.json` 自动同步，请勿手改）",
            "",
            f"- 当前开发：`{version['current']}`（{version['channel']}，构建 `{version['build_id']}`）",
            f"- 最近发布：`{release['latest_published']}`（{release['published_at']}）——"
            "0.5.0 及之后均为本地候选，未发布",
            f"- 控制台 {counts['console_views']} 视图 · Worker MCP {counts['worker_tools']} 工具 "
            f"· Controller MCP {counts['controller_tools']} 工具 "
            f"· 数据根迁移用例 {counts['migration_cases']} "
            f"· 测试函数 {counts['test_functions']} 项 / {counts['test_files']} 个文件"
            "（源码统计，非全量执行结果）",
            f"- 在线展示页：<{site['url']}>",
        ]
    return "\n".join([BEGIN_MARK, *body, END_MARK])


def patch_readme(text: str, status: dict, lang: str) -> str:
    if BEGIN_MARK not in text or END_MARK not in text:
        raise SystemExit(
            f"[MISSING_MARKERS] {lang}: README 缺少 {BEGIN_MARK} / {END_MARK} 标记块"
        )
    head, _, rest = text.partition(BEGIN_MARK)
    _, _, tail = rest.partition(END_MARK)
    return head + readme_block(status, lang) + tail


def check_version(status: dict) -> list[str]:
    problems: list[str] = []
    if not VERSION_PATH.exists():
        return [f"[VERSION_MISSING] {VERSION_PATH}"]
    version = load_json(VERSION_PATH)
    declared = status["version"]
    if version.get("version") != declared["current"]:
        problems.append(
            "[VERSION_DRIFT] status.json version.current="
            f"{declared['current']} 与 VERSION.json version={version.get('version')} 不一致"
        )
    if version.get("channel") != declared["channel"]:
        problems.append(
            "[CHANNEL_DRIFT] status.json channel="
            f"{declared['channel']} 与 VERSION.json channel={version.get('channel')} 不一致"
        )
    if version.get("build_id") and version.get("build_id") != declared["build_id"]:
        problems.append(
            "[BUILD_ID_NOTE] build_id 已变化（status.json="
            f"{declared['build_id']} / VERSION.json={version.get('build_id')}），"
            "仅提示，不阻断"
        )
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="同步 AgentHub 展示状态单一来源")
    parser.add_argument("--check", action="store_true", help="只校验漂移，不写文件")
    args = parser.parse_args()

    status = load_json(STATUS_PATH)
    flat = flatten(status)

    notes = check_version(status)
    blocking = [note for note in notes if not note.startswith("[BUILD_ID_NOTE]")]
    for note in notes:
        print(note)

    index_before = INDEX_PATH.read_text(encoding="utf-8")
    index_after, missing = patch_index(index_before, flat)
    for key in missing:
        blocking.append(f"[STATUS_KEY_UNKNOWN] index.html 引用了 status.json 不存在的键：{key}")

    js_after = render_status_js(status)

    readmes: dict[Path, tuple[str, str]] = {}
    for name, lang in (("README.md", "zh"), ("README.en.md", "en")):
        path = REPO_ROOT / name
        if not path.exists():
            continue
        before = path.read_text(encoding="utf-8")
        readmes[path] = (before, patch_readme(before, status, lang))

    if args.check:
        drift = []
        if index_before != index_after:
            drift.append("[INDEX_DRIFT] index.html 的 data-status 文本与 status.json 不一致")
        current_js = DATA_JS_PATH.read_text(encoding="utf-8") if DATA_JS_PATH.exists() else ""
        if current_js != js_after:
            drift.append("[DATA_DRIFT] assets/data/status.js 未随 status.json 更新")
        for path, (before, after) in readmes.items():
            if before != after:
                drift.append(f"[README_DRIFT] {path.name} 的状态块未同步")
        for item in drift:
            print(item)
        if blocking or drift:
            print(f"[FAIL] 展示状态存在 {len(blocking) + len(drift)} 处不一致")
            return 1
        print("[OK] 展示状态一致：index.html / status.js / README 均与 docs/website/status.json 对齐")
        return 0

    DATA_JS_PATH.parent.mkdir(parents=True, exist_ok=True)
    DATA_JS_PATH.write_text(js_after, encoding="utf-8")
    if index_before != index_after:
        INDEX_PATH.write_text(index_after, encoding="utf-8")
    for path, (before, after) in readmes.items():
        if before != after:
            path.write_text(after, encoding="utf-8")

    print(
        "[OK] 已同步：assets/data/status.js"
        + ("、index.html" if index_before != index_after else "")
        + ("、" + "、".join(p.name for p, (b, a) in readmes.items() if b != a) if any(
            b != a for b, a in readmes.values()
        ) else "")
    )
    if blocking:
        print(f"[FAIL] 仍有 {len(blocking)} 处需要人工修正")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
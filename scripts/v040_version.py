#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Rewrite VERSION.json for the v0.4.0-preview unified product.

Run from the program root:

    python scripts/v040_version.py

It recomputes every component digest from the *current* tree, so the identity
block never claims a digest that no longer matches the files.  It does not
touch the release ZIP; ``scripts/build_release.py`` does that afterwards.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agenthub_runtime.version import component_digest  # noqa: E402

VERSION = "0.4.0-preview"
BUILD_ID = "v040-20261204-PREVIEW-R1"
BASELINE = "v0.3.0-dev / v030-20261203-S01"

# id -> (path, entry, module, version, role, kind)
MODULES = {
    "s02_task_center": ("agenthub_task_center", "agenthub_task_center/cli.py",
                        "agenthub_task_center", "0.3.0-s02",
                        "S02 AI 协作任务中心（只读回读 + 草稿）", "python"),
    "s03_projects": ("agenthub_projects", "agenthub_projects/cli.py",
                     "agenthub_projects", "0.3.0-s03",
                     "S03 多项目接入 / 路径授权（非 OS 沙箱）", "python"),
    "s04_model_router": ("agenthub_model_router", "agenthub_model_router/router.py",
                         "agenthub_model_router", "1.0.0",
                         "S04 多模型成本路由（opt-in，默认 BYPASS）", "python"),
    "s05_browser_workspace": ("modules/s05_browser_workspace/agenthub_browser_workspace",
                              "modules/s05_browser_workspace/agenthub_browser_workspace/service.py",
                              "agenthub_browser_workspace", "0.1.0",
                              "S05 独立浏览器工作空间（复用 K06）", "python"),
    "s06_memory": ("agenthub_context", "agenthub_context/cli.py",
                   "agenthub_context", "0.3.0-s06",
                   "S06 项目记忆与上下文（任务书 / 上下文包）", "python"),
    "s07_testing_studio": ("testing_studio/agenthub_testing",
                           "testing_studio/agenthub_testing/cli.py",
                           "agenthub_testing", "0.3.0-s07",
                           "S07 软件测试工作台（执行 / DUT / 缺陷三态）", "python"),
    "s08_desktop_workspace": ("modules/s08_desktop_workspace/agenthub_desktop_workspace",
                              "modules/s08_desktop_workspace/agenthub_desktop_workspace/cli.py",
                              "agenthub_desktop_workspace", "0.1.0",
                              "S08 独立桌面工作台（复用 L02，SIMULATED_GUEST）", "python"),
    "s09_self_development": ("agenthub_devops", "agenthub_devops/cli.py",
                             "agenthub_devops", "1.0.0",
                             "S09 自举开发 / 依赖 / 冲突 / 合并计划", "python"),
    "integration": ("agenthub_integration", "agenthub_integration/panel_modules.py",
                    "agenthub_integration", "0.4.0-preview",
                    "v0.4.0 统一接入层（注册表 / 数据根 / 身份）", "python"),
}


def main() -> int:
    path = ROOT / "VERSION.json"
    doc = json.loads(path.read_text(encoding="utf-8-sig"))

    doc["version"] = VERSION
    doc["build_id"] = BUILD_ID
    doc["channel"] = "dev"
    doc["baseline_id"] = "v0.3.0-dev"
    doc["baseline_build_id"] = "v030-20261203-S01"
    doc["baseline_label"] = "v0.3.0-dev 收口：P01 集成树 + P02 客户端修复 + P03 使用层"
    doc["built_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    doc["data_root_policy"] = (
        "fail-closed: 生产只认 AGENTHUB_DATA_DIR（绝对路径）；"
        "测试必须 AGENTHUB_DATA_ROOT_MODE=test + 独立 AGENTHUB_TEST_DATA_ROOT；"
        "未设置直接拒绝，不默认到历史数据根")
    doc["deployment"]["data_root_default"] = ""
    doc["deployment"]["program_root_readonly"] = True
    doc["release_notes"] = (
        "v0.4.0-preview 将 S02–S09 八个模块统一进一个产品：一个 Controller、一个项目 "
        "registry、一个审批面、一个 N02/N04、一个 quota、一个外部数据根。")

    components = doc.setdefault("components", {})
    # refresh every pre-existing component digest against today's files
    for name, item in list(components.items()):
        rel = str(item.get("path") or "").strip("/")
        if not rel:
            continue
        digest = component_digest(ROOT, rel)
        item["digest"] = digest["sha256"]
        item["files"] = digest["files"]

    for key, (rel, entry, module, version, role, kind) in MODULES.items():
        target = ROOT / rel
        if not target.exists():
            components[key] = {"path": rel, "entry": entry, "kind": kind,
                               "module": module, "role": role, "version": version,
                               "version_role": "product_component",
                               "version_source": None, "files": 0,
                               "digest": "sha256:missing"}
            continue
        digest = component_digest(ROOT, rel)
        components[key] = {
            "path": rel, "entry": entry, "kind": kind, "module": module,
            "role": role, "version": version, "version_role": "product_component",
            "version_source": None, "files": digest["files"],
            "digest": digest["sha256"],
        }

    doc["product_version_rule"] = (
        "顶层 version 是唯一产品版本；components[*].version 只是子版本。"
        "S02–S09 不再作为独立产品发布。")
    doc["python_requires"] = ">=3.10,<3.14"
    doc["python_tested"] = "3.12.10"

    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("VERSION", doc["version"], "components", len(components))
    for key in MODULES:
        print(" ", key, components[key]["files"], components[key]["digest"][:24])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

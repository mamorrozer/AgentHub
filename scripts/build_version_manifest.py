# -*- coding: utf-8 -*-
"""构建/刷新 VERSION.json（N01）。

用法（在程序根执行）::

    python scripts/build_version_manifest.py --channel dev --build-id 20261203-N01

只写 VERSION.json 一个文件；源码摘要不包含 VERSION.json 自身，因此可重复运行。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _extra in (str(ROOT / "src"), str(ROOT)):
    if _extra not in sys.path:
        sys.path.insert(0, _extra)

from agenthub_runtime import profile, version  # noqa: E402

# 组件版本的角色：产品版本只由 VERSION.json 顶层 ``version`` 定义，
# 组件自己的数字要么是协议兼容标签，要么是内部构建号，都不冒充产品版本。
VERSION_ROLE = {
    "controller": "mcp_compat_tag",   # leader 契约要求 serverInfo.version ∈ [1.4.2, 2.0.0)
    "engine": "internal_engine",
    "runtime": "internal_runtime",
}
DEFAULT_BASELINE_LABEL = "v0.3.0-dev 收口：P01 集成树 + P02 客户端修复 + P03 使用层"


def build(channel: str, build_id: str, baseline_id: str, version_text: str | None,
          baseline_label: str = DEFAULT_BASELINE_LABEL) -> dict:
    manifest = version.load_manifest(ROOT)
    product_version = version_text or manifest.get("version") or "0.3.0-dev"
    components = {}
    for comp in profile.COMPONENTS:
        dig = version.component_digest(ROOT, comp["path"])
        item = {
            "role": comp["role"],
            "kind": comp["kind"],
            "module": comp.get("module"),
            "path": comp["path"],
            "entry": comp.get("entry"),
            "digest": dig["sha256"],
            "files": dig["files"],
            "version": None,
            "version_source": None,
        }
        if comp.get("version_source"):
            file, name = comp["version_source"]
            item["version"] = version.read_constant(file, name, ROOT)
            item["version_source"] = "%s:%s" % (file, name)
        item["version_role"] = VERSION_ROLE.get(comp["id"], "product_component")
        components[comp["id"]] = item
    dig = version.source_digest(ROOT)
    doc = {
        "schema": version.SCHEMA,
        "product": "AgentHub",
        "version": product_version,
        "channel": channel,
        "build_id": build_id,
        "baseline_id": baseline_id,
        "baseline_label": baseline_label,
        # 不写构建机的绝对路径：安装后该字段仍然是可读的产品标签。
        "source_origin": "AgentHub_v0.3.0-dev",
        "built_at": None,
        "python_requires": ">=3.12,<3.13",
        "python_tested": "3.12.10",
        "source_digest": dig["sha256"],
        "source_file_count": dig["files"],
        "data_root_policy": "fail-closed: 只认 AGENTHUB_DATA_DIR 或 config/data_root.json；缺失/版本冲突/路径不一致一律拒绝",
        "deployment": {
            "program_root_readonly": True,
            "data_root_default": "explicit: config/data_root.json or AGENTHUB_DATA_DIR (suggested %LOCALAPPDATA%\\AgentHub\\data\\v0.4.0-preview)",
            "install_entry": "install.cmd",
            "start_entry": "start.cmd",
            "admin_entry": "agenthub-admin.cmd",
            "launcher_entry": "agenthub.cmd",
        },
        "product_version_rule": (
            "顶层 version 是唯一产品版本；components[*].version 只作子版本，"
            "mcp_compat_tag 表示 MCP 协议兼容标签，internal_* 表示内部构建号。"
        ),
        "compatibility": {
            "schema": "agenthub.runtime.compat/1",
            "peer_rule": "release 渠道要求 build_id 完全一致；dev/preview 允许同版本不同构建并给出 WARN",
            "refuse_channels": ["release"],
            "version_handshake": "agenthub_runtime.handshake",
        },
        "components": components,
    }
    from datetime import datetime, timezone
    doc["built_at"] = datetime.now(timezone.utc).isoformat()
    return doc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default="dev", choices=["dev", "preview", "release"])
    parser.add_argument("--build-id", default=None)
    parser.add_argument("--baseline-id", default="v0.3.0-dev")
    parser.add_argument("--baseline-label", default=DEFAULT_BASELINE_LABEL)
    parser.add_argument("--version", dest="version_text", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    build_id = args.build_id or ("%s-%s" % (args.channel, __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M")))
    doc = build(args.channel, build_id, args.baseline_id, args.version_text, args.baseline_label)
    text = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.dry_run:
        print(text)
        return 0
    (ROOT / version.MANIFEST_NAME).write_text(text, encoding="utf-8")
    print("wrote %s  version=%s channel=%s build=%s digest=%s" % (
        ROOT / version.MANIFEST_NAME, doc["version"], doc["channel"], doc["build_id"],
        doc["source_digest"][:23]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python
"""First-run bootstrap for a freshly extracted release tree.

Does three idempotent things and never writes credentials:

1. creates the writable data root (projects / logs / state);
2. generates the two synthetic sample projects from their shipped seeds;
3. prints an explicit "what just happened / what to do next" summary.

Called by ``start.cmd`` before the panel starts. Exit code 0 means the first-run
state is usable; 1 means the samples could not be created (start still proceeds,
the panel simply shows fewer projects).
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "scripts"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))


def _project_count(data_root: Path) -> list[str]:
    root = data_root / "projects"
    if not root.is_dir():
        return []
    return sorted(
        child.name
        for child in root.iterdir()
        if child.is_dir() and (child / ".agenthub_personal" / "state.json").is_file()
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="AgentHub first-run bootstrap")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    try:
        from personal import runtime

        data = Path(runtime.data_root()).resolve()
        for name in ("projects", "workers", "panel/state", "state", "logs"):
            (data / name).mkdir(parents=True, exist_ok=True)
        import init_samples

        created = init_samples.ensure(app_root=root, data_root=data)
        projects = _project_count(data)
        doc = {
            "schema": "agenthub.first-run-bootstrap/1",
            "app_root": str(root),
            "data_root": str(data),
            "created_samples": created,
            "ready_projects": projects,
            "config_present": (root / "config.json").is_file(),
        }
        marker = data / "state" / "first_run.json"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        print("[首次启动] 数据目录：%s" % data)
        if created:
            print("[首次启动] 已生成合成示例：%s" % "、".join(created))
        else:
            print("[首次启动] 合成示例已存在，未覆盖任何项目状态")
        print("[首次启动] 可用项目 %d 个：%s" % (len(projects), "、".join(projects) or "（无）"))
        if not doc["config_present"]:
            print("[首次启动] 还没有 config.json：先运行 wizard.cmd（默认 local/offline）")
        else:
            print("[首次启动] config.json 已就绪，离线模式不需要任何账号")
        return 0
    except Exception:  # noqa: BLE001 - never block the panel on sample creation
        print("[首次启动][WARN] 合成示例初始化失败，面板仍会启动：")
        print(traceback.format_exc(limit=2).strip())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

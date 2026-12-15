# -*- coding: utf-8 -*-
"""历史目录空间占用与归档建议（只记录，不删除）。

扫描 AGENTHUB_STORAGE_ROOT（默认当前目录）下的 release / lab / 顶层散落目录，输出每个目录的大小、
文件数、最后修改时间与建议类别。``deleted_files`` 永远为 0，本模块没有删除能力。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = "agenthub.runtime.storage/1"
DEFAULT_ROOT = Path(os.environ.get("AGENTHUB_STORAGE_ROOT") or Path.cwd())
KEEP_NAMES = {"release", "lab", "product", "docs", "tools", "dev", "audit", "reports",
              "deliverables", "EngineeringBacklog", "handoff", "evidence"}


def _dir_size(path: Path, *, follow_links=False, max_files=None) -> dict:
    files = 0
    total = 0
    latest = 0.0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_symlink() and not follow_links:
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            stat = entry.stat(follow_symlinks=False)
                            files += 1
                            total += stat.st_size
                            latest = max(latest, stat.st_mtime)
                            if max_files and files >= max_files:
                                return {"files": files, "bytes": total,
                                        "latest_mtime": latest, "truncated": True}
                    except OSError:
                        continue
        except OSError:
            continue
    return {"files": files, "bytes": total, "latest_mtime": latest, "truncated": False}


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def classify(name: str, path: Path, parent: Path) -> dict:
    low = name.lower()
    if low.endswith((".zip", ".7z", ".tar", ".gz")):
        return {"category": "zip_artifact", "role": "发行压缩包"}
    if low.startswith("_trash") or "trash" in low:
        return {"category": "trash", "role": "历史回收目录"}
    if low.startswith("_stage") or "draft" in low or "preview_draft" in low:
        return {"category": "staging", "role": "候选/暂存构建"}
    if "superseded" in low or "_clean" in low or low.endswith("_clean2"):
        return {"category": "superseded", "role": "同版本被替代副本"}
    if (path / "VERSION.json").is_file():
        try:
            doc = json.loads((path / "VERSION.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            doc = {}
        category = "release_install" if parent.name.lower() == "release" else "source_snapshot"
        return {"category": category, "role": "安装/源码目录",
                "product_version": doc.get("version"), "channel": doc.get("channel"),
                "build_id": doc.get("build_id")}
    if parent.name.lower() == "release":
        return {"category": "release_legacy", "role": "旧版发行目录"}
    if parent.name.lower() == "lab":
        return {"category": "lab_experiment", "role": "实验/任务工作区"}
    return {"category": "other", "role": "其他"}


def _recommend(entry: dict, newest_release: str | None) -> dict:
    cat = entry["category"]
    name = entry["name"]
    age_days = entry.get("age_days")
    if entry["bytes"] >= 1024 ** 3 and cat in {"lab_experiment", "release_legacy"}:
        return {"action": "review", "target": None,
                "reason": "单目录超过 1 GB（%.0f MB）：确认是否包含可重建的 VM 镜像/缓存后再人工归档"
                          % entry["size_mb"]}
    if cat == "trash":
        return {"action": "archive", "target": str(DEFAULT_ROOT / "archive" / "trash"),
                "reason": "回收目录，确认无引用后归档；本报告不执行删除"}
    if cat == "staging":
        return {"action": "archive", "target": str(DEFAULT_ROOT / "archive" / "staging"),
                "reason": "暂存/草稿构建，保留最新一份即可"}
    if cat == "superseded":
        return {"action": "archive", "target": str(DEFAULT_ROOT / "archive" / "superseded"),
                "reason": "同版本被替代副本，保留 clean 后最新一份"}
    if cat == "release_legacy":
        if age_days and age_days > 30:
            return {"action": "archive", "target": str(DEFAULT_ROOT / "archive" / "releases"),
                    "reason": "旧版发行目录，超过 30 天未更新；保留 manifest/SHA 后归档"}
        return {"action": "keep", "target": None, "reason": "近期发行目录，暂不归档"}
    if cat == "zip_artifact":
        stem = name.rsplit(".", 1)[0]
        return {"action": "review", "target": None,
                "reason": "若同名目录已解压且校验一致，可归档该压缩包（需人工确认）"}
    if cat == "lab_experiment":
        if age_days and age_days > 14:
            return {"action": "review", "target": str(DEFAULT_ROOT / "archive" / "lab"),
                    "reason": "超过 14 天未修改的实验工作区；先确认 RESULT/REPORT 已归档"}
        return {"action": "keep", "target": None, "reason": "近期实验工作区"}
    if cat == "release_install":
        if name == newest_release:
            return {"action": "keep", "target": None, "reason": "当前最新发行/开发目录"}
        return {"action": "keep", "target": None, "reason": "发行安装目录，保留用于回滚"}
    return {"action": "keep", "target": None, "reason": "常规目录"}


def scan(root=DEFAULT_ROOT, *, max_files_per_dir=None) -> dict:
    root = Path(root)
    now = datetime.now(timezone.utc).timestamp()
    entries = []
    for top in ("release", "lab"):
        base = root / top
        if not base.is_dir():
            continue
        with os.scandir(base) as it:
            children = sorted((e for e in it if e.is_dir(follow_symlinks=False)),
                              key=lambda e: e.name.lower())
        for child in children:
            path = Path(child.path)
            size = _dir_size(path, max_files=max_files_per_dir)
            info = {"name": child.name, "path": str(path), "top": top,
                    "files": size["files"], "bytes": size["bytes"],
                    "truncated": size["truncated"],
                    "mtime": _iso(size["latest_mtime"]),
                    "age_days": round((now - size["latest_mtime"]) / 86400, 1)
                    if size["latest_mtime"] else None}
            info.update(classify(child.name, path, base))
            entries.append(info)
        with os.scandir(base) as it:
            files = sorted((e for e in it if e.is_file(follow_symlinks=False)),
                           key=lambda e: e.name.lower())
        for f in files:
            if f.name.lower().endswith((".zip", ".sha256", ".manifest.json", ".allowlist.json")):
                continue
            stat = f.stat(follow_symlinks=False)
            info = {"name": f.name, "path": f.path, "top": top, "files": 1,
                    "bytes": stat.st_size, "truncated": False,
                    "mtime": _iso(stat.st_mtime),
                    "age_days": round((now - stat.st_mtime) / 86400, 1)}
            info.update({"category": "other", "role": "散落文件"})
            entries.append(info)

    releases = [e for e in entries if e["category"] == "release_install"]
    newest = max(releases, key=lambda e: e.get("mtime") or "")["name"] if releases else None
    for entry in entries:
        entry["size_mb"] = round(entry["bytes"] / (1024 * 1024), 1)
    for entry in entries:
        entry["recommendation"] = _recommend(entry, newest)

    total = sum(e["bytes"] for e in entries)
    by_cat = {}
    for entry in entries:
        bucket = by_cat.setdefault(entry["category"], {"count": 0, "bytes": 0})
        bucket["count"] += 1
        bucket["bytes"] += entry["bytes"]

    archive_candidates = [e for e in entries if e["recommendation"]["action"] == "archive"]
    review_candidates = [e for e in entries if e["recommendation"]["action"] == "review"]
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "policy": "report-only：本工具不删除、不移动任何文件",
        "deleted_files": 0,
        "entry_count": len(entries),
        "total_bytes": total,
        "total_mb": round(total / (1024 * 1024), 1),
        "by_category": by_cat,
        "newest_release": newest,
        "archive_candidate_bytes": sum(e["bytes"] for e in archive_candidates),
        "archive_candidate_mb": round(sum(e["bytes"] for e in archive_candidates) / (1024 * 1024), 1),
        "review_candidate_bytes": sum(e["bytes"] for e in review_candidates),
        "review_candidate_mb": round(sum(e["bytes"] for e in review_candidates) / (1024 * 1024), 1),
        "entries": sorted(entries, key=lambda e: -e["bytes"]),
    }


def render_markdown(doc: dict, top_n: int = 25) -> str:
    lines = ["# AgentHub 历史目录空间报告（只读）", "",
             "- 生成时间：%s" % doc["generated_at"],
             "- 扫描根：`%s`" % doc["root"],
             "- 策略：**仅记录，不删除任何文件**（deleted_files=%d）" % doc["deleted_files"],
             "- 合计：%s MB / %d 个条目" % (doc["total_mb"], doc["entry_count"]),
             "- 可归档候选（archive，确认无引用后人工执行）：%s MB" % doc["archive_candidate_mb"],
             "- 需人工确认（review，可能是 VM 镜像/缓存）：%s MB" % doc["review_candidate_mb"], "",
             "## 按类别", "",
             "| 类别 | 数量 | 占用 MB |", "|---|---|---|"]
    for cat, bucket in sorted(doc["by_category"].items(), key=lambda x: -x[1]["bytes"]):
        lines.append("| %s | %d | %.1f |" % (cat, bucket["count"], bucket["bytes"] / (1024 * 1024)))
    lines += ["", "## 占用最大的 %d 个目录" % top_n, "",
              "| 目录 | 类别 | MB | 文件 | 最后修改 | 建议 |", "|---|---|---|---|---|---|"]
    for e in doc["entries"][:top_n]:
        rec = e["recommendation"]
        lines.append("| `%s` | %s | %.1f | %d | %s | %s：%s |" % (
            e["path"], e["category"], e["size_mb"], e["files"], (e["mtime"] or "-")[:10],
            rec["action"], rec["reason"]))
    lines += ["", "## 归档建议（需人工执行，本工具不动文件）", ""]
    for e in [x for x in doc["entries"] if x["recommendation"]["action"] == "archive"][:20]:
        lines.append("- `%s`（%.1f MB）→ %s" % (e["path"], e["size_mb"],
                                                e["recommendation"]["target"]))
    lines += ["", "## 需人工确认的大目录（不自动归档）", ""]
    for e in [x for x in doc["entries"] if x["recommendation"]["action"] == "review"][:10]:
        lines.append("- `%s`（%.1f MB）：%s" % (e["path"], e["size_mb"],
                                               e["recommendation"]["reason"]))
    lines.append("")
    return "\n".join(lines)

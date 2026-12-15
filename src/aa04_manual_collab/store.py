# -*- coding: utf-8 -*-
"""Workspace storage: packs, prompts, receipts and a rebuildable projection.

Layout::

    batches/<batch_id>/packs/<task>.json|.md
    batches/<batch_id>/prompts/<task>.md
    batches/<batch_id>/imports/<task>/<receipt_id>.json
    batches/<batch_id>/receipts.jsonl        append-only
    batches/<batch_id>/index.json            projection, rebuilt from JSONL
"""
from __future__ import annotations

import shutil
from pathlib import Path

from . import util


def batch_dir(root, batch_id: str) -> Path:
    return Path(root) / "batches" / util.slug(batch_id)


def paths(root, batch_id: str) -> dict:
    base = batch_dir(root, batch_id)
    return {
        "base": base,
        "packs": base / "packs",
        "prompts": base / "prompts",
        "imports": base / "imports",
        "receipts": base / "receipts.jsonl",
        "index": base / "index.json",
    }


def save_pack(root, pack: dict, markdown: str) -> dict:
    layout = paths(root, pack["batch_id"])
    json_path = util.write_json(layout["packs"] / ("%s.json" % pack["task_id"]), pack)
    md_path = util.write_text(layout["packs"] / ("%s.md" % pack["task_id"]), markdown)
    return {"json": str(json_path), "md": str(md_path)}


def save_prompt(root, batch_id: str, prompt: dict) -> Path:
    layout = paths(root, batch_id)
    return util.write_text(layout["prompts"] / ("%s.md" % prompt["task_id"]),
                           prompt["text"])


def load_packs(root, batch_id: str) -> dict:
    folder = paths(root, batch_id)["packs"]
    packs = {}
    for path in sorted(folder.glob("*.json")):
        doc = util.read_json(path)
        if isinstance(doc, dict) and doc.get("task_id"):
            packs[doc["task_id"]] = doc
    return packs


def append_receipt(root, receipt: dict) -> Path:
    layout = paths(root, receipt["batch_id"])
    util.write_json(layout["imports"] / receipt["task_id"] /
                    ("%s.json" % receipt["receipt_id"]), receipt)
    return util.append_jsonl(layout["receipts"], receipt)


def save_import_source(root, receipt: dict, source_path) -> dict:
    """Keep the bytes that were imported, next to the receipt that cites them.

    A receipt is only re-checkable if the source bytes survive.  The copy is
    written inside this workspace; the original task folder is never touched.
    """
    layout = paths(root, receipt["batch_id"])
    source = Path(source_path).resolve()
    folder = layout["imports"] / receipt["task_id"]
    suffix = source.suffix or ".json"
    target = folder / ("%s.source%s" % (receipt["receipt_id"], suffix))
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return {"path": str(target), "sha256": util.sha256_file(target),
            "bytes": target.stat().st_size,
            "original": str(source)}


def load_receipts(root, batch_id: str) -> list[dict]:
    return util.read_jsonl(paths(root, batch_id)["receipts"])


def rebuild_index(root, batch_id: str) -> dict:
    receipts = load_receipts(root, batch_id)
    latest = {}
    for receipt in receipts:
        key = receipt["task_id"]
        if key not in latest or receipt["imported_at"] >= latest[key]["imported_at"]:
            latest[key] = receipt
    index = {
        "schema": "aa04.receipt-index/1",
        "batch_id": batch_id,
        "generated_at": util.now_iso(),
        "receipt_count": len(receipts),
        "tasks": [{"task_id": key,
                   "state": value["state"],
                   "success": bool(value.get("success")),
                   "fatal": value.get("fatal") or [],
                   "receipt_id": value["receipt_id"]}
                  for key, value in sorted(latest.items())],
        "authority": "projection-only",
        "not_approval_ledger": True,
        "note": "index.json 可从 receipts.jsonl 完整重建；它不是任务状态权威。",
    }
    util.write_json(paths(root, batch_id)["index"], index)
    return index

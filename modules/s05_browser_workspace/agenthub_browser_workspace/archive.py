"""Unified archive.

One run directory per workspace close (or explicit snapshot) holding four kinds
of artefacts under a single manifest:

    results/     test / acceptance results (JSON)
    screenshots/ K06 evidence screenshots (PNG)
    downloads/   files the browser saved inside the authorized download root
    logs/        events.jsonl, summary.json, operator ops.jsonl
    frames/      the last live frames the page showed
    ui/          screenshots of the workspace page itself

Every file in the manifest carries size + SHA-256 so a reviewer can verify the
archive without trusting the viewer.
"""
from __future__ import annotations

import os
import shutil
from typing import Any, Dict, Iterable, List, Optional

from .util import file_entry, now_iso, read_json, stamp, walk_files, write_json

KINDS = ("results", "screenshots", "downloads", "logs", "frames", "ui")


class Archive(object):
    def __init__(self, config):
        self.config = config

    # -- run directories ----------------------------------------------------
    def run_dir(self, ws_id: str, run_id: Optional[str] = None) -> str:
        return os.path.join(self.config.archive_dir, ws_id, run_id or "")

    def begin(self, ws_id: str, record: Dict[str, Any], run_id: Optional[str] = None) -> Dict[str, Any]:
        run_id = run_id or "run-%s" % stamp()
        directory = self.run_dir(ws_id, run_id)
        for kind in KINDS:
            os.makedirs(os.path.join(directory, kind), exist_ok=True)
        meta = {
            "schema": "s05.archive.run/1",
            "wsId": ws_id,
            "runId": run_id,
            "project": record.get("project"),
            "taskId": record.get("taskId"),
            "mode": "headless" if record.get("headless") else "headed",
            "profile": (record.get("profile") or {}).get("name"),
            "profileDir": (record.get("profile") or {}).get("dir"),
            "createdAt": now_iso(),
            "startedAt": record.get("createdAt"),
            "workspaceState": record.get("state"),
            "dir": directory,
        }
        write_json(os.path.join(directory, "meta.json"), meta)
        return {"runId": run_id, "dir": directory, "meta": meta}

    # -- collectors ---------------------------------------------------------
    def add_results(self, directory: str, payload: Dict[str, Any], name: str = "results.json") -> str:
        target = os.path.join(directory, "results", name)
        write_json(target, payload)
        return target

    def add_file(self, directory: str, kind: str, source: str, name: Optional[str] = None) -> Optional[str]:
        if not os.path.isfile(source):
            return None
        directory_kind = os.path.join(directory, kind)
        os.makedirs(directory_kind, exist_ok=True)
        base = name or os.path.basename(source)
        target = os.path.join(directory_kind, base)
        if os.path.abspath(target) == os.path.abspath(source):
            return target
        counter = 1
        stem, ext = os.path.splitext(base)
        while os.path.exists(target):
            target = os.path.join(directory_kind, "%s-%d%s" % (stem, counter, ext))
            counter += 1
        shutil.copy2(source, target)
        return target

    def collect(self, directory: str, record: Dict[str, Any]) -> Dict[str, Any]:
        """Copy everything the workspace produced into the run directory."""
        copied = {"results": 0, "screenshots": 0, "downloads": 0, "logs": 0, "frames": 0, "ui": 0}
        evidence = record.get("evidenceDir")
        if evidence and os.path.isdir(evidence):
            for name in ("summary.json", "events.jsonl", "meta.json"):
                if self.add_file(directory, "logs", os.path.join(evidence, name)):
                    copied["logs"] += 1
            shots = os.path.join(evidence, "screenshots")
            for path in walk_files(shots) if os.path.isdir(shots) else []:
                if self.add_file(directory, "screenshots", path):
                    copied["screenshots"] += 1
            jsonl = os.path.join(evidence, "requests.jsonl")
            if os.path.isfile(jsonl):
                self.add_file(directory, "logs", jsonl)

        downloads_root = record.get("downloadDir")
        if downloads_root and os.path.isdir(downloads_root):
            for path in walk_files(downloads_root):
                if self.add_file(directory, "downloads", path, os.path.basename(path)):
                    copied["downloads"] += 1

        ops_log = self.config.ops_log_path(record["wsId"])
        if os.path.isfile(ops_log):
            if self.add_file(directory, "logs", ops_log, "ops.jsonl"):
                copied["logs"] += 1

        live_dir = os.path.join(self.config.live_dir, record["wsId"])
        if os.path.isdir(live_dir):
            frames = sorted(name for name in os.listdir(live_dir) if name.lower().endswith(".jpg"))
            for name in frames[-4:]:
                if self.add_file(directory, "frames", os.path.join(live_dir, name)):
                    copied["frames"] += 1

        for path in record.get("uiShots") or []:
            if self.add_file(directory, "ui", path):
                copied["ui"] += 1
        return copied

    # -- manifest -----------------------------------------------------------
    def finalize(self, directory: str, outcome: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        entries = []
        for path in walk_files(directory):
            name = os.path.basename(path)
            if name == "manifest.json":
                continue
            rel = os.path.relpath(path, directory).replace("\\", "/")
            kind = rel.split("/")[0] if "/" in rel else "root"
            entries.append(file_entry(path, directory, kind))
        manifest = {
            "schema": "s05.archive.manifest/1",
            "runId": os.path.basename(directory),
            "finishedAt": now_iso(),
            "outcome": outcome,
            "fileCount": len(entries),
            "bytes": sum(e["bytes"] for e in entries),
            "counts": {
                kind: len([e for e in entries if e["kind"] == kind]) for kind in KINDS
            },
            "files": entries,
        }
        if extra:
            manifest["extra"] = extra
        write_json(os.path.join(directory, "manifest.json"), manifest)
        return manifest

    # -- read-side ----------------------------------------------------------
    def runs(self, ws_id: str) -> List[Dict[str, Any]]:
        root = self.run_dir(ws_id)
        if not os.path.isdir(root):
            return []
        rows: List[Dict[str, Any]] = []
        for name in sorted(os.listdir(root), reverse=True):
            directory = os.path.join(root, name)
            if not os.path.isdir(directory):
                continue
            manifest = read_json(os.path.join(directory, "manifest.json"), None)
            rows.append({
                "runId": name,
                "dir": directory,
                "manifest": manifest,
                "counts": (manifest or {}).get("counts") or {},
                "outcome": (manifest or {}).get("outcome"),
                "finishedAt": (manifest or {}).get("finishedAt"),
                "bytes": (manifest or {}).get("bytes") or 0,
            })
        return rows

    def latest_run(self, ws_id: str) -> Optional[str]:
        runs = self.runs(ws_id)
        return runs[0]["runId"] if runs else None

    def list_files(self, ws_id: str, run_id: Optional[str] = None) -> List[Dict[str, Any]]:
        directory = self.run_dir(ws_id, run_id or self.latest_run(ws_id) or "")
        if not os.path.isdir(directory):
            return []
        rows = []
        for path in walk_files(directory):
            rel = os.path.relpath(path, directory).replace("\\", "/")
            if rel == "manifest.json":
                continue
            rows.append(file_entry(path, directory, rel.split("/")[0]))
        return sorted(rows, key=lambda r: r["rel"])

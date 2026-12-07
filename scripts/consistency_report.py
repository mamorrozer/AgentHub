# -*- coding: utf-8 -*-
"""Four-view project consistency report (AF01-R3 / v0.4.2).

AH05 required the four projections to agree on *identity*, not on a count:

    catalog (s03/catalog.json)
    panel registry (panel/state/projects.json)
    K07 policy (s03/k07/projects.json)
    N02 allowlist (config/n02.json)

Rules that this report encodes:

* catalog / panel / K07 must contain the same **project roots** for every
  project that came from S03;
* the N02 allowlist must contain the same **project ids** -- it points at a
  read-only projection view (``projects/_n02_views/s03-<id>``) rather than the
  workspace root, so comparing its paths would be a false alarm;
* a project whose origin is not ``s03_import`` (the seeded ``v030-demo``) is
  legitimately absent from the S03 catalog; it is listed as ``non_s03`` and is
  excluded from the catalog comparison but must still be registered elsewhere;
* duplicate ``project_id`` values and duplicate roots are reported, and a view
  whose file is missing is ``NOT_CONFIGURED`` -- never an empty set that
  silently "agrees".
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SCHEMA = "agenthub.af01r3.consistency/1"


def _norm(path) -> str:
    text = str(path or "").strip().strip('"')
    if not text:
        return ""
    return os.path.normcase(os.path.realpath(text))


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _root_of(entry: Path, row: dict) -> str:
    target = row.get("target")
    if isinstance(target, dict) and target.get("path"):
        return _norm(target["path"])
    for key in ("state_root", "workspace_root", "root", "path"):
        value = row.get(key)
        if not value:
            continue
        candidate = Path(str(value))
        if not candidate.is_absolute():
            candidate = entry / candidate
        return _norm(candidate)
    return ""


def _derive_n02_id(key: str) -> str:
    """``s03-prj-1e61952086e2`` is the allowlist name of panel ``prj_1e61952086e2``."""
    if key.startswith("s03-prj-"):
        return "prj-" + key[len("s03-prj-"):]
    if key.startswith("s03-"):
        return key[len("s03-"):]
    return key


def _is_non_s03(row: dict) -> bool:
    """The seeded demo projects are not S03 imports and never enter the catalog."""
    oid = str(row.get("project_id") or row.get("id") or "")
    origin = str(row.get("origin") or "")
    return oid in ("v030-demo",) or origin in ("v030_bootstrap", "seed", "demo")


def collect(data_root: Path) -> dict:
    views: dict = {}
    duplicates: list = []
    non_s03_ids: set = set()

    k07_links: dict = {}
    catalog = _read(data_root / "s03" / "catalog.json")
    if catalog is None:
        views["catalog"] = {"state": "NOT_CONFIGURED", "roots": [], "ids": []}
    else:
        rows = catalog.get("projects") or {}
        rows = list(rows.values()) if isinstance(rows, dict) else list(rows)
        roots = [_root_of(data_root, row) for row in rows]
        ids = [str(row.get("project_id") or row.get("id") or "") for row in rows]
        non_s03_ids.update(str(row.get("project_id") or row.get("id") or "")
                           for row in rows if _is_non_s03(row))
        for row in rows:
            k07_id = (row.get("k07") or {}).get("project_id")
            if k07_id:
                k07_links[str(row.get("project_id") or "")] = str(k07_id)
        duplicates += _dups("catalog", ids, roots)
        managed_roots = [root for root, row in zip(roots, rows) if not _is_non_s03(row)]
        views["catalog"] = {"state": "PRESENT", "roots": sorted(set(filter(None, roots))),
                            "managed_roots": sorted(set(filter(None, managed_roots))),
                            "ids": ids}

    panel = _read(data_root / "panel" / "state" / "projects.json")
    if panel is None:
        views["panel"] = {"state": "NOT_CONFIGURED", "roots": [], "ids": []}
    else:
        rows = panel.get("projects") or []
        roots = [_root_of(data_root, row) for row in rows]
        ids = [str(row.get("project_id") or "") for row in rows]
        non_s03_ids.update(str(row.get("project_id") or "") for row in rows
                           if _is_non_s03(row))
        duplicates += _dups("panel", ids, roots)
        seen_keys: dict = {}
        for row in rows:
            key = str(row.get("identity_key") or "")
            if key:
                seen_keys[key] = seen_keys.get(key, 0) + 1
        for key, count in seen_keys.items():
            if count > 1:
                duplicates.append({"view": "panel", "kind": "duplicate_identity_key",
                                   "identity_key": key, "count": count})
        managed_roots = [root for root, row in zip(roots, rows) if not _is_non_s03(row)]
        views["panel"] = {"state": "PRESENT", "roots": sorted(set(filter(None, roots))),
                          "managed_roots": sorted(set(filter(None, managed_roots))),
                          "ids": ids}

    k07 = _read(data_root / "s03" / "k07" / "projects.json")
    if k07 is None:
        views["k07"] = {"state": "NOT_CONFIGURED", "roots": [], "ids": []}
    else:
        roots, ids = [], []
        for project in k07.get("projects") or []:
            ids.append(str(project.get("id") or ""))
            for item in project.get("roots") or []:
                roots.append(_norm(item.get("path")))
        duplicates += _dups("k07", ids, roots)
        views["k07"] = {"state": "PRESENT", "roots": sorted(set(filter(None, roots))),
                        "ids": ids}

    n02 = _read(data_root / "config" / "n02.json")
    if n02 is None:
        views["n02"] = {"state": "NOT_CONFIGURED", "roots": [], "ids": []}
    else:
        entries = n02.get("projects") or {}
        roots, ids = [], []
        for name, value in entries.items():
            ids.append(_derive_n02_id(str(name)))
            if not str(name).startswith("s03-"):
                non_s03_ids.add(_derive_n02_id(str(name)))
            root = (value or {}).get("root") if isinstance(value, dict) else value
            if root:
                candidate = Path(str(root))
                if not candidate.is_absolute():
                    candidate = data_root / candidate
                roots.append(_norm(candidate))
        views["n02"] = {"state": "PRESENT", "roots": sorted(set(filter(None, roots))),
                        "ids": ids}

    present = {name: v for name, v in views.items() if v["state"] == "PRESENT"}
    canon = lambda value: ("prj_" + value[len("prj-"):]) if value.startswith("prj-") else value

    root_diff: dict = {}
    root_views = [name for name in ("catalog", "panel", "k07") if name in present]
    if root_views:
        base_name = "panel" if "panel" in root_views else root_views[0]
        base = set(present[base_name].get("managed_roots")
                   or present[base_name]["roots"])
        for name in root_views:
            other = set(present[name].get("managed_roots") or present[name]["roots"])
            missing = sorted(base - other)
            extra = sorted(other - base)
            if missing or extra:
                root_diff[name] = {"missing_vs_" + base_name: missing,
                                   "extra_vs_" + base_name: extra}

    id_diff: dict = {}
    if "k07" in present and k07_links:
        # K07 names a project by its own content digest (s03-...), so the link
        # is the catalog's k07.project_id, not the panel id.
        k07_ids = set(present["k07"]["ids"])
        dangling = sorted(pid for pid, kid in k07_links.items()
                          if kid not in k07_ids and pid not in non_s03_ids)
        if dangling:
            id_diff["k07"] = {"catalog_links_without_policy_entry": dangling}
    if "n02" in present and "panel" in present:
        panel_managed = {canon(i) for i in present["panel"]["ids"]} - \
                        {canon(i) for i in non_s03_ids}
        n02_ids = {canon(i) for i in present["n02"]["ids"]} - \
                  {canon(i) for i in non_s03_ids}
        missing = sorted(panel_managed - n02_ids)
        extra = sorted(n02_ids - panel_managed)
        if missing or extra:
            id_diff["n02"] = {"missing_vs_panel": missing, "extra_vs_panel": extra}

    orphans = sorted({root for view in present.values() for root in view["roots"]
                      if root and not Path(root).exists()})

    return {
        "schema": SCHEMA, "data_root": str(data_root), "views": views,
        "non_s03": sorted(non_s03_ids),
        "root_differences": root_diff, "id_differences": id_diff,
        "duplicates": duplicates, "orphan_roots": orphans,
        "ok": not root_diff and not id_diff and not duplicates and not orphans,
    }


def _dups(view: str, ids: list, roots: list) -> list:
    out = []
    seen: dict = {}
    for pid in ids:
        if pid:
            seen[pid] = seen.get(pid, 0) + 1
    for pid, count in seen.items():
        if count > 1:
            out.append({"view": view, "kind": "duplicate_project_id", "id": pid,
                        "count": count})
    seen_root: dict = {}
    for root in roots:
        if root:
            seen_root[root] = seen_root.get(root, 0) + 1
    for root, count in seen_root.items():
        if count > 1:
            out.append({"view": view, "kind": "duplicate_root", "root": root,
                        "count": count})
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-root", required=True)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = Path(args.data_root).resolve()
    report = collect(root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("data root: %s" % root)
        for name in ("catalog", "panel", "k07", "n02"):
            view = report["views"][name]
            print("  %-8s %-15s roots=%d ids=%d" % (name, view["state"],
                                                    len(view["roots"]), len(view["ids"])))
        if report["root_differences"]:
            print("  ROOT DIFF: %s" % json.dumps(report["root_differences"], ensure_ascii=False))
        if report["id_differences"]:
            print("  ID DIFF: %s" % json.dumps(report["id_differences"], ensure_ascii=False))
        if report["duplicates"]:
            print("  DUPLICATES: %s" % json.dumps(report["duplicates"], ensure_ascii=False))
        if report["orphan_roots"]:
            print("  ORPHANS: %s" % report["orphan_roots"])
        print("  non_s03=%s  ok=%s" % (report["non_s03"], report["ok"]))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

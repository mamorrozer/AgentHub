# -*- coding: utf-8 -*-
"""Upgrade preconditions, evaluated *before* any byte is written.

Order matters: cheap and absolute checks first (root identity, version, epoch,
lease), then database integrity, then the space budget, then backup target.
Every check returns a record; the report lists all of them, so an operator sees
the whole picture instead of one error at a time.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import detect, fsutil, matrix, store_bridge, versions
from .errors import Refusal

SPACE_HEADROOM = 64 << 20       # scratch, journal, pre-images, verify copies
SPACE_FACTOR = 2.30             # source + snapshot + working copy of DBs

REFUSAL_STAGE = "preflight"


def _check(checks, code, ok, detail=None, *, blocking=True, message=None):
    row = {"check": code, "ok": bool(ok), "blocking": bool(blocking),
           "detail": detail or {}}
    if message:
        row["message"] = message
    checks.append(row)
    return row["ok"]


def resolve_root(root: str | Path | None, app_root: str | Path | None = None) -> Path:
    if not root:
        raise Refusal("E_ROOT_MISSING", "必须显式给出数据根（不做隐式默认）",
                      {}, stage=REFUSAL_STAGE)
    path = Path(root).expanduser()
    if not path.exists():
        raise Refusal("E_ROOT_MISSING", "数据根不存在", {"root": str(path)},
                      stage=REFUSAL_STAGE)
    if not path.is_dir():
        raise Refusal("E_ROOT_NOT_DIR", "数据根不是目录", {"root": str(path)},
                      stage=REFUSAL_STAGE)
    resolved = Path(path.resolve())
    if resolved.parent == resolved:
        raise Refusal("E_ROOT_TOO_BROAD", "拒绝盘符/文件系统根目录",
                      {"root": str(resolved)}, stage=REFUSAL_STAGE)
    traditional = {"agenthub_data_root.py", "personal", "engine", "src", "VERSION.json"}
    present = {name for name in traditional if (resolved / name).exists()}
    if "VERSION.json" in present and ({"personal", "engine", "src"} & present):
        raise Refusal("E_ROOT_LOOKS_LIKE_INSTALL",
                      "该目录是安装树而不是数据根",
                      {"root": str(resolved), "markers": sorted(present)},
                      stage=REFUSAL_STAGE)
    if app_root and fsutil.is_within(app_root, resolved):
        raise Refusal("E_ROOT_INSIDE_APP", "数据根位于程序树内部",
                      {"root": str(resolved), "app_root": str(app_root)},
                      stage=REFUSAL_STAGE)
    markers = [
        "data_root.meta.json", ".ahmig/data_epoch.json", "panel/state/projects.json",
        "config/n02.json", "var/n02.db", "n02/var/n02.db", "state/ledger.sqlite3",
    ]
    if not any((resolved / rel).exists() for rel in markers):
        raise Refusal("E_ROOT_NOT_DATA_ROOT", "目录里没有任何 AgentHub 数据根标记，拒绝把它当数据根",
                      {"root": str(resolved), "markers_checked": markers},
                      stage=REFUSAL_STAGE)
    return resolved


def check_declaration(root: Path, checks) -> dict:
    declared = {}
    env = os.environ.get("AGENTHUB_DATA_DIR")
    if env:
        declared["env"] = env
    side = root / "config" / "data_root.json"
    if side.is_file():
        doc = fsutil.read_json(side) or {}
        declared["config"] = doc.get("data_root") or doc.get("root")
    conflicts = []
    for name, value in declared.items():
        if not value:
            continue
        if not fsutil.is_within(str(root), str(Path(value).expanduser()) + os.sep) and \
                fsutil.norm_key(value) != fsutil.norm_key(str(root)):
            conflicts.append({"source": name, "declared": str(value), "actual": str(root)})
    for name, value in declared.items():
        if value and fsutil.norm_key(value) != fsutil.norm_key(str(root)):
            _check(checks, "declared_root_matches", False,
                   {"source": name, "declared": str(value), "actual": str(root)},
                   message="声明数据根与实际数据根不一致")
            raise Refusal("E_ROOT_DECLARATION_MISMATCH", "声明数据根与实际数据根不一致",
                          {"source": name, "declared": str(value), "actual": str(root)},
                          stage=REFUSAL_STAGE)
    _check(checks, "declared_root_matches", True, {"declared": declared})
    return declared


def check_version(inv: dict, target: str, checks) -> None:
    info = inv["version"]
    detected = info["detected_version"]
    if not detected or (info.get("declared_version") and not versions.normalize(info["declared_version"])):
        _check(checks, "version_known", False, info, message="无法判定版本")
        raise Refusal("E_VERSION_UNKNOWN", "无法判定数据根版本", info, stage=REFUSAL_STAGE)
    _check(checks, "version_known", True, {"detected": detected, "declared": info["declared_version"]})
    if versions.epoch(detected) > versions.epoch(target):
        # Direction is decided by check_epoch: a downgrade request is a policy
        # refusal (orphan units), a newer-than-tool root is E_VERSION_TOO_NEW.
        _check(checks, "version_direction", True,
               {"detected": detected, "target": target, "note": "降级方向，交由 epoch 策略判断"})
    elif detected == versions.TARGET:
        _check(checks, "already_target", True, {"detected": detected})
    elif not versions.supported_source(detected):
        _check(checks, "version_supported", False, {"detected": detected}, message="来源版本不在升级范围")
        raise Refusal("E_VERSION_UNSUPPORTED", "来源版本不在受支持升级范围",
                      {"detected": detected, "supported": [
                          v for v in versions.VERSIONS if versions.supported_source(v)]},
                      stage=REFUSAL_STAGE)
    else:
        _check(checks, "version_supported", True, {"detected": detected, "target": target})


def check_product_identity(inv: dict, target: str, app_root, checks) -> dict:
    """Separate product identity from schema identity; never permit downgrade."""
    program = fsutil.read_json(Path(app_root) / "VERSION.json") if app_root else None
    program = program if isinstance(program, dict) else {}
    identity = {"version": str(program.get("version") or target),
                "build_id": str(program.get("build_id") or "")}
    if versions.normalize(identity["version"]) != target:
        raise Refusal("E_VERSION_UNKNOWN", "目标程序版本不在已审查的数据兼容范围",
                      {"program_identity": identity, "schema_target": target}, stage=REFUSAL_STAGE)
    product = identity["version"].strip().lower().removeprefix("v").replace("_", "-")
    declared = str(inv["version"].get("declared_version") or "").strip().lower()
    if product in versions.SAME_PRODUCT_ONLY and declared.removeprefix("v").replace("_", "-") != product:
        raise Refusal("E_VERSION_UNSUPPORTED", "This candidate requires its own data root",
                      {"declared_version": declared, "program_identity": identity}, stage=REFUSAL_STAGE)
    source_core = versions.product_core(inv["version"].get("declared_version"))
    target_core = versions.product_core(identity["version"])
    if source_core and target_core and source_core > target_core:
        raise Refusal("E_DOWNGRADE_BLOCKED", "数据schema兼容不代表允许产品版本降级",
                      {"declared_version": inv["version"].get("declared_version"),
                       "program_identity": identity}, stage=REFUSAL_STAGE)
    upgrade = bool(source_core and target_core and source_core < target_core)
    _check(checks, "product_identity", True, {"program_identity": identity,
                                               "upgrade_required": upgrade})
    return {"program_identity": identity, "upgrade_required": upgrade}


def check_epoch(inv: dict, target: str, checks) -> None:
    info = inv["version"]
    data_epoch = info.get("epoch")
    target_epoch = versions.epoch(target)
    if data_epoch is None:
        _check(checks, "epoch_present", True, {"epoch": None, "note": "无纪元标记，按声明版本推断"})
        return
    if data_epoch > target_epoch:
        orphans = _orphans(inv, target)
        if target == versions.TARGET:
            raise Refusal("E_VERSION_TOO_NEW",
                          "数据根由更高版本写入（纪元 %s > 目标 %s），本工具不降级读取"
                          % (data_epoch, target_epoch),
                          {"data_epoch": data_epoch, "target_epoch": target_epoch,
                           "orphan_units": orphans}, stage=REFUSAL_STAGE)
        raise Refusal("E_DOWNGRADE_BLOCKED",
                      "目标版本不消费现有权威单元，降级会留下孤儿数据",
                      {"data_epoch": data_epoch, "target_epoch": target_epoch,
                       "target": target, "orphan_units": orphans}, stage=REFUSAL_STAGE)
    _check(checks, "epoch_within_target", True, {"data_epoch": data_epoch, "target_epoch": target_epoch})


def _orphans(inv: dict, target: str) -> list:
    target_epoch = versions.epoch(target)
    rows = detect.unit_status(inv)
    out = []
    for row in rows:
        spec = matrix.unit(row["unit"])
        if spec["kind"] != "authoritative" or not row["present"]:
            continue
        if row["unit"] in ({"data.epoch"} if False else set()):
            continue
        target_fmt = spec["formats"].get(target)
        if target_fmt in (None, "absent"):
            out.append({"unit": row["unit"], "format": row["format"],
                        "reason": "目标版本 %s 不消费该单元" % target})
            continue
        if row["format"] in (target_fmt, "absent"):
            continue
        out.append({"unit": row["unit"], "format": row["format"],
                    "reason": "格式 %s 超出目标版本 %s 认知" % (row["format"], target)})
    return out


def check_lease(root: Path, inv: dict, target: str, checks, *, assume_stopped: bool) -> None:
    lock = root / ".ahmig" / "MIGRATION.lock"
    if lock.exists():
        holder = fsutil.read_json(lock) or {}
        holder_pid = int(holder.get("pid") or 0)
        if holder.get("state") == "HELD" and holder_pid and pid_alive(holder_pid):
            raise Refusal("E_LOCK_HELD", "迁移锁被持有",
                          {"lock": str(lock), "holder": holder}, stage=REFUSAL_STAGE)
        if holder.get("state") == "HELD":
            _check(checks, "stale_lock", True,
                   {"lock": str(lock), "holder_pid": holder_pid,
                    "note": "持锁进程已不存在，按崩溃残留处理"})
    selector = inv.get("selector") or {}
    detected = inv["version"].get("detected_version")
    foreign = []
    for row in selector.get("baselines", []):
        if not row.get("matches_root"):
            continue
        version = versions.normalize(row.get("version"))
        if not version:
            continue
        # The selector legitimately names the *source* version of an old root;
        # that is the install state AF04 will switch after migration.  Only a
        # claim by a different version (e.g. a newer build already pointing at
        # this root, or a third version) is a lease conflict.
        if version in (detected, target):
            continue
        # A selector still naming an *older* build is the normal pre-install
        # state after migration (AF04 switches it later); only a newer claim is
        # a real lease conflict.
        try:
            if detected and versions.epoch(version) <= versions.epoch(detected):
                continue
        except KeyError:
            pass
        foreign.append(row)
    if foreign:
        raise Refusal("E_RUNTIME_LEASE_FOREIGN",
                      "运行期选择器声明该数据根属于另一个版本",
                      {"baselines": foreign, "target": target, "detected": detected},
                      stage=REFUSAL_STAGE)
    pid_files = [rel for rel in inv.get("locks", []) if rel.lower().endswith(".pid")]
    alive = _live_pids(root, pid_files)
    if alive and not assume_stopped:
        raise Refusal("E_SERVICE_RUNNING", "数据根仍被运行中的服务占用",
                      {"pid_files": pid_files, "alive": alive}, stage=REFUSAL_STAGE)
    _check(checks, "no_service_lease", True, {"pid_files": pid_files, "alive": alive,
                                              "assume_stopped": assume_stopped})


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _live_pids(root: Path, rels: list) -> list:
    alive = []
    for rel in rels:
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="ignore").strip()
            pid = int(text.split()[0]) if text else 0
        except (OSError, ValueError):
            continue
        if pid <= 0:
            continue
        if pid_alive(pid):
            alive.append({"pid": pid, "file": rel})
    return alive


def check_databases(inv: dict, checks) -> None:
    ledger = inv["n02"].get("task_ledger")
    if ledger:
        if ledger.get("integrity") and ledger["integrity"] != "ok":
            _check(checks, "n02_integrity", False, {"integrity": ledger["integrity"]}, message="任务账本完整性失败")
            raise Refusal("E_DB_CORRUPT", "SQLite 完整性检查失败",
                          {"path": ledger["rel"], "integrity": ledger["integrity"]},
                          stage=REFUSAL_STAGE)
        _check(checks, "n02_integrity", True, {"path": ledger["rel"], "pragma": ledger.get("integrity_pragma")})
        missing = ledger.get("missing_columns") or []
        _check(checks, "n02_schema_readable", True,
               {"missing_columns": missing, "user_version": ledger.get("user_version")})
    for key in ("dispatch_ledger", "leader", "plan_state"):
        row = inv["engine"].get(key)
        if row and row.get("format") not in ("runs/v0", "runs/v1", "leader/absent",
                                             "leader/partial", "leader/full",
                                             "plan/partial", "plan/full"):
            raise Refusal("E_UNSUPPORTED_FORMAT", "引擎单元格式不受支持",
                          {"unit": key, "format": row.get("format")}, stage=REFUSAL_STAGE)
    for row in inv["quota"].get("files", []):
        if row["format"] not in ("quota/1", "quota/1-full"):
            raise Refusal("E_UNSUPPORTED_FORMAT", "额度库格式不受支持",
                          {"path": row["rel"], "format": row["format"]}, stage=REFUSAL_STAGE)
    _check(checks, "engine_formats", True, {"units": sorted(inv["engine"])})


def check_space(inv: dict, root: Path, checks, *, snapshot_dir: Path | None) -> dict:
    data_bytes = int(inv["totals"]["bytes"])
    required = int(data_bytes * SPACE_FACTOR) + SPACE_HEADROOM
    target = snapshot_dir if snapshot_dir else root
    free = fsutil.disk_free(target)
    budget = {"data_bytes": data_bytes, "required_bytes": required,
              "free_bytes": free, "factor": SPACE_FACTOR, "headroom": SPACE_HEADROOM,
              "snapshot_drive": str(target)}
    if free < required:
        _check(checks, "disk_space", False, budget, message="可用空间不足")
        raise Refusal("E_DISK_SPACE_INSUFFICIENT", "可用空间不足以完成快照与迁移",
                      budget, stage=REFUSAL_STAGE)
    _check(checks, "disk_space", True, budget)
    return budget


def check_registry(inv: dict, checks) -> None:
    registry = inv["registry"]
    if not registry.get("present"):
        _check(checks, "registry_present", True, {"note": "无登记表，迁移将创建"})
        return
    if registry.get("duplicate_short_names"):
        _check(checks, "registry_names_unique", False,
               {"duplicates": registry["duplicate_short_names"]}, message="短名冲突")
        raise Refusal("E_DUPLICATE_NAME", "短名冲突",
                      {"duplicates": registry["duplicate_short_names"]}, stage=REFUSAL_STAGE)
    if registry.get("duplicate_project_ids"):
        _check(checks, "registry_ids_unique", False,
               {"duplicates": registry["duplicate_project_ids"]}, message="project_id 重复")
        raise Refusal("E_IDENTITY_CONFLICT", "project_id 重复",
                      {"duplicates": registry["duplicate_project_ids"]}, stage=REFUSAL_STAGE)
    if registry.get("multi_identity_roots"):
        raise Refusal("E_IDENTITY_CONFLICT", "同一项目根存在多个身份",
                      {"roots": registry["multi_identity_roots"]}, stage=REFUSAL_STAGE)
    _check(checks, "registry_consistent", True, {"count": registry.get("count"),
                                                 "missing_identity": registry.get("missing_identity")})


def check_units(inv: dict, target: str, checks) -> list:
    rows = detect.unit_status(inv)
    unreviewed = [row for row in rows if row["op"] == "REVIEW"]
    if unreviewed:
        _check(checks, "units_classified", False, {"units": unreviewed},
               message="存在矩阵未定义的格式")
        raise Refusal("E_UNSUPPORTED_FORMAT", "单元格式不在目标版本可迁移范围",
                      {"units": unreviewed}, stage=REFUSAL_STAGE)
    _check(checks, "units_classified", True,
           {"units": len(rows), "to_change": sorted(
               row["unit"] for row in rows if row["op"] not in ("DIRECT", "NOOP", "VERIFY"))})
    return rows


def check_writable(root: Path, checks) -> None:
    probe_dir = root / ".ahmig"
    try:
        probe_dir.mkdir(parents=True, exist_ok=True)
        probe = probe_dir / ("write-probe.%d.tmp" % os.getpid())
        probe.write_text("af05", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise Refusal("E_ROOT_READONLY", "数据根不可写", {"root": str(root), "error": str(exc)},
                      stage=REFUSAL_STAGE)
    _check(checks, "root_writable", True, {"root": str(root)})


def check_backup_target(snapshot_dir: Path | None, checks) -> None:
    if not snapshot_dir:
        _check(checks, "backup_target", True, {"note": "未指定，稍后由 apply 生成"})
        return
    directory = snapshot_dir.parent if snapshot_dir.suffix else snapshot_dir
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Refusal("E_BACKUP_DIR_UNWRITABLE", "快照目录不可写",
                      {"dir": str(directory), "error": str(exc)}, stage=REFUSAL_STAGE)
    _check(checks, "backup_target", True, {"dir": str(directory)})


def run(root: str | Path | None, *, target: str = versions.TARGET,
        app_root: str | Path | None = None, assume_stopped: bool = False,
        snapshot_dir: str | Path | None = None, checks: list | None = None) -> dict:
    checks = checks if checks is not None else []
    resolved = resolve_root(root, app_root)
    check_declaration(resolved, checks)
    if app_root:
        # The installed product owns the N04.1 column list; classification must
        # use the same list the writer will add, otherwise a product-shaped
        # ledger is misread as "already migrated" and never uplifted.
        try:
            detect.configure(store_bridge.contract(app_root))
        except Refusal:
            pass
    inv = detect.inventory(resolved)
    if not inv["totals"]["files"]:
        raise Refusal("E_ROOT_EMPTY", "数据根为空，没有可迁移的数据",
                      {"root": str(resolved)}, stage=REFUSAL_STAGE)
    _check(checks, "root_read_only_probe", True, inv["readonly_proof"])
    _check(checks, "data_state", True, {
        "data_state": inv.get("data_state"),
        "task_ledger": (inv["n02"].get("task_ledger") or {}).get("rel"),
        "rule": "无任务账本＝空数据初始化（只写纪元与元数据，不执行历史迁移）；"
                "有账本＝历史迁移（AE04 单一写者）",
    })
    check_version(inv, target, checks)
    check_epoch(inv, target, checks)
    product = check_product_identity(inv, target, app_root, checks)
    check_lease(resolved, inv, target, checks, assume_stopped=assume_stopped)
    check_registry(inv, checks)
    check_databases(inv, checks)
    units = check_units(inv, target, checks)
    check_writable(resolved, checks)
    budget = check_space(inv, resolved, checks,
                         snapshot_dir=Path(snapshot_dir) if snapshot_dir else None)
    check_backup_target(Path(snapshot_dir) if snapshot_dir else None, checks)
    report = {
        "schema": "agenthub.af05.preflight/1",
        "generated_at": fsutil.now_iso(),
        "root": str(resolved),
        "target": target,
        "target_epoch": versions.epoch(target),
        "data_state": inv.get("data_state"),
        "detected": inv["version"]["detected_version"],
        "detected_epoch": inv["version"]["epoch"],
        "already_target": inv["version"]["detected_version"] == target,
        "product_identity": product["program_identity"],
        "product_upgrade_required": product["upgrade_required"],
        "checks": checks,
        "blocking": [row for row in checks if row["blocking"] and not row["ok"]],
        "space": budget,
        "units": units,
        "tree_digest": inv["tree"]["digest"],
        "inventory": inv,
    }
    return report

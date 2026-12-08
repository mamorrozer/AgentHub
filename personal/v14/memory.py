"""AgentHub V1.4 · 项目记忆（TASK41 集成位）。

记忆是**项目级**的，落在项目自己的 `.agenthub_personal/memory/` 里，跟着项目走，
不写进全局配置文件，也不复制别的项目的内容。记录类型：

  goal / constraint / decision / lesson / error / artifact / import / note

上游接管：TASK41 成果打进发行包自己的 ``upstream/memory``（可用
``AGENTHUB_MEMORY_DIR`` 覆盖），若存在 ``v14_memory.py``
并暴露 ``remember(record, project)`` / ``recall(query, project, limit)``，则写入时同步
镜像到上游存储；上游不可用时只写本地 JSONL。任何上游异常都不会阻塞主流程。
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from personal.v14 import DEFAULT_UPSTREAM_ROOT

SCHEMA = "agenthub.v14.memory/1"
STATE_NAME = ".agenthub_personal"
KINDS = ("goal", "constraint", "decision", "lesson", "error", "artifact", "import", "note")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def memory_dir(project) -> Path:
    return Path(project).resolve() / STATE_NAME / "memory"


def records_path(project) -> Path:
    return memory_dir(project) / "records.jsonl"


def _read_records(project) -> list[dict]:
    path = records_path(project)
    if not path.is_file():
        return []
    items = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            doc = json.loads(line)
            if isinstance(doc, dict):
                items.append(doc)
        except ValueError:
            continue
    return items


# --------------------------------------------------------------------------
# 上游探测
# --------------------------------------------------------------------------
def upstream_dir() -> Path:
    env = os.environ.get("AGENTHUB_MEMORY_DIR", "").strip().strip('"')
    if env:
        return Path(env)
    return Path(DEFAULT_UPSTREAM_ROOT) / "memory"


_upstream_cache: dict[str, object] = {}
_upstream_lock = threading.Lock()


def _load_upstream(project=None):
    """按上游目录缓存模块对象；**不缓存任何项目实例**。

    记忆实例（ProjectMemory / MemoryHook）永远按项目重新打开，
    这里缓存的只是无状态的入口模块，避免每个进程重复 import。
    """
    root = upstream_dir()
    key = str(root)
    with _upstream_lock:
        if key in _upstream_cache:
            return _upstream_cache[key]
        module = None
        for name in ("v14_memory.py", "memory.py"):
            entry = root / name
            if entry.is_file():
                try:
                    spec = importlib.util.spec_from_file_location(
                        "agenthub_v14_upstream_memory_%s" % abs(hash(key)), str(entry))
                    if spec and spec.loader:
                        module = importlib.util.module_from_spec(spec)
                        spec.loader.exec_module(module)
                        if not (callable(getattr(module, "remember", None))
                                or callable(getattr(module, "recall", None))):
                            module = None
                except Exception:  # noqa: BLE001
                    module = None
                break
        _upstream_cache[key] = module
        return module


def upstream_probe() -> dict:
    root = upstream_dir()
    module = _load_upstream()
    status = "UPSTREAM_PENDING"
    detail = "未检测到 TASK41 成果，使用项目内 JSONL 记忆"
    if root.is_dir() and root.iterdir():
        status = "UPSTREAM_PRESENT_NO_ENTRY" if module is None else "UPSTREAM_IN_USE"
        detail = ("记忆目录存在但没有 v14_memory.py 入口" if module is None
                  else "已接管 %s" % root)
    return {"component": "memory", "task": "TASK41", "dir": str(root),
            "exists": root.is_dir(), "status": status, "detail": detail,
            "local_store": ".agenthub_personal/memory/records.jsonl"}


# --------------------------------------------------------------------------
# 写（跨进程串行化；并行 Worker 一律经主线统一写入）
# --------------------------------------------------------------------------
def _try_create_lock(lock: Path) -> int | None:
    """Create an exclusive lock, retrying Windows' disappearing-lock race.

    Windows can report PermissionError for O_EXCL while another owner has the
    lock open. That owner may release and unlink it before the following
    ``exists`` check, so retry a missing-path error briefly before treating it
    as an unrelated access failure.
    """
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    last_error = None
    for _ in range(3):
        try:
            return os.open(str(lock), flags)
        except FileExistsError:
            return None
        except PermissionError as exc:
            if lock.exists():
                return None
            last_error = exc
            time.sleep(0.01)
    if last_error is not None:
        raise last_error
    return None


@contextlib.contextmanager
def _locked(project: Path):
    """项目级写锁：同一项目的多进程/多线程写入不会互相覆盖。

    锁文件在项目记忆目录内，只保护 `records.jsonl` 的读-改-写；
    超过 15 秒的陈旧锁会被清掉，避免进程崩溃后永久阻塞。
    """
    head = memory_dir(project)
    head.mkdir(parents=True, exist_ok=True)
    lock = head / "records.lock"
    fd = None
    deadline = time.time() + float(os.environ.get("AGENTHUB_MEMORY_LOCK_TIMEOUT", "10"))
    while True:
        fd = _try_create_lock(lock)
        if fd is not None:
            os.write(fd, ("%d %s" % (os.getpid(), _now())).encode("utf-8"))
            break
        try:
            if time.time() - lock.stat().st_mtime > 15:
                lock.unlink(missing_ok=True)
                continue
        except OSError:
            pass
        if time.time() >= deadline:
            # 退化继续写：宁可牺牲串行化，也不让主流程死等。
            break
        time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                lock.unlink()
            except OSError:
                pass


def remember(project, kind: str, text: str, meta: dict | None = None,
             source: str = "v14") -> dict:
    text = str(text or "").strip()
    if not text:
        raise ValueError("记忆内容不能为空")
    kind = str(kind or "note").strip().lower()
    if kind not in KINDS:
        kind = "note"
    project = Path(project).resolve()
    digest = _sha("%s|%s" % (kind, text))
    with _locked(project):
        items = _read_records(project)
        for item in items:
            if item.get("digest") == digest:
                item["hits"] = int(item.get("hits") or 1) + 1
                item["last_at"] = _now()
                _rewrite(project, items)
                return {"record": item, "deduplicated": True}
        head = memory_dir(project)
        head.mkdir(parents=True, exist_ok=True)
        record = {
            "id": "MEM-%s" % digest[:10],
            "kind": kind,
            "text": text[:4000],
            "digest": digest,
            "meta": meta or {},
            "source": source,
            "at": _now(),
            "last_at": _now(),
            "hits": 1,
        }
        with records_path(project).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    _mirror(project, record)
    return {"record": record, "deduplicated": False}


def remember_many(project, records) -> dict:
    """批量写入（同一次加锁），供并行 Worker 汇总后由主线一次性落盘。"""
    project = Path(project).resolve()
    accepted, skipped = [], 0
    with _locked(project):
        items = _read_records(project)
        known = {i.get("digest") for i in items}
        head = memory_dir(project)
        head.mkdir(parents=True, exist_ok=True)
        with records_path(project).open("a", encoding="utf-8") as fh:
            for raw in records or []:
                text = str((raw or {}).get("text") or "").strip()
                if not text:
                    skipped += 1
                    continue
                kind = str((raw or {}).get("kind") or "note").strip().lower()
                if kind not in KINDS:
                    kind = "note"
                digest = _sha("%s|%s" % (kind, text))
                if digest in known:
                    skipped += 1
                    continue
                known.add(digest)
                record = {
                    "id": "MEM-%s" % digest[:10],
                    "kind": kind,
                    "text": text[:4000],
                    "digest": digest,
                    "meta": dict((raw or {}).get("meta") or {}),
                    "source": str((raw or {}).get("source") or "v14-batch"),
                    "at": _now(),
                    "last_at": _now(),
                    "hits": 1,
                }
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                accepted.append(record)
    for record in accepted:
        _mirror(project, record)
    return {"written": len(accepted), "skipped": skipped, "records": accepted}


def _rewrite(project, items: list[dict]) -> None:
    path = records_path(project)
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _mirror(project, record: dict) -> None:
    module = _load_upstream()
    if module is None:
        return
    fn = getattr(module, "remember", None)
    if not callable(fn):
        return
    try:
        fn(dict(record), str(project))
    except Exception:  # noqa: BLE001 - 上游失败不影响本地记忆
        pass


# --------------------------------------------------------------------------
# 读
# --------------------------------------------------------------------------
def _tokens(text: str) -> set[str]:
    text = str(text or "").lower()
    words = set(re.findall(r"[a-z0-9_]{2,}", text))
    for ch in re.findall(r"[\u4e00-\u9fff]", text):
        words.add(ch)
    return words


def recall(project, query: str = "", kinds=None, limit: int = 20) -> dict:
    items = _read_records(Path(project).resolve())
    if kinds:
        allowed = {str(k).lower() for k in kinds}
        items = [i for i in items if str(i.get("kind")) in allowed]
    needle = str(query or "").strip()
    if needle:
        q_tokens = _tokens(needle)
        scored = []
        for item in items:
            hay = (item.get("text") or "") + " " + json.dumps(item.get("meta") or {}, ensure_ascii=False)
            score = 0.0
            if needle in hay:
                score += 3.0
            overlap = len(q_tokens & _tokens(hay))
            score += overlap / max(len(q_tokens), 1)
            if score > 0:
                scored.append((score, item.get("last_at") or item.get("at") or "", item))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        items = [i for _, _, i in scored]
    else:
        items = sorted(items, key=lambda i: str(i.get("last_at") or i.get("at") or ""), reverse=True)
    items = items[:max(1, int(limit or 20))]
    return {"schema": SCHEMA, "query": needle, "count": len(items), "records": items,
            "upstream": upstream_probe()}


def summary(project) -> dict:
    items = _read_records(Path(project).resolve())
    counts = {}
    for item in items:
        counts[item.get("kind")] = counts.get(item.get("kind"), 0) + 1
    latest = lambda kind: next((i for i in sorted(
        items, key=lambda x: str(x.get("last_at") or x.get("at") or ""), reverse=True)
        if i.get("kind") == kind), None)
    lessons = [i.get("text") for i in sorted(
        items, key=lambda x: str(x.get("last_at") or ""), reverse=True)
        if i.get("kind") in ("lesson", "error")][:5]
    return {
        "schema": SCHEMA,
        "count": len(items),
        "counts": counts,
        "goal": (latest("goal") or {}).get("text", ""),
        "constraints": [i.get("text") for i in items if i.get("kind") == "constraint"][-6:],
        "lessons": lessons,
        "last_at": (max((str(i.get("last_at") or i.get("at") or "") for i in items), default="")),
    }


def forget(project, record_id: str) -> dict:
    project = Path(project).resolve()
    with _locked(project):
        items = _read_records(project)
        kept = [i for i in items if i.get("id") != record_id]
        if len(kept) == len(items):
            return {"deleted": 0, "id": record_id}
        _rewrite(project, kept)
    return {"deleted": 1, "id": record_id}


# --------------------------------------------------------------------------
# 项目级 MemoryHook（每个项目一个实例；不存在跨项目共享单例）
# --------------------------------------------------------------------------
class MemoryHook:
    """一个项目一个实例。构造时绑定项目根目录，之后所有读写都只作用于本项目。

    并行 Worker 只产出"待写记忆条目"，由主线调用 :meth:`flush` 一次性加锁写入，
    因此不会出现后写覆盖先写，也不会让 Worker 直接持有写权限。
    """

    def __init__(self, project, goal: str = ""):
        self.project = Path(project).resolve()
        self.goal = str(goal or "")
        self._pending: list[dict] = []

    # ---- 写 ---------------------------------------------------------------
    def remember(self, kind: str, text: str, meta: dict | None = None,
                 source: str = "v14") -> dict:
        return remember(self.project, kind, text, meta=meta, source=source)

    def enqueue(self, kind: str, text: str, meta: dict | None = None,
                source: str = "v14-worker") -> dict:
        item = {"kind": kind, "text": str(text or ""), "meta": meta or {}, "source": source}
        if item["text"].strip():
            self._pending.append(item)
        return {"queued": len(self._pending)}

    def flush(self) -> dict:
        """主线统一落盘：一次加锁写入全部待写条目。"""
        if not self._pending:
            return {"written": 0, "skipped": 0}
        batch, self._pending = self._pending, []
        return remember_many(self.project, batch)

    # ---- 读 ---------------------------------------------------------------
    def recall(self, query: str = "", kinds=None, limit: int = 20) -> dict:
        return recall(self.project, query, kinds=kinds, limit=limit)

    def summary(self) -> dict:
        return summary(self.project)

    def prompt_block(self, query: str = "", limit: int = 6) -> str:
        return context_block(self.project, query=query, limit=limit)


_HOOKS: dict[str, MemoryHook] = {}
_HOOKS_LOCK = threading.Lock()


def hook_for(project, goal: str = "") -> MemoryHook:
    """按项目根目录返回独立实例；不同项目永远不会拿到同一个对象。"""
    key = str(Path(project).resolve()).lower()
    with _HOOKS_LOCK:
        hook = _HOOKS.get(key)
        if hook is None:
            hook = MemoryHook(project, goal=goal)
            _HOOKS[key] = hook
        elif goal and not hook.goal:
            hook.goal = goal
        return hook


def context_block(project, query: str = "", limit: int = 6,
                  acceptance=None, constraints=None) -> str:
    """给 Worker 的记忆上下文：只放约束/决策/教训，不放整段历史。"""
    project = Path(project).resolve()
    if not (records_path(project)).is_file():
        return ""
    picked = []
    for kind in ("constraint", "decision", "lesson", "error"):
        res = recall(project, query, kinds=[kind], limit=limit)
        picked.extend(res.get("records") or [])
    if not picked:
        return ""
    seen, lines = set(), []
    for item in picked:
        text = str(item.get("text") or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        lines.append("- [%s] %s" % (item.get("kind"), text[:300]))
    head = "项目记忆（历史结论，仅供参考；与本次验收契约冲突时以验收契约为准）：\n"
    body = "\n".join(lines[:limit])
    extra = ""
    if constraints:
        extra = "\n本次约束：\n" + "\n".join("- " + str(c) for c in constraints)
    return head + body + extra

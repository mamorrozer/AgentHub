"""G01 — 跨进程持久化的额度状态层（仅标准库 sqlite3）。

额度语义（务必与调用方保持一致）：
* 额度单位是「模型调用次数」(model-call count)，不是 token 数量，
  也不是订阅账户余额 (subscription balance)。
* ``session_start`` 与 ``local_zero_model`` 不消耗额度，只写审计记录；
  五个 operation_kind 中只有 ``model_call`` 消耗额度。
* token 用量是上报的观测值 (reported observation)：未上报 = UNKNOWN（存 NULL），
  绝不能推断为 0；session_id / observed_model 与 token 分开存放，不混为一谈。
* 所有写操作均使用 ``BEGIN IMMEDIATE`` 显式事务；读操作使用独立连接。
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import sqlite3
import time

SCHEMA = "agenthub.g01.quota-state/1"

OPERATION_KINDS = (
    "local_zero_model",
    "model_call",
    "session_start",
    "token_report",
    "subscription_balance",
)

_RESERVATION_STATES = ("RESERVED", "COMMITTED", "RELEASED", "RECONCILED_RELEASED")
ZERO_TOKEN_NON_BILLABLE_REASONS = frozenset({
    "UNAUTHENTICATED",
    "ACCOUNT_ELIGIBILITY_DENIED",
    "MODEL_INVALID",
    "INPUT_INVALID",
    "PREFLIGHT_FAILED",
    "QUOTA_EXHAUSTED",
})
_QUOTA_SOURCES = ("none", "approval", "bucket")
_CIRCUIT_STATES = ("CLOSED", "OPEN", "HALF_OPEN")
_USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")

_KINDS_SQL = ", ".join("'%s'" % k for k in OPERATION_KINDS)
_STATES_SQL = ", ".join("'%s'" % s for s in _RESERVATION_STATES)
_SOURCES_SQL = ", ".join("'%s'" % s for s in _QUOTA_SOURCES)
_CIRCUITS_SQL = ", ".join("'%s'" % s for s in _CIRCUIT_STATES)

_DDL = (
    """CREATE TABLE IF NOT EXISTS quota_buckets (
        client  TEXT NOT NULL,
        role    TEXT NOT NULL,
        "limit" INTEGER NOT NULL CHECK ("limit" >= -1),
        reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
        spent    INTEGER NOT NULL DEFAULT 0 CHECK (spent >= 0),
        PRIMARY KEY (client, role)
    )""",
    """CREATE TABLE IF NOT EXISTS approvals (
        approval_id   TEXT PRIMARY KEY,
        client        TEXT NOT NULL,
        model         TEXT NOT NULL,
        tier          TEXT NOT NULL,
        attempts      INTEGER NOT NULL CHECK (attempts >= 0),
        attempts_left INTEGER NOT NULL CHECK (attempts_left >= 0),
        project       TEXT,
        entrypoint    TEXT,
        tier_confirmed INTEGER NOT NULL CHECK (tier_confirmed IN (0, 1)),
        expires_at    REAL,
        created_at    REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS reservations (
        reservation_id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_key    TEXT NOT NULL UNIQUE,
        client         TEXT NOT NULL,
        role           TEXT NOT NULL,
        entrypoint     TEXT,
        project        TEXT,
        operation_kind TEXT NOT NULL CHECK (operation_kind IN (%s)),
        model          TEXT,
        tier           TEXT,
        approval_id    TEXT,
        consumes_quota INTEGER NOT NULL CHECK (consumes_quota IN (0, 1)),
        quota_source   TEXT NOT NULL CHECK (quota_source IN (%s)),
        state          TEXT NOT NULL CHECK (state IN (%s)),
        created_at     REAL NOT NULL,
        updated_at     REAL NOT NULL,
        release_reason TEXT,
        session_id     TEXT,
        observed_model TEXT
    )""" % (_KINDS_SQL, _SOURCES_SQL, _STATES_SQL),
    """CREATE TABLE IF NOT EXISTS usage_records (
        reservation_id     INTEGER PRIMARY KEY,
        input_tokens       INTEGER,
        output_tokens      INTEGER,
        cache_read_tokens  INTEGER,
        cache_write_tokens INTEGER,
        extra_json         TEXT,
        session_id         TEXT,
        observed_model     TEXT,
        usage_status       TEXT NOT NULL DEFAULT 'UNKNOWN'
                           CHECK (usage_status IN ('UNKNOWN', 'REPORTED')),
        reported_at        REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS audit (
        audit_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        ts             REAL NOT NULL,
        action         TEXT NOT NULL,
        operation_kind TEXT CHECK (operation_kind IN (%s)),
        request_key    TEXT,
        reservation_id INTEGER,
        client         TEXT,
        role           TEXT,
        detail         TEXT
    )""" % _KINDS_SQL,
    """CREATE TABLE IF NOT EXISTS policy_state (
        key    TEXT PRIMARY KEY,
        value  TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS circuits (
        client          TEXT NOT NULL,
        failure_class   TEXT NOT NULL,
        state           TEXT NOT NULL CHECK (state IN (%s)),
        failures        INTEGER NOT NULL DEFAULT 0 CHECK (failures >= 0),
        opened_at       REAL,
        reset_at        REAL,
        probe_in_flight INTEGER NOT NULL DEFAULT 0 CHECK (probe_in_flight IN (0, 1)),
        updated_at      REAL NOT NULL,
        PRIMARY KEY (client, failure_class)
    )""" % _CIRCUITS_SQL,
    "CREATE INDEX IF NOT EXISTS idx_reservations_state_created "
    "ON reservations (state, created_at)",
    """CREATE TABLE IF NOT EXISTS reservation_lifecycle (
        reservation_id INTEGER PRIMARY KEY,
        phase TEXT NOT NULL,
        outcome TEXT,
        evidence TEXT,
        updated_at REAL NOT NULL
    )""",
)


class QuotaState:
    """额度 = 模型调用次数；token/订阅余额不在此扣减；未上报 token = UNKNOWN。"""

    def __init__(self, db_path, *, clock=None):
        self.db_path = pathlib.Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock if clock is not None else time.time
        self._init_db()
        # 保持一个空闲连接，使 WAL 的 -wal/-shm 文件始终存在。Windows 上若所有
        # 连接都关闭，两个并发首次写入会竞争创建 -shm，其中一个会被 SQLite
        # 误报为 "attempt to write a readonly database"。空闲连接不占用写锁。
        self._keeper = self._connect()

    # ------------------------------------------------------------------ lifecycle
    def close(self):
        """Close the idle keeper connection (Windows file-lock friendly)."""
        keeper = getattr(self, "_keeper", None)
        if keeper is not None:
            keeper.close()
            self._keeper = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    # ------------------------------------------------------------------ infra
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _init_db(self):
        # Windows/WAL 下两个进程同时首次打开库时，SQLite 会把创建 -shm 的竞争
        # 误报为 "attempt to write a readonly database"。与 _transaction 一样，
        # 只重试「开事务」这一步，绝不重放事务体。
        for attempt in range(50):
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                conn.close()
                if "readonly" not in str(exc).lower() or attempt == 49:
                    raise
                time.sleep(0.01)
        with contextlib.closing(conn):
            try:
                for statement in _DDL:
                    conn.execute(statement)
                # 兼容早期版本已建好的库（usage_status 后补）。
                columns = {r["name"] for r in conn.execute(
                    "PRAGMA table_info(usage_records)")}
                if "usage_status" not in columns:
                    conn.execute(
                        "ALTER TABLE usage_records ADD COLUMN usage_status "
                        "TEXT NOT NULL DEFAULT 'UNKNOWN'")
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    @contextlib.contextmanager
    def _transaction(self):
        """写事务；调用方显式 rollback 后 return 亦可（随后 commit 为空操作）。"""
        conn = None
        for attempt in range(50):
            candidate = self._connect()
            try:
                candidate.execute("BEGIN IMMEDIATE")
                conn = candidate
                break
            except sqlite3.OperationalError as exc:
                candidate.close()
                # Windows/WAL 下并发建 -shm 的瞬时误报；仅重试开事务这一步，
                # 绝不重试事务体，避免重复扣减。
                if "readonly" not in str(exc).lower() or attempt == 49:
                    raise
                time.sleep(0.01)
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextlib.contextmanager
    def _read(self):
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            yield conn
        finally:
            conn.rollback()
            conn.close()

    @staticmethod
    def _audit(conn, action, *, operation_kind=None, request_key=None,
               reservation_id=None, client=None, role=None, detail=None, now):
        conn.execute(
            "INSERT INTO audit (ts, action, operation_kind, request_key, "
            "reservation_id, client, role, detail) VALUES (?,?,?,?,?,?,?,?)",
            (now, action, operation_kind, request_key, reservation_id, client, role,
             json.dumps(detail, sort_keys=True) if detail is not None else None),
        )

    @staticmethod
    def _split_usage(usage):
        """未出现的字段保持 None（UNKNOWN），绝不填 0。"""
        values = {name: None for name in _USAGE_FIELDS}
        extra = {}
        if usage:
            for key, value in usage.items():
                if key in values:
                    values[key] = value
                else:
                    extra[key] = value
        return values, (json.dumps(extra, sort_keys=True) if extra else None)

    # ------------------------------------------------------------------- seeds
    def set_policy_version(self, version) -> bool:
        """Store the budget-policy version; return True when it changed."""
        version = str(version)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT value FROM policy_state WHERE key='budget_policy_version'"
            ).fetchone()
            changed = row is None or row["value"] != version
            conn.execute(
                "INSERT INTO policy_state (key, value) VALUES ('budget_policy_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (version,))
        return changed

    def seed_budget(self, client, role, limit, *, force=False):
        """Seed a bucket; ``force`` applies a tightened policy to an old bucket."""
        limit = int(limit)
        if limit < -1:
            raise ValueError("limit must be >= -1")
        if limit == -1 and str(client).strip().lower() != "local":
            raise ValueError("unlimited budget (limit=-1) is only allowed for local clients")
        with self._transaction() as conn:
            if force:
                # C-005: a policy tightening must reach an already-seeded db.
                conn.execute(
                    'INSERT INTO quota_buckets (client, role, "limit", reserved, spent) '
                    "VALUES (?,?,?,0,0) ON CONFLICT(client, role) DO UPDATE SET "
                    '"limit"=excluded."limit"', (client, role, limit))
                cur = conn.execute("SELECT changes()")
                created = bool(cur.fetchone()[0])
            else:
                cur = conn.execute(
                    'INSERT OR IGNORE INTO quota_buckets (client, role, "limit", reserved, spent) '
                    "VALUES (?,?,?,0,0)", (client, role, limit))
                created = cur.rowcount == 1
        return {"ok": True, "client": client, "role": role, "limit": limit,
                "created": created}

    def seed_approval(self, approval_id, *, client, model, tier, attempts=1,
                      project=None, entrypoint=None, tier_confirmed=False,
                      expires_at=None):
        attempts = int(attempts)
        if attempts < 0:
            raise ValueError("attempts must be >= 0")
        confirmed = 1 if tier_confirmed is True else 0
        now = self.clock()
        with self._transaction() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO approvals (approval_id, client, model, tier, "
                "attempts, attempts_left, project, entrypoint, tier_confirmed, "
                "expires_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (approval_id, client, model, tier, attempts, attempts, project,
                 entrypoint, confirmed, expires_at, now))
            created = cur.rowcount == 1
        return {"ok": True, "approval_id": approval_id, "created": created,
                "attempts": attempts, "tier_confirmed": bool(confirmed)}

    # ------------------------------------------------------------------ budget
    def budget(self, client, role):
        """Read the persisted bucket limit; owner grants survive restarts."""
        with self._read() as conn:
            row = conn.execute(
                'SELECT "limit", reserved, spent FROM quota_buckets '
                "WHERE client=? AND role=?", (client, role)).fetchone()
        if row is None:
            return None
        return {"limit": int(row["limit"]), "reserved": int(row["reserved"]),
                "spent": int(row["spent"])}

    # ----------------------------------------------------------------- reserve
    def reserve(self, *, client, role, entrypoint, project, operation_kind,
                request_key, model=None, tier=None, approval_id=None):
        now = self.clock()
        with self._transaction() as conn:
            if operation_kind not in OPERATION_KINDS:
                conn.rollback()
                return {"ok": False, "code": "BAD_OPERATION_KIND"}
            if conn.execute("SELECT 1 FROM reservations WHERE request_key=?",
                            (request_key,)).fetchone():
                conn.rollback()
                return {"ok": False, "code": "DUPLICATE_REQUEST"}

            consumes = operation_kind == "model_call"
            remaining = None

            if consumes and approval_id is not None:
                row = conn.execute(
                    "SELECT client, model, tier, tier_confirmed, attempts_left, "
                    "project, entrypoint, expires_at FROM approvals "
                    "WHERE approval_id=?", (approval_id,)).fetchone()
                if row is None:
                    conn.rollback()
                    return {"ok": False, "code": "APPROVAL_SCOPE_MISMATCH"}
                if (row["client"] != client or row["model"] != model
                        or row["tier"] != tier or row["project"] != project
                        or row["entrypoint"] != entrypoint):
                    conn.rollback()
                    return {"ok": False, "code": "APPROVAL_SCOPE_MISMATCH"}
                expires_at = row["expires_at"]
                if expires_at is not None:
                    try:
                        from datetime import datetime, timezone
                        try:
                            expiry = float(expires_at)
                        except (TypeError, ValueError):
                            expiry_dt = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
                            if expiry_dt.tzinfo is None:
                                expiry_dt = expiry_dt.replace(tzinfo=timezone.utc)
                            expiry = expiry_dt.timestamp()
                        if self.clock() >= expiry:
                            conn.rollback()
                            return {"ok": False, "code": "APPROVAL_EXPIRED"}
                    except (TypeError, ValueError, OverflowError):
                        conn.rollback()
                        return {"ok": False, "code": "APPROVAL_EXPIRED"}
                if (row["tier_confirmed"] != 1
                        or row["attempts_left"] <= 0 or row["tier"] != tier):
                    conn.rollback()
                    return {"ok": False,
                            "code": "APPROVAL_CONSUMED_OR_TIER_MISMATCH"}
                cur = conn.execute(
                    "UPDATE approvals SET attempts_left = attempts_left - 1 "
                    "WHERE approval_id=? AND tier_confirmed=1 AND attempts_left>0 "
                    "AND tier=?", (approval_id, tier))
                if cur.rowcount != 1:
                    conn.rollback()
                    return {"ok": False,
                            "code": "APPROVAL_CONSUMED_OR_TIER_MISMATCH"}
                source = "approval"
                remaining = int(conn.execute(
                    "SELECT attempts_left FROM approvals WHERE approval_id=?",
                    (approval_id,)).fetchone()["attempts_left"])
            elif consumes:
                cur = conn.execute(
                    'UPDATE quota_buckets SET reserved = reserved + 1 '
                    'WHERE client=? AND role=? AND ("limit" = -1 '
                    'OR reserved + spent < "limit")', (client, role))
                if cur.rowcount != 1:
                    conn.rollback()
                    return {"ok": False, "code": "BUDGET_EXHAUSTED"}
                source = "bucket"
                bucket = conn.execute(
                    'SELECT "limit", reserved, spent FROM quota_buckets '
                    "WHERE client=? AND role=?", (client, role)).fetchone()
                if bucket["limit"] != -1:
                    remaining = int(bucket["limit"] - bucket["reserved"] - bucket["spent"])
            else:
                source = "none"

            cur = conn.execute(
                "INSERT INTO reservations (request_key, client, role, entrypoint, "
                "project, operation_kind, model, tier, approval_id, consumes_quota, "
                "quota_source, state, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,'RESERVED',?,?)",
                (request_key, client, role, entrypoint, project, operation_kind,
                 model, tier, approval_id, 1 if consumes else 0, source, now, now))
            reservation_id = int(cur.lastrowid)
            self._audit(
                conn, "RESERVED", operation_kind=operation_kind,
                request_key=request_key, reservation_id=reservation_id,
                client=client, role=role,
                detail={"consumes_quota": consumes, "quota_source": source,
                        "model": model, "tier": tier, "approval_id": approval_id,
                        "remaining": remaining}, now=now)
        return {"ok": True, "reservation_id": reservation_id,
                "consumes_quota": consumes, "approval_id": approval_id,
                "remaining": remaining}

    # ------------------------------------------------------------------ inspect
    def reservation_state(self, reservation_id):
        """Read the durable accounting + launch lifecycle view of one reservation."""
        with self._read() as conn:
            row = conn.execute(
                "SELECT state, quota_source, release_reason, client, role, "
                "operation_kind, request_key FROM reservations WHERE reservation_id=?",
                (int(reservation_id),)).fetchone()
            if row is None:
                return None
            lifecycle = conn.execute(
                "SELECT phase, outcome, evidence FROM reservation_lifecycle "
                "WHERE reservation_id=?", (int(reservation_id),)).fetchone()
            started = conn.execute(
                "SELECT 1 FROM audit WHERE reservation_id=? AND action='STARTED'",
                (int(reservation_id),)).fetchone() is not None
        return {
            "reservation_id": int(reservation_id),
            "state": row["state"],
            "quota_source": row["quota_source"],
            "release_reason": row["release_reason"],
            "client": row["client"],
            "role": row["role"],
            "operation_kind": row["operation_kind"],
            "request_key": row["request_key"],
            "phase": lifecycle["phase"] if lifecycle else None,
            "outcome": lifecycle["outcome"] if lifecycle else None,
            "evidence": lifecycle["evidence"] if lifecycle else None,
            "started_audit": bool(started),
        }

    # ------------------------------------------------------------------ commit
    @staticmethod
    def _settle_bucket(conn, row, *, spent):
        cur = conn.execute(
            "UPDATE quota_buckets SET reserved=reserved-1, spent=spent+? "
            "WHERE client=? AND role=? AND reserved>0",
            (int(spent), row["client"], row["role"]))
        if cur.rowcount != 1:
            raise RuntimeError("INCONSISTENT_RESERVATION_COUNTER")

    def commit(self, reservation_id, *, usage=None, session_id=None,
               observed_model=None):
        now = self.clock()
        reservation_id = int(reservation_id)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT state, quota_source, client, role, operation_kind, "
                "request_key FROM reservations WHERE reservation_id=?",
                (reservation_id,)).fetchone()
            if row is None:
                conn.rollback()
                return {"ok": False, "code": "NOT_FOUND", "action": "consume",
                        "billable": None}
            if row["state"] == "COMMITTED":
                conn.rollback()
                return {"ok": True, "reservation_id": reservation_id,
                        "state": "COMMITTED", "action": "consume",
                        "billable": True, "already_settled": True}
            if row["state"] != "RESERVED":
                conn.rollback()
                return {"ok": False, "code": "RESERVATION_RELEASED",
                        "action": "consume", "billable": None}

            if row["quota_source"] == "bucket":
                self._settle_bucket(conn, row, spent=True)
            values, extra = self._split_usage(usage)
            # 未上报 token = UNKNOWN，不是 0；一旦上报则记为 REPORTED。
            usage_status = "REPORTED" if usage is not None else "UNKNOWN"
            conn.execute(
                "INSERT OR REPLACE INTO usage_records (reservation_id, input_tokens, "
                "output_tokens, cache_read_tokens, cache_write_tokens, extra_json, "
                "session_id, observed_model, usage_status, reported_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (reservation_id, values["input_tokens"], values["output_tokens"],
                 values["cache_read_tokens"], values["cache_write_tokens"], extra,
                 session_id, observed_model, usage_status, now))
            conn.execute(
                "UPDATE reservations SET state='COMMITTED', updated_at=?, "
                "session_id=?, observed_model=? WHERE reservation_id=?",
                (now, session_id, observed_model, reservation_id))
            conn.execute(
                "INSERT INTO reservation_lifecycle (reservation_id,phase,outcome,updated_at) "
                "VALUES (?,'SETTLED','consumed',?) ON CONFLICT(reservation_id) DO UPDATE SET "
                "phase='SETTLED',outcome='consumed',updated_at=excluded.updated_at",
                (reservation_id, now))
            self._audit(
                conn, "COMMITTED", operation_kind=row["operation_kind"],
                request_key=row["request_key"], reservation_id=reservation_id,
                client=row["client"], role=row["role"],
                detail={"usage_status": usage_status,
                        "session_id": session_id, "observed_model": observed_model},
                now=now)
        return {"ok": True, "reservation_id": reservation_id, "state": "COMMITTED",
                "action": "consume", "billable": True}

    def release_zero_token_failure(self, reservation_id, *, reason, evidence):
        """Release a reservation for a 0-token pre-inference failure (e.g. UNAUTHENTICATED).

        This is an explicit billing decision, not an inference from a missing
        usage report: the caller must name a pre-inference rejection reason and
        supply evidence.  It is valid after STARTED because a provider can
        reject authentication before any inference is billed.
        """
        reason_code = str(reason or "").strip().upper()
        if reason_code not in ZERO_TOKEN_NON_BILLABLE_REASONS:
            return {"ok": False, "code": "INVALID_ZERO_TOKEN_REASON",
                    "action": "release_zero_token", "billable": None}
        ev = str(evidence or "").strip()
        if not ev:
            return {"ok": False, "code": "EVIDENCE_REQUIRED",
                    "action": "release_zero_token", "billable": None}
        now = self.clock()
        reservation_id = int(reservation_id)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT state, quota_source, client, role, operation_kind, "
                "request_key FROM reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if row is None:
                return {"ok": False, "code": "NOT_FOUND",
                        "action": "release_zero_token", "billable": None}
            state = row["state"]
            if state in ("RELEASED", "RECONCILED_RELEASED"):
                return {"ok": True, "reservation_id": reservation_id, "state": state,
                        "action": "release_zero_token", "billable": False,
                        "already_settled": True}
            if state == "COMMITTED":
                return {"ok": False, "code": "ALREADY_COMMITTED",
                        "action": "release_zero_token", "billable": True}
            lifecycle = conn.execute(
                "SELECT phase FROM reservation_lifecycle WHERE reservation_id=?",
                (reservation_id,)).fetchone()
            phase = lifecycle["phase"] if lifecycle else None
            if row["quota_source"] == "bucket":
                self._settle_bucket(conn, row, spent=False)
            conn.execute(
                "UPDATE reservations SET state='RELEASED', updated_at=?, "
                "release_reason=? WHERE reservation_id=?",
                (now, reason_code, reservation_id),
            )
            conn.execute(
                "INSERT INTO reservation_lifecycle "
                "(reservation_id,phase,outcome,evidence,updated_at) VALUES (?,'SETTLED','zero_token_preflight_failed',?,?) "
                "ON CONFLICT(reservation_id) DO UPDATE SET phase='SETTLED', "
                "outcome='zero_token_preflight_failed',evidence=excluded.evidence,updated_at=excluded.updated_at",
                (reservation_id, ev, now),
            )
            self._audit(
                conn,
                "RELEASED_ZERO_TOKEN_FAILURE",
                operation_kind=row["operation_kind"],
                request_key=row["request_key"],
                reservation_id=reservation_id,
                client=row["client"],
                role=row["role"],
                detail={"reason": reason_code, "evidence": ev,
                        "lifecycle_phase": phase, "billable": False},
                now=now,
            )
        return {"ok": True, "reservation_id": reservation_id, "state": "RELEASED",
                "action": "release_zero_token", "billable": False}

    def _release_not_started_locked(self, conn, reservation_id, *, reason_code, ev, now):
        """Shared body of release_not_started/resolve; caller owns the transaction."""
        reservation_id = int(reservation_id)
        row = conn.execute(
            "SELECT state, quota_source, client, role, operation_kind, "
            "request_key FROM reservations WHERE reservation_id=?",
            (reservation_id,)).fetchone()
        if row is None:
            return {"ok": False, "code": "NOT_FOUND",
                    "action": "release_not_started", "billable": None}
        if row["state"] in ("RELEASED", "RECONCILED_RELEASED"):
            return {"ok": True, "reservation_id": reservation_id,
                    "state": row["state"], "action": "release_not_started",
                    "billable": False, "already_settled": True}
        if row["state"] == "COMMITTED":
            return {"ok": False, "code": "ALREADY_COMMITTED",
                    "action": "release_not_started", "billable": True}
        if row["state"] != "RESERVED":
            return {"ok": False, "code": "CONFLICTING_SETTLEMENT",
                    "action": "release_not_started", "billable": None}
        lifecycle = conn.execute(
            "SELECT phase FROM reservation_lifecycle WHERE reservation_id=?",
            (reservation_id,)).fetchone()
        phase = lifecycle["phase"] if lifecycle else None
        started = conn.execute(
            "SELECT 1 FROM audit WHERE reservation_id=? AND action='STARTED'",
            (reservation_id,)).fetchone() is not None
        if started or phase == "STARTED":
            return {"ok": False, "code": "ALREADY_STARTED",
                    "action": "release_not_started", "billable": True,
                    "lifecycle_phase": phase}
        if phase not in (None, "LAUNCHING", "UNCERTAIN"):
            return {"ok": False, "code": "CONFLICTING_LIFECYCLE",
                    "action": "release_not_started", "billable": None,
                    "lifecycle_phase": phase}
        if row["quota_source"] == "bucket":
            self._settle_bucket(conn, row, spent=False)
        conn.execute(
            "UPDATE reservations SET state='RELEASED', updated_at=?, "
            "release_reason=? WHERE reservation_id=?",
            (now, "NOT_STARTED:" + reason_code, reservation_id))
        conn.execute(
            "INSERT INTO reservation_lifecycle "
            "(reservation_id,phase,outcome,evidence,updated_at) VALUES (?,'SETTLED','not_started_refused',?,?) "
            "ON CONFLICT(reservation_id) DO UPDATE SET phase='SETTLED', "
            "outcome='not_started_refused',evidence=excluded.evidence,updated_at=excluded.updated_at",
            (reservation_id, ev, now))
        self._audit(
            conn, "RELEASED_NOT_STARTED",
            operation_kind=row["operation_kind"],
            request_key=row["request_key"],
            reservation_id=reservation_id, client=row["client"],
            role=row["role"],
            detail={"reason": reason_code, "evidence": ev,
                    "lifecycle_phase": phase, "billable": False},
            now=now)
        return {"ok": True, "reservation_id": reservation_id, "state": "RELEASED",
                "action": "release_not_started", "billable": False}

    def release_not_started(self, reservation_id, *, reason, evidence):
        """Release a reservation only on positive proof that no process started.

        ``evidence`` is mandatory and must come from the execution layer
        (adapter start envelope / Host broker state), never from a missing
        STARTED audit.  A reservation whose lifecycle reached STARTED, or that
        has a STARTED audit row, can never be released here: the provider may
        have been billed even when the response or usage was lost.
        """
        reason_code = str(reason or "NOT_STARTED").strip().upper()
        ev = str(evidence or "").strip()
        if not ev:
            return {"ok": False, "code": "EVIDENCE_REQUIRED",
                    "action": "release_not_started", "billable": None}
        with self._transaction() as conn:
            return self._release_not_started_locked(
                conn, reservation_id, reason_code=reason_code, ev=ev, now=self.clock())

    def reconcile_uncertain_reservations(
        self,
        *,
        client=None,
        outcome="released",
        evidence="",
        stale_after_seconds=0,
        reservation_id=None,
        allow_launching=False,
    ):
        """Idempotently settle RESERVED reservations on explicit operator evidence.

        Default scope is unchanged: bulk reconciliation only touches lifecycle
        ``UNCERTAIN`` rows; a targeted decision may also touch a reservation
        that never entered the launch lifecycle.

        ``allow_launching=True`` is the repair path for an old reservation that
        is stuck in ``LAUNCHING`` because the previous code refused to settle it
        after an explicit start refusal.  It is only honoured for a targeted
        ``released`` decision, requires caller evidence, and still refuses a row
        that carries a STARTED audit: absence of that audit is never treated as
        proof of non-start by itself.
        """
        norm_outcome = str(outcome or "").strip().lower()
        if norm_outcome not in ("released", "consumed"):
            return {"ok": False, "code": "INVALID_OUTCOME"}
        ev = str(evidence or "").strip()
        if not ev:
            return {"ok": False, "code": "EVIDENCE_REQUIRED"}
        if allow_launching and (reservation_id is None or norm_outcome != "released"):
            return {"ok": False, "code": "TARGETED_RELEASE_REQUIRED"}
        now = self.clock()
        cutoff = now - float(stale_after_seconds) if float(stale_after_seconds or 0) > 0 else None
        settled_ids: list[int] = []
        skipped_started: list[int] = []
        skipped_phase: list[dict] = []
        with self._transaction() as conn:
            query = (
                "SELECT r.reservation_id, r.client, r.role, r.quota_source, "
                "r.operation_kind, r.request_key, r.created_at, "
                "l.phase AS lifecycle_phase, "
                "EXISTS(SELECT 1 FROM audit a WHERE a.reservation_id=r.reservation_id "
                "AND a.action='STARTED') AS started_audit "
                "FROM reservations r LEFT JOIN reservation_lifecycle l "
                "ON l.reservation_id=r.reservation_id WHERE r.state='RESERVED'")
            params: list[object] = []
            if client:
                query += " AND r.client=?"
                params.append(str(client))
            if reservation_id is not None:
                query += " AND r.reservation_id=?"
                params.append(int(reservation_id))
            if cutoff is not None:
                query += " AND r.created_at <= ?"
                params.append(cutoff)
            rows = conn.execute(query, tuple(params)).fetchall()
            for row in rows:
                rid = int(row["reservation_id"])
                phase = row["lifecycle_phase"]
                started = bool(row["started_audit"])
                if norm_outcome == "released" and started:
                    # A STARTED audit is positive evidence of a launch; a
                    # missing receipt is not evidence of the opposite.
                    skipped_started.append(rid)
                    continue
                if reservation_id is None:
                    # Bulk mode never guesses: only an explicit UNCERTAIN phase.
                    if phase != "UNCERTAIN":
                        continue
                else:
                    if phase is None:
                        pass
                    elif phase == "UNCERTAIN":
                        pass
                    elif phase == "LAUNCHING":
                        if not allow_launching:
                            skipped_phase.append({"reservation_id": rid, "phase": phase})
                            continue
                    elif phase == "STARTED":
                        skipped_phase.append({"reservation_id": rid, "phase": phase})
                        continue
                    else:
                        skipped_phase.append({"reservation_id": rid, "phase": phase})
                        continue
                if norm_outcome == "released":
                    if row["quota_source"] == "bucket":
                        self._settle_bucket(conn, row, spent=False)
                    reconciled_outcome = (
                        "reconciled_not_started" if phase in ("LAUNCHING", "UNCERTAIN")
                        else "reconciled_released")
                    conn.execute(
                        "UPDATE reservations SET state='RECONCILED_RELEASED', updated_at=?, "
                        "release_reason=? WHERE reservation_id=?",
                        (now, ev, rid),
                    )
                    conn.execute(
                        "INSERT INTO reservation_lifecycle "
                        "(reservation_id,phase,outcome,evidence,updated_at) VALUES (?,'SETTLED',?,?,?) "
                        "ON CONFLICT(reservation_id) DO UPDATE SET phase='SETTLED', "
                        "outcome=excluded.outcome,evidence=excluded.evidence,updated_at=excluded.updated_at",
                        (rid, reconciled_outcome, ev, now),
                    )
                    self._audit(
                        conn,
                        "RECONCILED_NOT_STARTED" if reconciled_outcome == "reconciled_not_started"
                        else "RECONCILED_RELEASED",
                        operation_kind=row["operation_kind"],
                        request_key=row["request_key"],
                        reservation_id=rid,
                        client=row["client"],
                        role=row["role"],
                        detail={"evidence": ev, "lifecycle_phase": phase,
                                "billable": False},
                        now=now,
                    )
                else:
                    if row["quota_source"] == "bucket":
                        self._settle_bucket(conn, row, spent=True)
                    conn.execute(
                        "INSERT OR IGNORE INTO usage_records "
                        "(reservation_id,usage_status,reported_at) VALUES (?,'UNKNOWN',?)",
                        (rid, now),
                    )
                    conn.execute(
                        "UPDATE reservations SET state='COMMITTED', updated_at=? WHERE reservation_id=?",
                        (now, rid),
                    )
                    conn.execute(
                        "INSERT INTO reservation_lifecycle "
                        "(reservation_id,phase,outcome,evidence,updated_at) VALUES (?,'SETTLED','reconciled_consumed',?,?) "
                        "ON CONFLICT(reservation_id) DO UPDATE SET phase='SETTLED', "
                        "outcome='reconciled_consumed',evidence=excluded.evidence,updated_at=excluded.updated_at",
                        (rid, ev, now),
                    )
                    self._audit(
                        conn,
                        "RECONCILED_CONSUMED",
                        operation_kind=row["operation_kind"],
                        request_key=row["request_key"],
                        reservation_id=rid,
                        client=row["client"],
                        role=row["role"],
                        detail={"evidence": ev, "lifecycle_phase": phase},
                        now=now,
                    )
                settled_ids.append(rid)
            rem_row = conn.execute(
                "SELECT COUNT(*) FROM reservations WHERE state='RESERVED'"
            ).fetchone()
            remaining_reserved = int(rem_row[0] or 0) if rem_row else 0
        return {
            "ok": True,
            "outcome": norm_outcome,
            "settled": len(settled_ids),
            "reservation_ids": settled_ids,
            "skipped_started": skipped_started,
            "skipped_phase": skipped_phase,
            "remaining_reserved": remaining_reserved,
        }

    # ------------------------------------------------------------------ release
    def release(self, reservation_id, reason):
        now = self.clock()
        reservation_id = int(reservation_id)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT state, quota_source, client, role, operation_kind, "
                "request_key FROM reservations WHERE reservation_id=?",
                (reservation_id,)).fetchone()
            if row is None:
                conn.rollback()
                return {"ok": False, "code": "NOT_FOUND", "action": "release",
                        "billable": None}
            lifecycle = conn.execute(
                "SELECT phase FROM reservation_lifecycle WHERE reservation_id=?",
                (reservation_id,)).fetchone()
            if lifecycle and lifecycle["phase"] in ("LAUNCHING", "STARTED", "UNCERTAIN"):
                conn.rollback()
                return {"ok": False, "code": "RECONCILE_REQUIRED",
                        "action": "release", "billable": None}
            state = row["state"]
            if state == "COMMITTED":
                conn.rollback()
                return {"ok": False, "code": "ALREADY_COMMITTED",
                        "action": "release", "billable": True}
            if state != "RESERVED":
                conn.rollback()
                return {"ok": True, "reservation_id": reservation_id,
                        "state": state, "action": "release", "billable": False,
                        "already_settled": True}
            if row["quota_source"] == "bucket":
                self._settle_bucket(conn, row, spent=False)
            conn.execute(
                "UPDATE reservations SET state='RELEASED', updated_at=?, "
                "release_reason=? WHERE reservation_id=?",
                (now, str(reason), reservation_id))
            self._audit(
                conn, "RELEASED", operation_kind=row["operation_kind"],
                request_key=row["request_key"], reservation_id=reservation_id,
                client=row["client"], role=row["role"],
                detail={"reason": reason}, now=now)
        return {"ok": True, "reservation_id": reservation_id, "state": "RELEASED",
                "action": "release", "billable": False}

    # ---------------------------------------------------------------- reconcile
    def stale_reservations(self, stale_after_seconds=600):
        """Read-only view of RESERVED rows older than the cutoff."""
        cutoff = self.clock() - float(stale_after_seconds)
        with self._read() as conn:
            rows = conn.execute(
                "SELECT reservation_id, client, role, entrypoint, request_key "
                "FROM reservations WHERE state='RESERVED' AND created_at < ?",
                (cutoff,)).fetchall()
        return [dict(row) for row in rows]

    def reconcile(self, stale_after_seconds=600, *, dry_run=False):
        """Age alone is not proof that a model request never started."""
        cutoff = self.clock() - float(stale_after_seconds)
        with self._read() as conn:
            counts = conn.execute(
                "SELECT SUM(CASE WHEN created_at < ? THEN 1 ELSE 0 END), COUNT(*) "
                "FROM reservations WHERE state='RESERVED'", (cutoff,)).fetchone()
        return {"released": 0, "kept": int(counts[1] or 0),
                "stale": int(counts[0] or 0), "dry_run": bool(dry_run)}

    def _launch_phase(self, reservation_id, target):
        now = self.clock()
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT state FROM reservations WHERE reservation_id=?",
                (int(reservation_id),)).fetchone()
            if not row or row["state"] != "RESERVED":
                return {"ok": False, "code": "NOT_RESERVED"}
            old = conn.execute(
                "SELECT phase FROM reservation_lifecycle WHERE reservation_id=?",
                (int(reservation_id),)).fetchone()
            phase = old["phase"] if old else "RESERVED"
            if phase == target:
                if target == "LAUNCHING":
                    return {"ok": False, "code": "DUPLICATE_LAUNCH", "phase": phase}
                return {"ok": True, "phase": phase}
            valid = {("RESERVED", "LAUNCHING"), ("LAUNCHING", "STARTED"),
                     ("LAUNCHING", "UNCERTAIN"), ("STARTED", "UNCERTAIN")}
            if (phase, target) not in valid:
                return {"ok": False, "code": "INVALID_TRANSITION", "phase": phase}
            conn.execute(
                "INSERT INTO reservation_lifecycle (reservation_id,phase,updated_at) "
                "VALUES (?,?,?) ON CONFLICT(reservation_id) DO UPDATE SET "
                "phase=excluded.phase,updated_at=excluded.updated_at",
                (int(reservation_id), target, now))
            self._audit(conn, target, reservation_id=int(reservation_id),
                        detail={"previous": phase}, now=now)
        return {"ok": True, "phase": target}

    def begin_launch(self, reservation_id):
        return self._launch_phase(reservation_id, "LAUNCHING")

    def confirm_started(self, reservation_id):
        return self._launch_phase(reservation_id, "STARTED")

    def uncertain(self, reservation_id):
        return self._launch_phase(reservation_id, "UNCERTAIN")

    def resolve(self, reservation_id, outcome, *, evidence):
        """Settle one reservation atomically with required evidence.

        ``not_started`` is the explicit-refusal path and carries the same
        STARTED guard as :meth:`release_not_started`.  ``consumed`` records the
        opposite decision: a model call may have been billed, so the bucket is
        spent even when the usage report is UNKNOWN.
        """
        if outcome not in ("consumed", "not_started") or not isinstance(evidence, str) or not evidence.strip():
            return {"ok": False, "code": "EVIDENCE_REQUIRED"}
        now = self.clock()
        reservation_id = int(reservation_id)
        if outcome == "not_started":
            with self._transaction() as conn:
                return self._release_not_started_locked(
                    conn, reservation_id, reason_code="OPERATOR_NOT_STARTED",
                    ev=evidence.strip(), now=now)
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM reservations WHERE reservation_id=?",
                (reservation_id,)).fetchone()
            if row is None:
                return {"ok": False, "code": "NOT_FOUND",
                        "action": "consume", "billable": None}
            terminal = "COMMITTED"
            if row["state"] == terminal:
                return {"ok": True, "state": terminal, "action": "consume",
                        "billable": True, "already_settled": True}
            if row["state"] != "RESERVED":
                return {"ok": False, "code": "CONFLICTING_SETTLEMENT",
                        "action": "consume", "billable": None}
            if row["quota_source"] == "bucket":
                self._settle_bucket(conn, row, spent=True)
            conn.execute(
                "INSERT OR IGNORE INTO usage_records "
                "(reservation_id,usage_status,reported_at) VALUES (?,'UNKNOWN',?)",
                (reservation_id, now))
            conn.execute(
                "UPDATE reservations SET state=?,updated_at=?,release_reason=NULL "
                "WHERE reservation_id=?",
                (terminal, now, reservation_id))
            conn.execute(
                "INSERT INTO reservation_lifecycle "
                "(reservation_id,phase,outcome,evidence,updated_at) VALUES (?,'SETTLED',?,?,?) "
                "ON CONFLICT(reservation_id) DO UPDATE SET phase='SETTLED', "
                "outcome=excluded.outcome,evidence=excluded.evidence,updated_at=excluded.updated_at",
                (reservation_id, outcome, evidence, now))
            self._audit(conn, "RECONCILED_CONSUMED",
                        request_key=row["request_key"],
                        reservation_id=reservation_id, client=row["client"],
                        role=row["role"],
                        detail={"evidence": evidence, "billable": True}, now=now)
        return {"ok": True, "state": terminal, "action": "consume",
                "billable": True}

    # ------------------------------------------------------------------ circuit
    def circuit(self, client, failure_class):
        with self._read() as conn:
            row = conn.execute(
                "SELECT state, failures, opened_at, reset_at, probe_in_flight, "
                "updated_at FROM circuits WHERE client=? AND failure_class=?",
                (client, failure_class)).fetchone()
        state = row["state"] if row else "CLOSED"
        failures = int(row["failures"]) if row else 0
        return {
            "client": client,
            "failure_class": failure_class,
            "state": state,
            "failures": failures,
            "failures_in_window": failures,
            "opened_at": row["opened_at"] if row else None,
            "reset_at": row["reset_at"] if row else None,
            "probe_in_flight": bool(row["probe_in_flight"]) if row else False,
            "updated_at": row["updated_at"] if row else None,
        }

    def set_circuit(self, client, failure_class, *, state, failures=None,
                    opened_at=None, reset_at=None, probe_in_flight=False):
        if state not in _CIRCUIT_STATES:
            raise ValueError("invalid circuit state: %r" % (state,))
        if failures is None:
            failures = 0
        elif isinstance(failures, (list, tuple)):
            failures = len(failures)
        failures = int(failures)
        if failures < 0:
            raise ValueError("failures must be >= 0")
        now = self.clock()
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO circuits (client, failure_class, state, failures, "
                "opened_at, reset_at, probe_in_flight, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(client, failure_class) DO UPDATE SET "
                "state=excluded.state, failures=excluded.failures, "
                "opened_at=excluded.opened_at, reset_at=excluded.reset_at, "
                "probe_in_flight=excluded.probe_in_flight, "
                "updated_at=excluded.updated_at",
                (client, failure_class, state, failures, opened_at, reset_at,
                 1 if probe_in_flight else 0, now))
        return self.circuit(client, failure_class)

    # ----------------------------------------------------------------- snapshot
    def snapshot(self):
        with self._read() as conn:
            buckets = []
            for row in conn.execute(
                    'SELECT client, role, "limit", reserved, spent '
                    "FROM quota_buckets ORDER BY client, role"):
                limit = int(row["limit"])
                remaining = None if limit == -1 else int(
                    limit - row["reserved"] - row["spent"])
                buckets.append({"client": row["client"], "role": row["role"],
                                "limit": limit, "reserved": int(row["reserved"]),
                                "spent": int(row["spent"]), "remaining": remaining})

            approvals = []
            for row in conn.execute("SELECT * FROM approvals ORDER BY approval_id"):
                approvals.append({
                    "approval_id": row["approval_id"], "client": row["client"],
                    "model": row["model"], "tier": row["tier"],
                    "attempts": int(row["attempts"]),
                    "attempts_left": int(row["attempts_left"]),
                    "project": row["project"], "entrypoint": row["entrypoint"],
                    "tier_confirmed": bool(row["tier_confirmed"]),
                    "expires_at": row["expires_at"],
                    "created_at": row["created_at"],
                })

            reservations = []
            for row in conn.execute("SELECT * FROM reservations ORDER BY reservation_id"):
                item = dict(row)
                item["reservation_id"] = int(item["reservation_id"])
                item["consumes_quota"] = bool(item["consumes_quota"])
                reservations.append(item)

            usage = []
            for row in conn.execute("SELECT * FROM usage_records ORDER BY reservation_id"):
                extra = json.loads(row["extra_json"]) if row["extra_json"] else None
                usage.append({
                    "reservation_id": int(row["reservation_id"]),
                    "input_tokens": row["input_tokens"],
                    "output_tokens": row["output_tokens"],
                    "cache_read_tokens": row["cache_read_tokens"],
                    "cache_write_tokens": row["cache_write_tokens"],
                    "extra": extra,
                    "usage_status": row["usage_status"],
                    "session_id": row["session_id"],
                    "observed_model": row["observed_model"],
                    "reported_at": row["reported_at"],
                })

            circuits = []
            for row in conn.execute("SELECT * FROM circuits ORDER BY client, failure_class"):
                circuits.append({
                    "client": row["client"], "failure_class": row["failure_class"],
                    "state": row["state"], "failures": int(row["failures"]),
                    "opened_at": row["opened_at"], "reset_at": row["reset_at"],
                    "probe_in_flight": bool(row["probe_in_flight"]),
                    "updated_at": row["updated_at"],
                })

        return {"schema": SCHEMA, "buckets": buckets, "approvals": approvals,
                "reservations": reservations, "usage": usage, "circuits": circuits}

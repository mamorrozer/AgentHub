"""Cross-process routing history and admission for local workers.

Optional quota.json next to the database maps channel to observed_at and
expires_at (Unix seconds) and integer remaining attempts. Writers should
replace it atomically. A newer observation must already include earlier
charges. Expired, unreadable or regressing supplied observations fail closed.
Without an observation, concurrency and local cooldowns still apply.
"""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time
from uuid import uuid4


DELAYS = {"429": 900, "timeout": 90, "model_not_found": 86400,
          "auth": 1800, "invalid": 30, "missing": 3600}


class Schedule:
    def __init__(self, db: Path):
        self.db = Path(db)
        self.snapshot = self.db.with_name("quota.json")
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS cooldown(name PRIMARY KEY, until REAL);
                CREATE TABLE IF NOT EXISTS lean_attempt(
                    ticket TEXT PRIMARY KEY, channel TEXT, name TEXT, role TEXT,
                    started REAL, status TEXT, seconds REAL);
                CREATE INDEX IF NOT EXISTS lean_lookup ON lean_attempt(role,name,started);
                CREATE INDEX IF NOT EXISTS lean_active ON lean_attempt(channel,status,started);
                CREATE TABLE IF NOT EXISTS lean_native_lease(
                    ticket TEXT PRIMARY KEY, lane TEXT NOT NULL, until REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS lean_verdict(
                    ticket TEXT, step TEXT, passed INTEGER, PRIMARY KEY(ticket,step));
                CREATE TABLE IF NOT EXISTS lean_quota(
                    channel TEXT PRIMARY KEY, observed REAL, remaining INTEGER);
            """)

    def verdict(self, events, step, passed, targets):
        # A check is shared evidence, not proof of individual authorship.
        latest = {}
        for e in events:
            if e.get("ticket") and e["status"] == "ok":
                for path in e.get("paths", [e.get("path")]):
                    if path in targets:
                        latest[path] = e["ticket"]
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.executemany("INSERT OR IGNORE INTO lean_verdict VALUES (?,?,?)",
                             [(ticket,step,int(passed)) for ticket in latest.values()])

    def stats(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute("""
                SELECT name AS route,role,count(*) AS attempts,sum(status='ok') AS protocol_ok,
                       count(passed) AS checked_outputs,sum(passed) AS passed_outputs
                FROM lean_attempt LEFT JOIN
                (SELECT ticket,min(passed) AS passed FROM lean_verdict GROUP BY ticket) USING(ticket)
                WHERE started>? AND status IS NOT NULL GROUP BY name,role ORDER BY name,role
                """,(time.time()-86400,))]

    @staticmethod
    def _health(conn, role, name, cutoff):
        key = (role, name, cutoff)
        history = conn.execute("""
            SELECT CASE WHEN EXISTS
                (SELECT 1 FROM lean_verdict v WHERE v.ticket=a.ticket AND passed=0)
                THEN 'check_failed' ELSE status END
            FROM lean_attempt a WHERE role=? AND name=? AND started>?
            AND status NOT IN ('interrupted','refused')
            ORDER BY started DESC,rowid DESC LIMIT 32
        """, key).fetchall()
        # A burst of protocol-only replies must not evict tested work.
        # Each ticket gets one vote, including when several gates ran.
        checks = conn.execute("""
            SELECT (SELECT min(v.passed) FROM lean_verdict v WHERE v.ticket=a.ticket)
            FROM lean_attempt a WHERE role=? AND name=? AND started>? AND status='ok'
            AND EXISTS (SELECT 1 FROM lean_verdict v WHERE v.ticket=a.ticket)
            ORDER BY started DESC,rowid DESC LIMIT 32
        """, key).fetchall()
        wins, passed = history.count(("ok",)), checks.count((1,))
        reasons = []
        if len(history) >= 5 and wins * 3 <= len(history):
            reasons.append("attempts")
        if len(checks) >= 5 and passed * 3 <= len(checks):
            reasons.append("checks")
        return dict(attempts=len(history), ok_without_known_failure=wins,
                    checked=len(checks), passed=passed, degraded_by=reasons)

    def health(self):
        """Explain the same windows used for ranking without reserving a launch."""
        cutoff = time.time() - 86400
        with closing(sqlite3.connect(self.db)) as conn:
            # Longer-term checked outputs are observational and never alter routing.
            rows = conn.execute("""SELECT role,name,count(passed),sum(passed)
                FROM lean_attempt LEFT JOIN
                (SELECT ticket,min(passed) AS passed FROM lean_verdict GROUP BY ticket) USING(ticket)
                WHERE status IS NOT NULL AND (started>? OR passed IS NOT NULL)
                GROUP BY role,name ORDER BY role,name""", (cutoff,))
            return [dict(role=role,route=name,checked_lifetime=total,passed_lifetime=passed,
                         **self._health(conn,role,name,cutoff))
                    for role,name,total,passed in rows]

    def order(self, role, routes, *, priority=None):
        """Rank only within the caller's allowed routes, using recent per-role results."""
        cutoff = time.time() - 86400
        with closing(sqlite3.connect(self.db)) as conn:
            def score(route):
                row = self._health(conn, role, "/".join(route), cutoff)
                tier = priority(route, bool(row["degraded_by"])) if priority else ()
                quality = (1 + row["passed"]) / (2 + row["checked"]) if row["checked"] >= 5 else .5
                return tier, -quality, -(1 + row["ok_without_known_failure"]) / (2 + row["attempts"])
            return sorted(routes, key=score)

    def _debit(self, conn, channel, now):
        try:
            data = json.loads(self.snapshot.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        previous = conn.execute("SELECT observed,remaining FROM lean_quota WHERE channel=?",
                                (channel,)).fetchone()
        if channel not in data:
            return previous is None
        value = data[channel]
        if not isinstance(value, dict):
            return False
        start, end, remaining = (value.get(k) for k in ("observed_at", "expires_at", "remaining"))
        if not all(type(t) in (int, float) and 0 < t < 1e12 and math.isfinite(t) for t in (start, end)):
            return False
        if not start <= now < end or type(remaining) is not int or not 0 <= remaining < 2**63:
            return False
        if previous:
            if start < previous[0]:
                return False
            if start == previous[0]:
                remaining = min(previous[1], remaining)
        conn.execute("INSERT OR REPLACE INTO lean_quota VALUES (?,?,?)",
                     (channel, start, max(0, remaining - 1)))
        return remaining > 0

    def expire_design(self, ticket):
        """Only for disposable test design under the run lock. Preserve its quota debit."""
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("""UPDATE lean_attempt SET status='interrupted'
                         WHERE ticket=? AND role='plan' AND status IS NULL AND started<=?
                         AND ticket NOT IN (SELECT ticket FROM lean_native_lease)""",
                         (ticket, time.time()-180))
            return bool(conn.execute("""SELECT 1 FROM lean_attempt WHERE ticket=?
                                    AND role='plan' AND status='interrupted'""",(ticket,)).fetchone())

    def leased_lanes(self, channel):
        """Read-only preference. Admission still checks capacity and quota atomically."""
        with closing(sqlite3.connect(self.db)) as conn:
            rows = conn.execute("""SELECT lane FROM lean_attempt JOIN lean_native_lease
                USING(ticket) WHERE channel=? AND status IS NULL AND until>?""",
                                (channel,time.time()))
            return {row[0] for row in rows}

    def claim(self, channel, model, role, *, second_lane=False, native_timeout=None, lane=None):
        """Reserve before launch. Native leases survive a controller crash for the full
        timeout plus startup/cleanup margin. Expiry releases capacity, never a debit."""
        if native_timeout is not None or lane is not None:
            if (type(native_timeout) is not int or not 1 <= native_timeout <= 900
                    or not isinstance(lane,str) or not lane):
                raise ValueError("invalid native lease")
        name = channel + "/" + model
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            if conn.execute("SELECT 1 FROM cooldown WHERE name IN (?,?) AND until>?",
                            (name, channel + "/*", now)).fetchone():
                return None
            active = conn.execute("""SELECT lane FROM lean_attempt LEFT JOIN lean_native_lease
                USING(ticket) WHERE channel=? AND status IS NULL
                AND coalesce(until,started+180)>?""", (channel, now)).fetchall()
            capacity = 2 if channel == "cn" or (channel=="doubao" and second_lane) else 1
            if len(active) >= capacity or (lane and (lane,) in active) or not self._debit(conn, channel, now):
                return None
            ticket = uuid4().hex
            conn.execute("INSERT INTO lean_attempt VALUES (?,?,?,?,?,NULL,NULL)",
                         (ticket, channel, name, role, now))
            if lane:
                conn.execute("INSERT INTO lean_native_lease VALUES (?,?,?)",
                             (ticket,lane,now+max(180,native_timeout+60)))
            return ticket

    def confirm_return(self, event):
        """Reconcile a durable CLI success across a crash on either side of finish."""
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            ticket = (event["ticket"],)
            row = conn.execute("""SELECT name,role,status,lane FROM lean_attempt
                LEFT JOIN lean_native_lease USING(ticket) WHERE ticket=?""",ticket).fetchone()
            if not row or row[:2] != (event["route"],event["role"]) or row[2:] not in (
                    ("ok",None), (None,event["lane"])):
                raise RuntimeError("native return lease mismatch")
            if row[2] is None:
                conn.execute("UPDATE lean_attempt SET status='ok',seconds=? WHERE ticket=?",
                             (event["seconds"],*ticket))
                conn.execute("DELETE FROM lean_native_lease WHERE ticket=?",ticket)

    def finish(self, ticket, status, seconds):
        """Record a terminal result once. Never refund unknown provider charges."""
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT channel,name FROM lean_attempt WHERE ticket=? AND status IS NULL",
                               (ticket,)).fetchone()
            if not row:
                return False
            conn.execute("UPDATE lean_attempt SET status=?, seconds=? WHERE ticket=?",
                         (status, seconds, ticket))
            conn.execute("DELETE FROM lean_native_lease WHERE ticket=?", (ticket,))
            if status not in ("ok", "truncated", "refused"):
                channel, name = row
                if status == "auth" or (status == "429" and channel != "intl"):
                    name = channel + "/*"
                conn.execute("""INSERT INTO cooldown VALUES (?,?) ON CONFLICT(name)
                    DO UPDATE SET until=max(until,excluded.until)""",
                             (name, time.time() + DELAYS.get(status, 120)))
            return True

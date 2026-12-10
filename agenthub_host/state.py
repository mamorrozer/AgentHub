"""Durable at-most-once consumption. Restore/rollback needs an external anchor.

This journal stores public identifiers and digests only, never launch contents.
Deployment must restrict DB/directory write access to the dedicated Host.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3

from .protocol import canonical, digest


class StateError(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


TRANSITIONS = {
    'CONSUMED': {'RUNNING','NOT_STARTED','UNKNOWN'},
    'RUNNING': {'SUCCEEDED','FAILED','CANCELLED','TIMEOUT','UNKNOWN'},
    'UNKNOWN': set(), 'NOT_STARTED': set(), 'SUCCEEDED': set(),
    'FAILED': set(), 'CANCELLED': set(), 'TIMEOUT': set(),
}


class ReplayJournal:
    def __init__(self, path):
        self.path = Path(path)
        if not self.path.parent.is_dir():
            raise StateError('HOST_STATE_DIRECTORY_MISSING')
        with self._db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS launches (
                    launch_id TEXT PRIMARY KEY, grant_id TEXT UNIQUE NOT NULL,
                    nonce TEXT UNIQUE NOT NULL, request_sha256 TEXT NOT NULL,
                    service_instance TEXT NOT NULL, state TEXT NOT NULL,
                    fact_sha256 TEXT);
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY, payload TEXT NOT NULL,
                    previous_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL);
            ''')

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        try:
            yield db
        finally:
            db.close()

    def _audit(self, db):
        previous = '0'*64
        rows = {}
        count = 0
        try:
            for event in db.execute('SELECT * FROM events ORDER BY seq'):
                count += 1
                if event['seq'] != count or event['previous_sha256'] != previous:
                    return dict(valid=False, events=count, anchor=previous)
                payload = json.loads(event['payload'])
                actual = digest(dict(seq=count, payload=payload, previous_sha256=previous))
                if actual != event['event_sha256']:
                    return dict(valid=False, events=count, anchor=previous)
                rows[payload['launch_id']] = payload
                previous = actual
            stored = {r['launch_id']:dict(r) for r in db.execute('SELECT * FROM launches')}
            valid = stored == rows
        except (KeyError, ValueError, TypeError):
            valid = False
        return dict(valid=valid, events=count, anchor=previous)

    def audit(self):
        with self._db() as db:
            db.execute('BEGIN')
            try:
                return self._audit(db)
            finally:
                db.execute('ROLLBACK')

    @contextmanager
    def _transaction(self):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                if not self._audit(db)['valid']:
                    raise StateError('HOST_JOURNAL_INTEGRITY_FAILED')
                yield db
                db.execute('COMMIT')
            except Exception:
                db.execute('ROLLBACK')
                raise

    def _event(self, db, launch_id):
        row = dict(db.execute('SELECT * FROM launches WHERE launch_id=?', (launch_id,)).fetchone())
        last = db.execute('SELECT seq,event_sha256 FROM events ORDER BY seq DESC LIMIT 1').fetchone()
        seq, previous = (last['seq']+1,last['event_sha256']) if last else (1,'0'*64)
        event_hash = digest(dict(seq=seq,payload=row,previous_sha256=previous))
        db.execute('INSERT INTO events VALUES (?,?,?,?)',
                   (seq,canonical(row).decode('utf-8'),previous,event_hash))

    def consume(self, grant_id, nonce, request_sha256, launch_id, service_instance):
        try:
            with self._transaction() as db:
                db.execute('INSERT INTO launches VALUES (?,?,?,?,?,?,NULL)',
                           (launch_id,grant_id,nonce,request_sha256,service_instance,'CONSUMED'))
                self._event(db,launch_id)
        except sqlite3.IntegrityError:
            raise StateError('GRANT_REPLAYED') from None

    def get(self, launch_id):
        with self._db() as db:
            db.execute('BEGIN')
            try:
                if not self._audit(db)['valid']:
                    raise StateError('HOST_JOURNAL_INTEGRITY_FAILED')
                row = db.execute('SELECT * FROM launches WHERE launch_id=?',(launch_id,)).fetchone()
                if row is None:
                    raise StateError('LAUNCH_UNKNOWN')
                return dict(row)
            finally:
                db.execute('ROLLBACK')

    def transition(self, launch_id, state, *, fact_sha256=None):
        with self._transaction() as db:
            row = db.execute('SELECT * FROM launches WHERE launch_id=?',(launch_id,)).fetchone()
            if row is None or state not in TRANSITIONS.get(row['state'],set()):
                raise StateError('ILLEGAL_LIFECYCLE_TRANSITION')
            db.execute('UPDATE launches SET state=?,fact_sha256=COALESCE(?,fact_sha256) '
                       'WHERE launch_id=?',(state,fact_sha256,launch_id))
            self._event(db,launch_id)

    def recover(self, service_instance):
        affected = []
        with self._transaction() as db:
            for row in db.execute("SELECT launch_id FROM launches WHERE "
                                  "state IN ('CONSUMED','RUNNING') AND service_instance<>?",
                                  (service_instance,)).fetchall():
                launch_id = row['launch_id']
                db.execute("UPDATE launches SET state='UNKNOWN' WHERE launch_id=?",(launch_id,))
                self._event(db,launch_id)
                affected.append(launch_id)
        return affected

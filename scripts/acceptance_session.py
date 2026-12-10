"""Durable observation state. This module cannot grant task authorization."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path


def file_digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save_session(work: Path, state: dict) -> None:
    history = work / 'session-history'
    history.mkdir(exist_ok=True)
    payload = json.dumps(state, ensure_ascii=False, indent=2) + '\n'
    record = history / (uuid.uuid4().hex + '.json')
    record.write_text(payload, encoding='utf-8')
    temporary = work / ('session-' + uuid.uuid4().hex + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, work / 'session.json')


def load_session(work: Path, archive: Path) -> dict:
    state = json.loads((work / 'session.json').read_text(encoding='utf-8'))
    if state.get('schema') != 'agenthub.acceptance-session/1':
        raise ValueError('Unsupported acceptance session schema')
    if state.get('archive_sha256') != file_digest(archive):
        raise ValueError('Resume candidate does not match the frozen ZIP')
    for key in ('app', 'data_root'):
        target = Path(state[key]).resolve()
        if target == work.resolve() or not target.is_relative_to(work.resolve()):
            raise ValueError('Session path is outside this acceptance work directory')
    data = Path(state['data_root'])
    for name, expected in state['epochs'].items():
        if name not in {'authorization_epoch.json', 'data_epoch.json'}:
            raise ValueError('Invalid session epoch name')
        path = data / '.ahmig' / name
        if not path.is_file() or file_digest(path) != expected:
            raise ValueError('Session epoch changed or was revoked; fresh initialization and human approval required')
    return state


def write_launchers(work: Path, app: Path, archive: Path, data: Path, task_id: str) -> None:
    """Open the ordinary approval CLI; never include or transmit its answer."""
    import re
    if not re.fullmatch(r'[A-Za-z0-9_-]+', task_id):
        raise ValueError('Invalid task id for operator launcher')
    def quoted(path):
        value = str(path)
        if any(char in value for char in '\r\n"'):
            raise ValueError('Invalid launcher path')
        return '"' + value.replace('%', '%%') + '"'
    python = quoted(app / '.venv' / 'Scripts' / 'python.exe')
    resume = (python + ' -B -X utf8 scripts\\accept_candidate.py ' + quoted(archive)
              + ' --work ' + quoted(work) + ' --resume')
    prefix = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\nchcp 65001 >nul\r\n'
              + 'cd /d ' + quoted(app) + '\r\nif errorlevel 1 goto done\r\n'
              + 'for /f "tokens=1 delims==" %%V in (\'set AGENTHUB_ 2^>nul\') do set "%%V="\r\n'
              + 'for /f "tokens=1 delims==" %%V in (\'set L05_ 2^>nul\') do set "%%V="\r\n'
              + 'set "AGENTHUB_DATA_DIR='
              + str(data).replace('%', '%%') + '"\r\n')
    # Fresh, explicit source context; inherited test switches cannot enter TTY approval.
    prefix += ('set "PYTHONPATH="\r\nset "PYTHONHOME="\r\n'
               'set "AGENTHUB_APPROVAL_TEST="\r\nset "AGENTHUB_DATA_ROOT_MODE="\r\n'
               'set "AGENTHUB_TEST_DATA_ROOT="\r\n')
    for name, command in {
        'approve-task.cmd': 'call agenthub-admin.cmd task-approve ' + task_id + '\r\nif errorlevel 1 goto done\r\n' + resume,
        'resume-acceptance.cmd': resume,
    }.items():
        target = work / name
        target.write_bytes((prefix + command + '\r\n:done\r\nset "AH_LAUNCH_RC=%errorlevel%"\r\n'
                            'pause\r\nexit /b %AH_LAUNCH_RC%\r\n').encode('utf-8'))


@contextmanager
def session_lock(work: Path):
    """OS-owned lock releases on crash; never delete another runner's lock."""
    path = work / 'runner.lock'
    with path.open('a+b') as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('An acceptance runner is already running for this session') from None
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

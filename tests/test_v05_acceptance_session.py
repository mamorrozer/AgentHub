"""Synthetic session regressions; none of these tests approve a real task."""
import hashlib
import ast
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import accept_candidate as candidate
from run_acceptance_tests import acceptance_temp


class SessionTests(unittest.TestCase):
    def test_verified_success_clears_stale_pause_instructions(self):
        report = {"observed_task_state": "RECEIVED", "task_execution": "NOT_RUN",
                  "next_step": "approve", "executable": {"code": "APPROVAL_REQUIRED"},
                  "task_approval": "PASS", "real_providers": "NOT_RUN"}
        candidate._record_successful_task(report)
        self.assertEqual(report, {"observed_task_state": "SUCCEEDED",
                                 "task_execution": "PASS", "task_approval": "PASS",
                                 "real_providers": "NOT_RUN"})

    def test_approval_at_the_poll_deadline_remains_resumable(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            archive, data, row, calls, fake_run = self.prepared_session(work)
            approved = dict(row, state='APPROVED')
            def transition(command, **kwargs):
                if 'task-status' in command:
                    row['state'] = 'APPROVED'
                return fake_run(command, **kwargs)
            with patch.object(candidate, 'verify', return_value={}), \
                    patch.object(candidate.subprocess, 'run', side_effect=transition), \
                    patch.object(candidate, 'Panel') as panel:
                panel.return_value.json.side_effect = [{'task': dict(row)}, {'task': approved}]
                result = candidate.accept(archive, work, full_tests=False, port=None, resume=True)
            self.assertEqual(result['outcome'], 'READY_TO_RESUME')
            self.assertEqual(candidate.load_session(work, archive)['status'], 'WAITING_APPROVAL')
            self.assertFalse(any('task-run' in c for c in calls))

    @unittest.skipUnless(os.name == 'nt', 'Windows launcher contract')
    def test_launcher_binds_the_session_and_clears_other_install_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            app = work / 'app ! % & (isolated)'
            app.mkdir()
            data = work / 'data ! % & (isolated)'
            # This fake command cannot approve anything. It records only two
            # synthetic context variables and refuses before the resume command.
            (app / 'agenthub-admin.cmd').write_text(
                '@echo off\nset AGENTHUB_DATA_DIR\nset AGENTHUB_N02_CONFIG\nexit /b 1\n')
            candidate.write_launchers(work, app, work / 'synthetic.zip', data, 'SYNTHETIC')
            env = dict(os.environ, AGENTHUB_N02_CONFIG='SYNTHETIC_OTHER_INSTALL')
            result = subprocess.run(['cmd.exe', '/d', '/c', str(work / 'approve-task.cmd')],
                                    env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                    timeout=20)
            output = result.stdout.decode('utf-8', errors='replace')
            self.assertEqual(result.returncode, 1, output)
            self.assertIn('AGENTHUB_DATA_DIR=' + str(data), output)
            self.assertNotIn('SYNTHETIC_OTHER_INSTALL', output)
            self.assertNotIn('APPROVE SYNTHETIC', (work / 'approve-task.cmd').read_text())

    def prepared_session(self, work, state='RECEIVED'):
        archive = work / 'candidate.zip'
        archive.write_bytes(b'synthetic archive, verify() is mocked in orchestration test')
        app = work / '验收 安装' / 'candidate'
        app.mkdir(parents=True)
        data = work / '验收 数据'
        (data / '.ahmig').mkdir(parents=True)
        epochs = {}
        for name in ('authorization_epoch.json', 'data_epoch.json'):
            path = data / '.ahmig' / name
            path.write_text('{"synthetic":true}')
            epochs[name] = candidate.digest(path)
        version = {'source_digest': 'synthetic-source', 'build_id': 'synthetic-build'}
        (app / 'VERSION.json').write_text(json.dumps(version))
        candidate.save_session(work, {
            'schema': 'agenthub.acceptance-session/1', 'status': 'WAITING_APPROVAL',
            'archive_sha256': candidate.digest(archive), 'app': str(app), 'data_root': str(data),
            'task_id': 'SYNTHETIC', 'source_id': 'synthetic-source', 'port': 12345,
            'version': version, 'epochs': epochs,
            'report': {'checks': {}, 'task_approval': 'NOT_RUN', 'task_execution': 'NOT_RUN'},
        })
        row = {'state': state, 'task_id': 'SYNTHETIC', 'content_sha256': 'a' * 64,
               'template': 'A_quick_fix', 'expires_at': '2999-01-01T00:00:00Z'}
        calls = []
        def fake_run(command, **kwargs):
            self.assertNotIn('L05_DATA_DIR', kwargs['env'])
            self.assertNotIn('AGENTHUB_N02_CONFIG', kwargs['env'])
            calls.append(command)
            if 'task-show' in command:
                text = json.dumps({'task': row})
            elif 'task-status' in command:
                text = json.dumps({'task': row, 'executable': {'ok': False, 'code': 'APPROVAL_REQUIRED'}})
            elif '-c' in command:
                text = 'synthetic-source'
            else:
                text = ''
            kwargs['stdout'].write(text.encode())
            return type('Result', (), {'returncode': 0})()
        return archive, data, row, calls, fake_run

    def test_paused_resume_retains_task_epochs_and_each_original_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            archive, data, row, calls, fake_run = self.prepared_session(work)
            with patch.dict(os.environ, {'L05_DATA_DIR': 'SYNTHETIC_OTHER_INSTALL',
                                        'AGENTHUB_N02_CONFIG': 'SYNTHETIC_OTHER_CONFIG'}), \
                    patch.object(candidate, 'verify', return_value={'synthetic': True}), \
                    patch.object(candidate.subprocess, 'run', side_effect=fake_run), \
                    patch.object(candidate, 'Panel') as panel:
                panel.return_value.json.return_value = {'task': row}
                for _ in range(2):
                    result = candidate.accept(archive, work, full_tests=False, port=None, resume=True)
                    self.assertEqual(result['outcome'], 'WAITING_APPROVAL')
            self.assertTrue((data / '.ahmig' / 'authorization_epoch.json').is_file())
            self.assertFalse((data / '.ahmig' / 'ROLLBACK_STATE.json').exists())
            self.assertEqual(len(list((work / 'runs').glob('*/acceptance.json'))), 2)
            commands = [str(c) for c in calls]
            self.assertFalse(any('install.cmd' in c or 'wizard.cmd' in c or 'backup_restore' in c for c in commands))
            self.assertEqual(candidate.load_session(work, archive)['task_id'], 'SYNTHETIC')

    def test_terminal_task_is_blocked_instead_of_asking_for_impossible_reapproval(self):
        for state in ('REJECTED', 'INVALIDATED', 'FAILED', 'UNCERTAIN'):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                archive, data, row, calls, fake_run = self.prepared_session(work, state)
                with patch.object(candidate, 'verify', return_value={}), \
                        patch.object(candidate.subprocess, 'run', side_effect=fake_run), \
                        patch.object(candidate, 'Panel') as panel:
                    panel.return_value.json.return_value = {'task': row}
                    result = candidate.accept(archive, work, full_tests=False, port=None, resume=True)
                self.assertEqual(result['outcome'], 'BLOCKED')
                self.assertEqual(result['observed_task_state'], state)
                self.assertEqual(result['task_approval'], 'NOT_RUN')

    def test_expired_received_task_is_blocked_without_changing_its_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            archive, data, row, calls, fake_run = self.prepared_session(work)
            row['expires_at'] = '2000-01-01T00:00:00Z'
            with patch.object(candidate, 'verify', return_value={}), \
                    patch.object(candidate.subprocess, 'run', side_effect=fake_run), \
                    patch.object(candidate, 'Panel') as panel:
                panel.return_value.json.return_value = {'task': row}
                result = candidate.accept(archive, work, full_tests=False, port=None, resume=True)
            self.assertEqual(result['outcome'], 'BLOCKED')
            self.assertEqual(result['executable']['code'], 'DRAFT_EXPIRED')
            self.assertEqual(row['expires_at'], '2000-01-01T00:00:00Z')

    def test_acceptance_fixture_sources_compile_before_the_user_approves(self):
        tree = ast.parse((ROOT / 'scripts' / 'accept_candidate.py').read_text(encoding='utf-8'))
        fixtures = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and ('def subtotal(items)' in node.value or 'class PricingTest' in node.value)]
        self.assertEqual(len(fixtures), 2)
        for source in fixtures:
            compile(source, '<synthetic-fixture>', 'exec')

    def test_external_work_uses_its_own_temp_without_relaxing_explicit_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / 'isolated-run'
            self.assertEqual(acceptance_temp(work), (work / 'temp').resolve())
            with self.assertRaises(ValueError):
                acceptance_temp(work, Path(tmp) / 'unrelated')

    def test_pending_checkpoint_survives_reload_and_rejects_other_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            archive = work / 'candidate.zip'
            archive.write_bytes(b'synthetic archive')
            app = work / 'install' / 'candidate'
            app.mkdir(parents=True)
            data = work / 'data'
            (data / '.ahmig').mkdir(parents=True)
            for name in ('authorization_epoch.json', 'data_epoch.json'):
                (data / '.ahmig' / name).write_text(name)
            state = {'schema': 'agenthub.acceptance-session/1', 'status': 'WAITING_APPROVAL',
                     'archive_sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
                     'app': str(app), 'data_root': str(data), 'task_id': 'SYNTHETIC',
                     'epochs': {name: candidate.digest(data / '.ahmig' / name) for name in
                                ('authorization_epoch.json', 'data_epoch.json')}}
            candidate.save_session(work, state)
            self.assertEqual(candidate.load_session(work, archive)['task_id'], 'SYNTHETIC')
            archive.write_bytes(b'other candidate')
            with self.assertRaisesRegex(ValueError, 'candidate'):
                candidate.load_session(work, archive)

    def test_restore_revocation_is_not_repaired_by_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            archive = work / 'candidate.zip'
            archive.write_bytes(b'synthetic')
            data = work / 'data'
            data.mkdir()
            candidate.save_session(work, {
                'schema': 'agenthub.acceptance-session/1', 'status': 'WAITING_APPROVAL',
                'archive_sha256': candidate.digest(archive), 'app': str(work / 'app'),
                'data_root': str(data), 'epochs': {'authorization_epoch.json': 'a' * 64}})
            with self.assertRaisesRegex(ValueError, 'epoch'):
                candidate.load_session(work, archive)
            self.assertFalse((data / '.ahmig' / 'authorization_epoch.json').exists())

    def test_recovery_probe_only_revokes_disposable_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            live = work / 'live'
            (live / '.ahmig').mkdir(parents=True)
            for name in ('authorization_epoch.json', 'data_epoch.json'):
                (live / '.ahmig' / name).write_text('{"synthetic":true}')
            (live / 'ledger.bin').write_bytes(b'persisted approval evidence')
            before = {p.relative_to(live).as_posix(): p.read_bytes() for p in live.rglob('*') if p.is_file()}
            evidence = candidate.isolated_recovery_probe(live, work / 'probe')
            self.assertTrue(evidence['ok'])
            self.assertEqual(evidence['authorization_epoch'], 'ABSENT')
            self.assertEqual(before, {p.relative_to(live).as_posix(): p.read_bytes() for p in live.rglob('*') if p.is_file()})
            self.assertFalse((live / '.ahmig' / 'ROLLBACK_STATE.json').exists())

    def test_session_lock_rejects_concurrent_observer(self):
        with tempfile.TemporaryDirectory() as tmp:
            with candidate.session_lock(Path(tmp)):
                with self.assertRaisesRegex(ValueError, 'already running'):
                    with candidate.session_lock(Path(tmp)):
                        self.fail('second runner acquired the lock')


if __name__ == '__main__':
    unittest.main()

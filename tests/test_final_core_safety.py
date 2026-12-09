"""Local defensive regressions; no real approvals or provider calls."""
import json
import os
import tempfile
import unittest
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import agenthub_data_root as roots
from agenthub_projects import grants
from src.n02 import protocol
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))


class CoreSafetyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {'AGENTHUB_DATA_DIR': '', 'AGENTHUB_DATA_ROOT_MODE': 'test',
                                     'AGENTHUB_TEST_DATA_ROOT': temp.name,
                                     'AGENTHUB_S03_DATA': '', 'L05_DATA_DIR': ''})
        env.start()
        self.addCleanup(env.stop)
        roots.reset_entries()
        self.addCleanup(roots.reset_entries)
    def test_single_star_does_not_cross_directory(self):
        self.assertFalse(grants._match_allow('src/nested/file.py', ['src/*.py']))
        self.assertTrue(grants._match_allow('src/file.py', ['src/*.py']))
        self.assertTrue(grants._match_allow('src/nested/file.py', ['src/**']))

    def test_sensitive_directories_and_env_variants(self):
        for rel in ('.git/config', '.ssh/config', 'src/.env.test'):
            self.assertTrue(grants._is_credential(rel), rel)

    def test_test_root_cannot_overlap_configured_production(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            app, production = base / 'app', base / 'production'
            (app / 'config').mkdir(parents=True)
            (app / 'config/data_root.json').write_text(json.dumps(
                {'schema': roots.SCHEMA, 'data_root': str(production)}))
            with patch.dict(os.environ, {'AGENTHUB_TEST_DATA_ROOT': str(production / 'child'),
                                         'AGENTHUB_DATA_DIR': ''}):
                with self.assertRaises(roots.DataRootRefusal) as caught:
                    roots._test_root(app)
                self.assertEqual('TEST_DATA_ROOT_SHARED', caught.exception.code)

    def test_test_root_cannot_be_inside_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            with patch.dict(os.environ, {'AGENTHUB_TEST_DATA_ROOT': str(app / 'data'),
                                         'AGENTHUB_DATA_DIR': ''}):
                with self.assertRaises(roots.DataRootRefusal):
                    roots._test_root(app)

    def test_windows_ambiguous_names_are_refused_before_io(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel in ('src/file:stream', 'src/file.', 'src/CON.txt'):
                with self.assertRaises(protocol.DraftError) as caught:
                    protocol.scope_file(Path(tmp), rel)
                self.assertEqual('PATH_UNSAFE', caught.exception.code)

    def test_n02_reject_non_tty_never_opens_ledger(self):
        from src.n02 import cli
        with patch.object(cli.sys.stdin, 'isatty', return_value=False), patch.object(cli, 'open_store') as opened:
            with self.assertRaises(PermissionError):
                cli.cmd_reject(SimpleNamespace(task_id='N02-SAFE1', reason='test'), SimpleNamespace(ledger='unused'))
            opened.assert_not_called()

    def test_s03_approve_non_tty_never_activates_grant(self):
        from agenthub_projects import cli, service
        with patch.object(cli.sys.stdin, 'isatty', return_value=False), patch.object(service, 'grant_approve') as approve:
            self.assertNotEqual(0, cli.main(['--json', 'approve', 'synthetic-ticket']))
            approve.assert_not_called()

    def test_workflow_epoch_gate_precedes_workspace_preparation(self):
        from n041_bridge import adapter
        from unittest.mock import Mock
        store = Mock()
        store.task.return_value = {'task_id': 'N02-SAFE1', 'project_id': 'demo', 'approval_digest': 'bound'}
        store.begin_execution.side_effect = RuntimeError('epoch refused')
        config = Mock()
        with patch.object(adapter.runtime, 'bootstrap'), patch.object(adapter.guard, 'validate'), patch.object(adapter, 'prepare') as prepare:
            with self.assertRaisesRegex(RuntimeError, 'epoch refused'):
                adapter._run(config, store, 'N02-SAFE1', epoch_token='current-marker')
            prepare.assert_not_called()
            store.begin_execution.assert_called_once_with('N02-SAFE1', approval_digest='bound', epoch_token='current-marker')

    def test_http_services_reject_untrusted_posts_before_reading_body(self):
        from agenthub_projects.ui_server import Handler
        from personal.panel.server import PanelHandler
        from unittest.mock import Mock
        for cls, sender in ((Handler, '_json'), (PanelHandler, '_send_json')):
            handler = object.__new__(cls)
            handler.server = SimpleNamespace(server_port=8931)
            handler.headers = {'Host': 'external.invalid', 'Content-Length': '99999999'}
            handler.path = '/api/settings'
            handler.rfile = Mock()
            setattr(handler, sender, Mock())
            handler.do_POST()
            handler.rfile.read.assert_not_called()
            self.assertIn('HOST_NOT_ALLOWED', str(getattr(handler, sender).call_args))

    def test_af05_snapshot_expected_digest_is_enforced_before_restore(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/af05_migration'))
        from ahmig import backup
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'root'
            root.mkdir()
            (root / 'safe.txt').write_text('original')
            result = backup.create(root, Path(tmp) / 'backups', method='mirror')
            (root / 'safe.txt').write_text('changed')
            with self.assertRaises(Exception) as caught:
                backup.restore(result['snapshot_dir'], root, expected_manifest_sha256='0' * 64)
            self.assertEqual('E_BACKUP_HASH_MISMATCH', caught.exception.code)
            self.assertEqual('changed', (root / 'safe.txt').read_text())

    def test_af05_lock_metadata_failure_releases_os_handle(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/af05_migration'))
        from ahmig import api
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(api.fsutil, 'atomic_write_json', side_effect=OSError('synthetic write error')):
                with self.assertRaises(OSError):
                    api._lock(root)
            self.assertFalse(any(key[0] == str(root.resolve()) for key in api._LOCK_HANDLES))
            self.assertEqual('HELD', api._lock(root)['state'])
            api._unlock(root)

    def test_writeback_refuses_corrupted_backup_before_mutation(self):
        from agenthub_integration import writeback
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / 'project'
            project.mkdir()
            target = project / 'file.txt'
            target.write_bytes(b'new')
            apply_id = 'wb-20261209T000000Z-abcdef01'
            backup = root / 'writeback/backups' / apply_id
            backup.mkdir(parents=True)
            (backup / 'file.txt').write_bytes(b'corrupted')
            record = {'s03_project_id': 'synthetic', 'target_root': str(project),
                      'applied': [{'rel': 'file.txt', 'backup_rel': 'file.txt',
                                   'base_sha256': writeback._sha256_bytes(b'original'),
                                   'new_sha256': writeback._sha256_bytes(b'new')}]}
            (backup / 'manifest.json').write_text(json.dumps(record))
            with patch.object(writeback, '_console_guard', return_value='TEST_ONLY'), \
                 patch.object(writeback, '_writeback_dir', return_value=root / 'writeback'), \
                 patch.object(writeback.project_bridge, 'find_project', return_value={'path': str(project)}), \
                 patch.object(grants, 'check_access', return_value={'allowed': True}):
                with self.assertRaises(writeback.WritebackError) as caught:
                    writeback.rollback_writeback.__wrapped__(apply_id)
                self.assertEqual('BACKUP_DIGEST_MISMATCH', caught.exception.code)
            self.assertEqual(b'new', target.read_bytes())

    def test_writeback_attempts_every_recovery_and_records_incomplete_restore(self):
        from agenthub_integration import writeback
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project, source, wb = root / 'project', root / 'source', root / 'writeback'
            project.mkdir()
            source.mkdir()
            (wb / 'plans').mkdir(parents=True)
            entries = []
            for name in ('a.txt', 'b.txt', 'c.txt'):
                (project / name).write_bytes(b'old')
                (source / name).write_bytes(b'new')
                entries.append({'rel': name, 'src_path': str(source / name), 'action': 'modify',
                                'base_sha256': writeback._sha256_bytes(b'old'),
                                'new_sha256': writeback._sha256_bytes(b'new')})
            core = {'schema': writeback.SCHEMA_PLAN, 'task_id': 'N02-SAFE1',
                    's03_project_id': 'synthetic', 'grant_id': 'synthetic',
                    'target_root': str(project), 'source_dir': str(source), 'files': entries}
            digest = writeback._sha256_bytes(json.dumps(core, sort_keys=True, ensure_ascii=False).encode())
            (wb / 'plans/N02-SAFE1.json').write_text(json.dumps({**core, 'plan_sha256': digest}))
            real_replace, real_copy = os.replace, writeback.shutil.copy2
            recovered = []
            def replace(src, dst):
                if str(src).endswith('.wb.tmp') and Path(dst).name == 'c.txt':
                    raise OSError('synthetic apply failure')
                return real_replace(src, dst)
            def copy(src, dst):
                if Path(dst).parent == project and 'backups' in Path(src).parts:
                    recovered.append(Path(dst).name)
                    if Path(dst).name == 'b.txt':
                        raise OSError('synthetic restore failure')
                return real_copy(src, dst)
            with patch.object(writeback, '_console_guard', return_value='TEST_ONLY'), \
                 patch.object(writeback, '_writeback_dir', return_value=wb), \
                 patch.object(writeback.project_bridge, 'find_project', return_value={'path': str(project)}), \
                 patch.object(grants, 'check_access', return_value={'allowed': True, 'grant_id': 'synthetic'}), \
                 patch.object(writeback.os, 'replace', side_effect=replace), \
                 patch.object(writeback.shutil, 'copy2', side_effect=copy):
                with self.assertRaises(writeback.WritebackError) as caught:
                    writeback.apply_writeback.__wrapped__('N02-SAFE1', confirm_sha256=digest)
                self.assertEqual('WRITEBACK_RECOVERY_REQUIRED', caught.exception.code)
            self.assertEqual(['b.txt', 'a.txt'], recovered)
            self.assertEqual(b'old', (project / 'a.txt').read_bytes())
            record = json.loads(next((wb / 'backups').glob('*/manifest.json')).read_text())
            self.assertEqual('RECOVERY_REQUIRED', record['state'])
            self.assertEqual('b.txt', record['recovery_errors'][0]['rel'])


if __name__ == '__main__':
    unittest.main()

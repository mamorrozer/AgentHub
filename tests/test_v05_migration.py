"""v0.5 product identity on the unchanged AF05 v0.4.2 data schema."""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools' / 'af05_migration'))
from ahmig import api, authorize, fsutil, versions

spec = importlib.util.spec_from_file_location('v05_migration_fixtures', ROOT / 'tools/af05_migration/tests/fixtures.py')
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


class ProductVersionMigrationTests(unittest.TestCase):
    def test_only_explicit_v05_product_identities_use_402_schema(self):
        for raw in (
            '0.5.0-preview', '0.5.0-preview-candidate', 'v0.5.0-preview',
            '0.5.1-preview', '0.5.1-preview-candidate', 'v0.5.1-preview-candidate',
        ):
            self.assertEqual(versions.normalize(raw), versions.TARGET, raw)
        for raw in ('0.5.2-preview', '0.5.0.99', '0.6.0-preview', '9.0.0'):
            self.assertIsNone(versions.normalize(raw), raw)
        self.assertEqual(versions.TARGET, 'v0.4.2')
        self.assertEqual(versions.epoch(versions.TARGET), 402)

    def test_fresh_v05_root_initializes_and_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, app = Path(tmp) / 'data', Path(tmp) / 'app'
            root.mkdir(); app.mkdir()
            fsutil.atomic_write_json(root / 'data_root.meta.json', {'version':'0.5.0-preview', 'build_id':'v05-test'})
            fsutil.atomic_write_json(app / 'VERSION.json', {'version':'0.5.0-preview', 'build_id':'v05-test'})
            with patch.dict(os.environ, {'AGENTHUB_DATA_DIR': str(root)}):
                result = api.upgrade({'data_root':str(root), 'app_root':str(app), 'mode':'apply'})
                self.assertTrue(result['ok'], result)
                self.assertTrue(api.upgrade({'data_root':str(root), 'mode':'verify'})['ok'])
            self.assertEqual(fsutil.read_json(root / '.ahmig/data_epoch.json')['epoch'], 402)

    def test_fresh_v051_root_initializes_and_verifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, app = Path(tmp) / 'data', Path(tmp) / 'app'
            root.mkdir(); app.mkdir()
            identity = {'version': '0.5.1-preview-candidate', 'build_id': 'v051-test'}
            fsutil.atomic_write_json(root / 'data_root.meta.json', identity)
            fsutil.atomic_write_json(app / 'VERSION.json', identity)
            with patch.dict(os.environ, {'AGENTHUB_DATA_DIR': str(root)}):
                result = api.upgrade({'data_root': str(root), 'app_root': str(app), 'mode': 'apply'})
                self.assertTrue(result['ok'], result)
                verified = api.upgrade({'data_root': str(root), 'app_root': str(app), 'mode': 'verify'})
                self.assertTrue(verified['ok'], verified)
            self.assertEqual(fsutil.read_json(root / '.ahmig/data_epoch.json')['epoch'], 402)

    def test_v060_candidate_same_schema_and_unknown_product_refusal(self):
        version = '0.6.0-preview-candidate'
        self.assertEqual(versions.normalize(version), versions.TARGET)
        # 0.6.1 was reviewed on its own evidence and is covered by
        # test_v061_candidate_identity_is_exact_without_wildcard_fallthrough.
        # Everything that is not an exact shipped identity must still be
        # refused, so the allowlist cannot decay into a 0.6.x wildcard.
        for raw in ('0.6.0-preview-candidate-extra', '0.6.0', '0.6.2-preview-candidate'):
            self.assertIsNone(versions.normalize(raw), raw)
        for source in (version, '0.5.1-preview-candidate', '0.4.2-preview', '0.5.2-preview-candidate'):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                root, app = Path(tmp) / 'data', Path(tmp) / 'app'
                root.mkdir()
                app.mkdir()
                fsutil.atomic_write_json(root / 'data_root.meta.json',
                                         {'version': source, 'build_id': 'test'})
                fsutil.atomic_write_json(app / 'VERSION.json',
                                         {'version': version, 'build_id': 'test'})
                before = fsutil.tree_manifest(root)['tree_digest']
                with patch.dict(os.environ, {'AGENTHUB_DATA_DIR': str(root)}):
                    request = {'data_root': str(root), 'app_root': str(app)}
                    result = api.upgrade(dict(request, mode='apply'))
                    if source == '0.5.2-preview-candidate':
                        self.assertFalse(result['ok'], result)
                        self.assertEqual(result['code'], 'E_VERSION_UNKNOWN')
                        self.assertEqual(fsutil.tree_manifest(root)['tree_digest'], before)
                        continue
                    self.assertTrue(result['ok'], result)
                    verified = api.upgrade(dict(request, mode='verify'))
                    self.assertTrue(verified['ok'], verified)
                    self.assertEqual(fsutil.read_json(root / '.ahmig/data_epoch.json')['epoch'], 402)

    def test_v061_candidate_identity_is_exact_without_wildcard_fallthrough(self):
        """0.6.1 rides the unchanged epoch-402 schema; only its exact id is known."""
        for raw in ('0.6.1-preview-candidate', 'v0.6.1-preview-candidate',
                    '0.6.1-PREVIEW-CANDIDATE'):
            self.assertEqual(versions.normalize(raw), versions.TARGET, raw)
        for raw in ('0.6.1', '0.6.1-preview', '0.6.1-preview-candidate-extra',
                    '0.6.1.0-preview-candidate', '0.6.1-preview-candidate2',
                    '0.6.2-preview-candidate'):
            self.assertIsNone(versions.normalize(raw), raw)
        # The allowlist stays a plain exact-match table: every key is a shipped
        # identity that maps onto the unchanged v0.4.2 target, and no 0.6.x
        # ladder entry was invented to make the match work.
        for key, value in versions.COMPATIBLE_PRODUCTS.items():
            self.assertEqual(value, versions.TARGET, key)
            self.assertEqual(key, key.strip().lower(), key)
            self.assertNotIn('*', key)
        self.assertFalse([name for name in versions.VERSIONS if name.startswith('v0.6')])
        self.assertEqual(versions.TARGET, 'v0.4.2')
        self.assertEqual(versions.epoch(versions.TARGET), 402)

    def test_v061_registration_does_not_open_future_or_misspelled_roots(self):
        for declared in ('0.6.2-preview-candidate', '0.6.1', '0.6.1-preview',
                         '0.6.1-preview-candidate-extra'):
            with self.subTest(declared=declared), tempfile.TemporaryDirectory() as tmp:
                root, app = Path(tmp) / 'data', Path(tmp) / 'app'
                root.mkdir(); app.mkdir()
                fsutil.atomic_write_json(root / 'data_root.meta.json', {'version': declared})
                fsutil.atomic_write_json(app / 'VERSION.json',
                                         {'version': '0.6.1-preview-candidate', 'build_id': 'b'})
                before = fsutil.tree_manifest(root)['tree_digest']
                with patch.dict(os.environ, {'AGENTHUB_DATA_DIR': str(root)}):
                    result = api.upgrade({'data_root': str(root), 'app_root': str(app),
                                          'mode': 'apply'})
                self.assertFalse(result['ok'], result)
                self.assertEqual(result['code'], 'E_VERSION_UNKNOWN', result)
                self.assertFalse((root / '.ahmig').exists())
                self.assertEqual(fsutil.tree_manifest(root)['tree_digest'], before)

    def test_fresh_v061_root_initializes_applies_verifies_and_repeats(self):
        identity = {'version': '0.6.1-preview-candidate', 'build_id': 'v061-r15-test'}
        with tempfile.TemporaryDirectory() as tmp:
            root, app = Path(tmp) / 'data', Path(tmp) / 'app'
            root.mkdir(); app.mkdir()
            fsutil.atomic_write_json(root / 'data_root.meta.json', identity)
            fsutil.atomic_write_json(app / 'VERSION.json', identity)
            with patch.dict(os.environ, {'AGENTHUB_DATA_DIR': str(root)}):
                request = {'data_root': str(root), 'app_root': str(app)}
                applied = api.upgrade(dict(request, mode='apply'))
                self.assertTrue(applied['ok'], applied)
                self.assertEqual(applied['status'], 'INITIALIZED', applied)
                verified = api.upgrade(dict(request, mode='verify'))
                self.assertTrue(verified['ok'], verified)
                self.assertEqual(verified['authorization_gate']['denied'], 0, verified)
                self.assertEqual(fsutil.read_json(root / '.ahmig/data_epoch.json')['epoch'], 402)
                settled = fsutil.tree_manifest(root)['tree_digest']
                marker = (root / '.ahmig/authorization_epoch.json').read_bytes()
                again = api.upgrade(dict(request, mode='apply'))
                self.assertTrue(again['ok'], again)
                self.assertEqual(again['status'], 'ALREADY_CURRENT', again)
                self.assertEqual(fsutil.tree_manifest(root)['tree_digest'], settled)
                self.assertEqual((root / '.ahmig/authorization_epoch.json').read_bytes(), marker)
                self.assertTrue(api.upgrade(dict(request, mode='verify'))['ok'])
            meta = fsutil.read_json(root / 'data_root.meta.json')
            self.assertEqual(meta['version'], '0.6.1-preview-candidate')
            self.assertEqual(meta['build_id'], 'v061-r15-test')

    def test_unknown_product_not_masked_by_known_schema_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fsutil.atomic_write_json(root / 'data_root.meta.json', {'version':'0.6.0-preview'})
            fsutil.atomic_write_json(root / '.ahmig/data_epoch.json', {'version':'v0.4.2','epoch':402})
            before = fsutil.tree_manifest(root)['tree_digest']
            with patch.dict(os.environ, {'AGENTHUB_DATA_DIR':str(root)}):
                result = api.upgrade({'data_root':str(root), 'mode':'apply'})
            self.assertFalse(result['ok'])
            self.assertEqual(result['code'], 'E_VERSION_UNKNOWN')
            self.assertEqual(fsutil.tree_manifest(root)['tree_digest'], before)

    def test_v05_root_cannot_be_stamped_as_v042_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, app = Path(tmp) / 'data', Path(tmp) / 'app'
            root.mkdir(); app.mkdir()
            fsutil.atomic_write_json(root / 'data_root.meta.json', {'version':'0.5.0-preview'})
            fsutil.atomic_write_json(app / 'VERSION.json', {'version':'0.4.2-preview','build_id':'old'})
            with patch.dict(os.environ, {'AGENTHUB_DATA_DIR':str(root)}):
                result = api.upgrade({'data_root':str(root), 'app_root':str(app), 'mode':'apply'})
            self.assertFalse(result['ok'])
            self.assertEqual(result['code'], 'E_DOWNGRADE_BLOCKED')
            self.assertFalse((root / '.ahmig').exists())

    def test_completed_v042_migration_can_upgrade_identity_without_reauthorizing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = fixtures.build('v0.4.1-preview', Path(tmp))
            root, app = Path(info['root']), Path(info['app_root'])
            with patch.dict(os.environ, {'AGENTHUB_DATA_DIR':str(root)}):
                old = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                self.assertTrue(old['ok'], old)
                marker_before = (root / '.ahmig/authorization_epoch.json').read_bytes()
                ledger = root / 'var/n02.db'
                if not ledger.is_file():
                    ledger = root / 'n02/var/n02.db'
                approvals_before = authorize.read_tasks(ledger)
                fsutil.atomic_write_json(app / 'VERSION.json', {'version':'0.5.0-preview','build_id':'v05-test'})
                new = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                self.assertTrue(new['ok'], new)
                self.assertNotEqual(new['status'], 'ALREADY_CURRENT')
                meta = fsutil.read_json(root / 'data_root.meta.json')
                self.assertEqual(meta['version'], '0.5.0-preview')
                self.assertEqual(meta['build_id'], 'v05-test')
                marker_after = (root / '.ahmig/authorization_epoch.json').read_bytes()
                self.assertNotEqual(marker_before, marker_after)
                self.assertEqual(authorize.read_tasks(ledger), approvals_before)
                marker = json.loads(marker_after)
                for task in approvals_before:
                    self.assertEqual(authorize.decide(task, marker)['decision'], 'DENY')
                again = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                self.assertTrue(again['ok'], again)
                self.assertEqual(again['status'], 'ALREADY_CURRENT')
                self.assertEqual((root / '.ahmig/authorization_epoch.json').read_bytes(), marker_after)
                for version in ('0.5.1-preview-candidate', '0.6.0-preview-candidate',
                                '0.6.1-preview-candidate'):
                    fsutil.atomic_write_json(app / 'VERSION.json', {'version':version, 'build_id':version})
                    result = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                    self.assertTrue(result['ok'], result)
                    self.assertNotEqual(result['status'], 'ALREADY_CURRENT', result)
                    updated = (root / '.ahmig/authorization_epoch.json').read_bytes()
                    self.assertNotEqual(updated, marker_after)
                    self.assertEqual(authorize.read_tasks(ledger), approvals_before)
                    for task in approvals_before:
                        self.assertEqual(authorize.decide(task, json.loads(updated))['decision'], 'DENY')
                    marker_after = updated

    def test_v061_program_upgrades_v060_root_without_reauthorizing_history(self):
        """The R15 path: a 0.6.0 root carried forward by the 0.6.1 program."""
        with tempfile.TemporaryDirectory() as tmp:
            info = fixtures.build('v0.4.1-preview', Path(tmp))
            root, app = Path(info['root']), Path(info['app_root'])
            ledger = root / 'var/n02.db'
            if not ledger.is_file():
                ledger = root / 'n02/var/n02.db'
            with patch.dict(os.environ, {'AGENTHUB_DATA_DIR':str(root)}):
                first = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                self.assertTrue(first['ok'], first)
                approvals = authorize.read_tasks(ledger)
                self.assertTrue(approvals, 'fixture must carry historical approvals')
                fsutil.atomic_write_json(app / 'VERSION.json',
                                         {'version':'0.6.0-preview-candidate','build_id':'v060-test'})
                v060 = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                self.assertTrue(v060['ok'], v060)
                marker_v060 = (root / '.ahmig/authorization_epoch.json').read_bytes()
                self.assertEqual(authorize.read_tasks(ledger), approvals)
                fsutil.atomic_write_json(app / 'VERSION.json',
                                         {'version':'0.6.1-preview-candidate','build_id':'v061-test'})
                v061 = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                self.assertTrue(v061['ok'], v061)
                self.assertNotEqual(v061['status'], 'ALREADY_CURRENT', v061)
                meta = fsutil.read_json(root / 'data_root.meta.json')
                self.assertEqual(meta['version'], '0.6.1-preview-candidate')
                self.assertEqual(meta['build_id'], 'v061-test')
                marker_v061 = (root / '.ahmig/authorization_epoch.json').read_bytes()
                self.assertNotEqual(marker_v061, marker_v060)
                marker = json.loads(marker_v061)
                self.assertEqual(marker['program_identity']['version'], '0.6.1-preview-candidate')
                self.assertEqual(marker['data_epoch'], 402)
                self.assertEqual(authorize.read_tasks(ledger), approvals)
                for task in approvals:
                    self.assertEqual(authorize.decide(task, marker)['decision'], 'DENY')
                self.assertTrue(api.upgrade({'data_root':str(root),'app_root':str(app),
                                             'mode':'verify'})['ok'])
                again = api.upgrade({'data_root':str(root),'app_root':str(app),'mode':'apply'})
                self.assertTrue(again['ok'], again)
                self.assertEqual(again['status'], 'ALREADY_CURRENT')
                self.assertEqual((root / '.ahmig/authorization_epoch.json').read_bytes(), marker_v061)
                for task in approvals:
                    self.assertEqual(authorize.decide(task, json.loads(marker_v061))['decision'], 'DENY')


if __name__ == '__main__':
    unittest.main()

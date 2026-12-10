import unittest
from agenthub_ext import registry

class RegistryIsolationTests(unittest.TestCase):
    def doc(self, default=False):
        doc = {'schema': 'agenthub.external-workers.config/1', 'defaults': {'workbuddy': {'enabled': True}}, 'projects': {'live': {'preferred_clients': ['workbuddy']}}}
        if default:
            doc['default_project'] = 'live'
        return doc

    def test_missing_demo_project_does_not_break_real_project(self):
        result = registry.build(discovery={}, config_doc=self.doc(), project='live')
        self.assertEqual(result['routing']['code_execution']['selected'], 'workbuddy')
        self.assertIsNone(result['routing']['codex_unavailable_scenario'])

    def test_unknown_project_with_default_does_not_need_demo(self):
        result = registry.build(discovery={}, config_doc=self.doc(True), project='new')
        self.assertEqual(result['routing']['code_execution']['selected'], 'workbuddy')
        self.assertIsNone(result['routing']['codex_unavailable_scenario'])

    def test_unknown_project_without_default_remains_blocked(self):
        from agenthub_ext.config import ConfigError
        with self.assertRaises(ConfigError):
            registry.build(discovery={}, config_doc=self.doc(), project='missing')

    def test_no_prior_discovery_or_performance_history(self):
        result = registry.build(discovery=None, config_doc=self.doc(), project='live')
        self.assertEqual(result['project'], 'live')

    def test_clean_install_policy_without_demo(self):
        doc = {'schema':'agenthub.external-workers.config/1','defaults':{}, 'projects':{'clean':{}}}
        result = registry.build(discovery={}, config_doc=doc, project='clean')
        self.assertIsNone(result['routing']['code_execution']['selected'])
        self.assertIsNone(result['routing']['codex_unavailable_scenario'])

    def test_logged_in_and_enabled_is_not_runtime_verification(self):
        doc = self.doc()
        doc['projects']['live']['codex'] = {'enabled': True, 'subscription_status': 'available'}
        result = registry.build(discovery={'clients': {'codex': {'installed': True, 'auth': {'status': 'LOGGED_IN'}}}}, config_doc=doc, project='live')
        codex = next(record for record in result['clients'] if record['client_id'] == 'codex')
        self.assertFalse(codex['verified']['execute'])
        self.assertEqual(codex['runtime_availability'], 'UNKNOWN')

    def test_unverified_authentication_stays_manual_and_is_not_auto_routed(self):
        doc = self.doc()
        doc['projects']['live']['codex'] = {'enabled': True, 'subscription_status': 'available'}
        result = registry.build(discovery={'clients': {'codex': {
            'installed': True, 'auth': {'status': 'UNVERIFIED'}}}},
            config_doc=doc, project='live')
        codex = next(record for record in result['clients'] if record['client_id'] == 'codex')
        self.assertEqual(codex['availability'], 'MANUAL_REQUIRED')
        self.assertIn('CODEX_AUTH_UNVERIFIED', codex['blockers'])
        self.assertNotEqual(result['routing']['code_execution']['selected'], 'codex')

if __name__ == '__main__':
    unittest.main()

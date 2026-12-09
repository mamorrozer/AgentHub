"""Acceptance predicates against actual SYNTHETIC TaskStore/history schemas.

No real approvals, workers, provider calls or historical evidence are reused.
"""
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import accept_candidate
from tests.test_ae04_execution_history import _Temp, n02_history
from agenthub_task_center import n02_ledger


class CandidateHistoryTests(_Temp):
    def setUp(self):
        super().setUp()
        self.version = json.loads((ROOT / 'VERSION.json').read_text(encoding='utf-8-sig'))
        store = self.store()
        self.task_id, self.approval_digest = 'N02-ACCEPT-HISTORY', 'd' * 64
        try:
            self.new_task(store, self.task_id)
            self.approve(store, self.task_id, digest=self.approval_digest)
            self.begin(store, self.task_id, self.approval_digest)
            store.finish(self.task_id, state='SUCCEEDED', controller_status='COMPLETED',
                         result={'status': 'SUCCEEDED', 'result_sha256': 'e' * 64,
                                 'success_criteria': {'all_expected_artifacts': True},
                                 'artifacts': [{'name': 'result.json'}]})
            self.snapshot = {'tasks': [dict(store.require(self.task_id))],
                             'attempts': [dict(row) for row in store.db.execute('SELECT * FROM attempts')],
                             'events': store.events(self.task_id)}
            self.ui_task = {'task': store.task(self.task_id),
                            'ledger': n02_ledger.task_detail(self.source(), self.task_id)}
        finally:
            store.close()

    def validate(self, snapshot=None, version=None):
        accept_candidate._validate_execution_history(
            snapshot if snapshot is not None else self.snapshot, self.task_id,
            self.approval_digest, version if version is not None else self.version)

    def test_actual_store_success_publishes_result(self):
        self.validate()

    def test_wrong_candidate_build_or_source_digest_is_refused(self):
        for field in ('build_id', 'source_digest'):
            with self.subTest(field=field):
                version = {**self.version, field: 'different-candidate'}
                with self.assertRaises(ValueError):
                    self.validate(version=version)

    def test_missing_result_publication_is_refused(self):
        doc = copy.deepcopy(self.snapshot)
        doc['events'] = [row for row in doc['events'] if row['lifecycle'] != 'RESULT_PUBLISHED']
        with self.assertRaises(ValueError):
            self.validate(snapshot=doc)

    def test_multiple_attempts_are_refused(self):
        doc = copy.deepcopy(self.snapshot)
        doc['attempts'].append(copy.deepcopy(doc['attempts'][0]))
        with self.assertRaises(ValueError):
            self.validate(snapshot=doc)

    def test_publication_from_different_task_or_attempt_is_refused(self):
        for field, value in (('task_id', 'N02-OTHER-TASK'), ('attempt_id', 'att-other')):
            doc = copy.deepcopy(self.snapshot)
            for event in doc['events']:
                if event['lifecycle'] == 'RESULT_PUBLISHED':
                    event[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.validate(snapshot=doc)

    def test_wrong_approval_or_obsolete_terminal_event_is_refused(self):
        for change in ('approval', 'obsolete-event'):
            doc = copy.deepcopy(self.snapshot)
            if change == 'approval':
                doc['attempts'][0]['approval_digest'] = 'other-approval'
            else:
                for event in doc['events']:
                    if event['lifecycle'] == 'RESULT_PUBLISHED':
                        event['lifecycle'] = 'EXECUTION_FINISHED'
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.validate(snapshot=doc)

    def test_persisted_history_schema_retains_verified_result(self):
        accept_candidate._validate_persisted_result(
            self.ui_task, {'verified': True, 'sha256': 'e' * 64}, self.task_id, 'e' * 64)

    def test_persisted_missing_publication_or_wrong_result_is_refused(self):
        doc = copy.deepcopy(self.ui_task)
        doc['ledger']['events'] = []
        for task, result in ((doc, {'verified': True, 'sha256': 'e' * 64}),
                             (self.ui_task, {'verified': True, 'sha256': 'f' * 64}),
                             (self.ui_task, {'verified': False, 'sha256': 'e' * 64})):
            with self.subTest(result=result):
                with self.assertRaises(ValueError):
                    accept_candidate._validate_persisted_result(task, result, self.task_id, 'e' * 64)

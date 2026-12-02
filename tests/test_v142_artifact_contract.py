import unittest
from token_saver.agenthub_backend import _subtask_expected_artifacts

class ArtifactContractTests(unittest.TestCase):
    def test_explicit_expected_artifacts_win(self):
        task = {'role':'implement', 'expected_artifacts':['src/chosen.py'], 'owned_paths':['src/other.py']}
        self.assertEqual(_subtask_expected_artifacts(task, 0), ['src/chosen.py'])

    def test_owned_paths_used_for_code_task(self):
        self.assertEqual(_subtask_expected_artifacts({'role':'implement','owned_paths':['src/a.py']}, 0), ['src/a.py'])

    def test_code_task_without_contract_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'ARTIFACT_CONTRACT_REQUIRED'):
            _subtask_expected_artifacts({'role':'implement','goal':'repair a program'}, 0)

    def test_read_only_task_may_produce_report(self):
        self.assertEqual(_subtask_expected_artifacts({'role':'review','id':'a'}, 0), ['results/ts_a_output.md'])

if __name__ == '__main__': unittest.main()

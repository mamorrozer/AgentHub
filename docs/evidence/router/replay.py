"""Rebuild the two candidates and cross-check them without sessions or model calls."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile

from holdout import evaluate

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BASE = '873ca08f990e8b4e5f94422a8f1e92d1e4953f38'
SOURCE = Path('src/agenthub_orchestration/lean_check.py')


def replay(folder):
    tests = folder / 'tests'
    tests.mkdir()
    for name in ('test_lean_check.py', 'test_lean_pytest.py', 'test_lean_ctest.py'):
        shutil.copyfile(ROOT/'tests'/name, tests/name)
    shutil.copyfile(HERE/'direct_unittest.py', tests/'test_direct.py')
    base = subprocess.check_output(['git', 'show', f'{BASE}:{SOURCE.as_posix()}'], cwd=ROOT)
    scores = {}
    for arm in ('baseline', 'direct', 'worker'):
        workspace = folder/arm
        src = workspace/SOURCE
        src.parent.mkdir(parents=True)
        if arm == 'worker':
            shutil.copyfile(ROOT/SOURCE, src)
        else:
            src.write_bytes(base)
        if arm == 'direct':
            patch = (HERE/'direct.patch').read_text(encoding='utf8').encode('utf8')
            subprocess.run(['git', 'apply', '--unidiff-zero', '-'],
                           cwd=workspace, input=patch, check=True)
        result = subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover'],
                                cwd=tests, capture_output=True, text=True,
                                env=dict(os.environ, PYTHONPATH=str(workspace/'src')))
        if 'Ran 41 tests' not in result.stderr or (
                arm == 'baseline' and (result.returncode != 1 or 'FAILED (failures=19)' not in result.stderr)) or (
                arm != 'baseline' and (result.returncode or not result.stderr.strip().endswith('OK'))):
            raise RuntimeError(result.stderr[-600:])
        scores[arm] = dict(tests=41, failures=19 if result.returncode else 0)
        if arm != 'baseline':
            scores[arm]['independent_passed'] = evaluate(workspace)
    print(json.dumps(scores))


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        replay(Path(temp))

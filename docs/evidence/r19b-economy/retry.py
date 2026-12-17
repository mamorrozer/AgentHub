from pathlib import Path
import os, json, subprocess, sys, hashlib

sys.path.insert(0, str(Path.cwd() / 'scripts'))
from run_acceptance_tests import suite_environment, test_counts, suite_passed

work = Path(sys.argv[1]).resolve()
app = work / 'app'
report = json.loads((work / 'test-run.json').read_bytes())
temp = work / 'temp'
home = work / 'home'
env = {k: v for k, v in os.environ.items()
       if not k.upper().startswith(('AGENTHUB_', 'L05_'))
       and k.upper() not in {'PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'VIRTUAL_ENV'}}
env.update(TEMP=str(temp), TMP=str(temp), USERPROFILE=str(home), HOME=str(home),
           APPDATA=str(home / 'AppData/Roaming'), LOCALAPPDATA=str(home / 'AppData/Local'),
           CODEX_HOME=str(home / '.codex'), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1',
           PLAYWRIGHT_BROWSERS_PATH=report['environment']['playwright_browsers_path'],
           PYTHONPATH=os.pathsep.join((str(app), str(app / 'src'))))
out = Path(sys.argv[2])
out.mkdir()
results = []
for label, repeat in [('full_unit', 5), ('browser_adapter', 2)]:
    item = next(x for x in report['commands'] if x['label'] == label)
    cmd = [report['environment']['node'], '--test', '--test-timeout=120000',
           '--test-concurrency=1', 'tests/*.test.mjs']
    cwd = app / 'tools/browser'
    if label == 'full_unit':
        cwd = app
        cmd = [str(app / '.venv/Scripts/python.exe'), '-u', '-B', '-X', 'utf8', '-m',
               'unittest', '-v', 'tests.test_v141_integration.CodexCancelTests']
    else:
        assert cmd == item['command']
    for i in range(repeat):
        data = out / f'{label}-{i}'
        data.mkdir()
        r = subprocess.run(cmd, cwd=cwd, env=suite_environment(env, label, data),
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=600)
        log = data.with_suffix('.log')
        log.write_bytes(r.stdout)
        counts = test_counts(r.stdout.decode('utf-8', 'replace'), item['kind'])
        results.append(dict(log=log.name, exit_code=r.returncode, counts=counts,
                            passed=suite_passed(r.returncode, counts),
                            sha256=hashlib.sha256(r.stdout).hexdigest()))
        print(results[-1], flush=True)
        (out / 'results.json').write_text(json.dumps(results, indent=2) + '\n')
sys.exit(not all(x['passed'] for x in results))

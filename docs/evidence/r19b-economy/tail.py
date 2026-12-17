from pathlib import Path
import subprocess,sys,os,json,unittest
d=Path(__file__).resolve().parent
work=d/'accept'
app=work/'app'
temp=d/'tail-temp'
home=d/'tail-home'
data=d/'tail-data'
for path in (temp,home/'AppData/Local',home/'AppData/Roaming',data):path.mkdir(parents=True)
env={k:v for k,v in os.environ.items() if not k.upper().startswith(('AGENTHUB_','L05_')) and k.upper() not in ('PYTHONHOME','VIRTUAL_ENV','PYTHONSTARTUP')}
env.update(TEMP=str(temp),TMP=str(temp),HOME=str(home),USERPROFILE=str(home),LOCALAPPDATA=str(home/'AppData/Local'),APPDATA=str(home/'AppData/Roaming'),CODEX_HOME=str(home/'.codex'),AGENTHUB_DATA_DIR=str(data),PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',PYTHONPATH=os.pathsep.join((str(app),str(app/'src'))))
script="""import unittest,json,sys
def flat(suite):
 for t in suite:
  if isinstance(t,unittest.TestSuite):yield from flat(t)
  else:yield t
cases=list(flat(unittest.defaultTestLoader.discover('tests',top_level_dir='.')))
idx=next(i for i,t in enumerate(cases) if t.id().startswith('tests.test_lean_verify.'))
with open(sys.argv[1],'w') as f:json.dump(dict(start=idx,ids=[t.id() for t in cases]),f)
r=unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(cases[idx:]))
sys.exit(not r.wasSuccessful())
"""
with (d/'tail.log').open('wb') as log:
 r=subprocess.run([sys.executable,'-B','-u','-X','utf8','-c',script,str(d/'all.json')],cwd=app,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=900)
sys.exit(r.returncode)

import sys,subprocess,json,hashlib,shutil,tempfile,time,unittest
from pathlib import Path
root=Path(__file__).resolve().parent
cwd=Path.cwd()
name=cwd.parent.name
info=json.loads((root/'cases.json').read_bytes())[name]
spec=info["brief"]
src=spec['sources'][0];old=spec["regression"];new=spec["test"]
outputs=spec['sources']+spec.get('headers',[])
cpp=src.endswith(".cpp")
base=cwd.parent/'base'
private=cwd.parent/'private'
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
oracle=private/("oracle"+Path(src).suffix)
evidence=cwd.parent/('logs-'+cwd.name)
evidence.mkdir(exist_ok=True)
action=sys.argv[1]
def record(tag,code,start):
    with (evidence/'timeline.jsonl').open('a') as f:
        print(json.dumps(dict(tag=tag,code=code,start=start,end=time.time())),file=f)
def run(cmd,tag,where=cwd):
    start=time.time()
    p=subprocess.run(cmd,cwd=where,capture_output=True,timeout=180)
    data=p.stdout+p.stderr
    (evidence/(tag+'-'+str(time.time_ns())+'.log')).write_bytes(data)
    record(tag,p.returncode,start)
    return p.returncode,data
def checkfiles():
    for k,v in info['baseline'].items():
        if sha(base/k)!=v or k not in outputs and sha(cwd/k)!=v:raise ValueError('drift '+k)
    if sha(oracle)!=info['oracle']:raise ValueError("oracle drift")
def check(label):
    test={'public':old,'new':new,'red':new,'hidden':oracle.name}.get(label)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        p=Path(tmp)/'app'
        shutil.copytree(base,p)
        if label!='red':
            for k in outputs:shutil.copyfile(cwd/k,p/k)
        if label in ('new','red'):shutil.copyfile(cwd/new,p/new)
        if label=='hidden':shutil.copyfile(oracle,p/test)
        if cpp:
            cmd="g++ -std=c++17 -Iinclude -pthread -Wall -Wextra -Werror -Wpedantic -DNDEBUG -fsanitize=undefined -fno-sanitize-recover=all "+src+" "+(test or "")+" -o probe"
            if label=='project':cmd="cmake -S . -B out -DCMAKE_BUILD_TYPE=Release && cmake --build out -j2 && ctest --test-dir out --output-on-failure && ./out/edge_vision_tests"
            code,out=run(['wsl.exe','--exec','bash','-c',cmd],label+'-build',p)
            if code:raise ValueError(label+' build failure '+('' if label=='hidden' else str(out[-400:])))
            if label=='project':
                if b'7/7 tests passed' not in out:raise ValueError('project evidence')
                return
            code,out=run(['wsl.exe','--exec','./probe'],label,p)
        else:
            cmd=[sys.executable,'-I','-B']
            if label=='hidden':cmd+=[test]
            else:cmd+=['-c',"import sys,unittest;sys.path.insert(0,'src');r=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('tests','"+Path(test).name+"'));sys.exit(2 if not r.testsRun or r.skipped or r.errors else int(not r.wasSuccessful()))"]
            code,out=run(cmd,label,p)
        if label=='red':
            if code!=1 or (cpp and b'[FAIL]' not in out) or (not cpp and b'AssertionError' not in out):raise ValueError('expected regression failure '+str(out[-250:]))
        elif label=='hidden' and cwd==base:
            if code!=(22 if cpp else 1) or not cpp and b'AssertionError' not in out:raise ValueError('baseline does not fail oracle '+str(out[-180:]))
        elif code:raise ValueError(label+' failed '+('' if label=='hidden' else str(out[-400:])))
class Acceptance(unittest.TestCase):
    def test_public(self):check("public")
    def test_regression(self):check("new")
    def test_old_failure(self):check("red")
    def test_hidden(self):check("hidden")
    if cpp:
        def test_project(self):check('project')
def ah(args):
    start=time.time()
    p=subprocess.run(['D:/AgentHub/AH.cmd',*args],capture_output=True)
    record(action,p.returncode,start)
    (evidence/(action+'-'+str(time.time_ns())+'.json')).write_bytes(p.stdout)
    if p.stderr:print(p.stderr.decode(errors="replace")[-350:])
    if action in ("send","apply") and p.stdout:
        sys.path.insert(0,str(Path(sys.executable).resolve().parents[2]/"src"))
        from agenthub_orchestration.lean_lead import render,render_apply
        print((render if action=="send" else render_apply)(json.loads(p.stdout)))
    else:
        print(p.stdout.decode('utf8',errors='replace'))
    sys.exit(p.returncode)
checkfiles()
if action=='baseline':
    check('public');check('hidden')
    with tempfile.TemporaryDirectory(dir=root) as t:
        shutil.copytree(base,Path(t)/'app')
        assert run([sys.executable,'-I','-B','private/local.py'],'gate',Path(t)/'app')[0]==22
    print(name,'verified')
if action=='send':
    if cwd.name!='w' or any(sha(cwd/k)!=info['baseline'][k] for k in outputs) or (cwd/new).exists():raise ValueError('bad baseline')
    (evidence/'started').touch(exist_ok=False)
    ah(['submit','brief.json','--mode','single','--gates','private/gates.json','--prove-fix','--external-verification',*(['--local-headers'] if cpp else []),'--strategy','Preserve API and invariants. Keep shared invariants consistent across '+info['symbol']+'. Use precise boundary checks and concise tests.','--wait'])
if action=='apply':
    ah(['apply',sys.argv[2],'--reviewed',sys.argv[3],'--',sys.executable,'-B',str(Path(__file__).resolve()),'final'])
if action=='final':
    before={k:sha(cwd/k) for k in outputs+[new]}
    r=unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(Acceptance))
    checkfiles()
    if not r.wasSuccessful() or before!={k:sha(cwd/k) for k in outputs+[new]}:sys.exit(1)
    (evidence/'verified.json').write_text(json.dumps(before))

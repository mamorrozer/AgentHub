"""Run in an experiment root containing base, direct and delegate project copies."""
import hashlib,json,subprocess,sys
from pathlib import Path
root=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
manifest=json.loads((root/'manifest.json').read_bytes())
src="src/inference_engine.cpp"
new="tests/test_precision.cpp"
for arm in sys.argv[1:]:
    p=root/arm
    assert all(sha(p/k)==v for k,v in manifest.items() if k!=src)
    record=dict(source=sha(p/src),test=sha(p/new),results={})
    def check(name,cmd,expected=0,marker=None):
        result=subprocess.run(["wsl.exe","--exec","bash","-c",cmd],cwd=p,capture_output=True,timeout=160)
        raw=result.stdout+result.stderr
        (root/f'{arm}-{name}.log').write_bytes(raw)
        record["results"][name]=dict(code=result.returncode,sha256=hashlib.sha256(raw).hexdigest())
        print(arm,name,result.returncode,result.stdout[-140:],flush=True)
        if result.returncode!=expected or marker and marker not in raw:
            raise SystemExit(raw[-500:])
    flags="g++ -std=c++17 -Wall -Wextra -Werror -Iinclude -pthread -O1 -DNDEBUG "
    check('red',flags+"../base/"+src+" "+new+" -o red && ./red",1,b"[FAIL]")
    check('oracle',flags+src+" ../oracle.cpp -fsanitize=undefined,float-cast-overflow -fno-sanitize-recover=all -o oracle && ./oracle",marker=b"cases=34641 mismatches=0")
    check('project',"cmake -S . -B out -DCMAKE_BUILD_TYPE=Release && cmake --build out -j2 && ctest --test-dir out --output-on-failure && ./out/edge_vision_tests",marker=b"100% tests passed")
    for other in ('direct','delegate'):
        check(other,flags+src+" ../"+other+"/"+new+" -o cross && ./cross")
    assert record["source"]==sha(p/src) and record['test']==sha(p/new)
    (root/(arm+'.json')).write_text(json.dumps(record,indent=2))

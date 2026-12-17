"""Independent post-trial probes. Run in a trusted R19C trial root with Python 3.12 and WSL."""
import hashlib, ipaddress, json, random, shutil, subprocess, sys, tempfile
from pathlib import Path

root = Path.cwd()
rng = random.Random(1903)
drivers = {
    "ipv6": r'''#include "edge_vision/rtsp_source.hpp"
#include <iostream>
int main() {
    std::string s;
    while (std::getline(std::cin,s))
        std::cout << edge_vision::is_valid_rtsp_uri("rtsp://[" + s + "]:554/live") << '\n';
}
''',
    "nms": r'''#include "edge_vision/inference_engine.hpp"
#include <iostream>
using namespace edge_vision;
int main() {
    int n,k; float t,c;
    while (std::cin>>n>>t>>c>>k) {
        std::vector<Detection> v(n);
        int id=0;
        for(auto& d:v) {
            d.label=std::to_string(id++);
            std::cin>>d.class_id>>d.confidence>>d.box.x>>d.box.y>>d.box.width>>d.box.height;
        }
        for(auto& d:apply_nms(v,t,c,k))
            std::cout<<d.label<<" "<<d.class_id<<" "<<d.confidence<<" "<<d.box.x<<" "<<d.box.y<<" "<<d.box.width<<" "<<d.box.height<<" ";
        std::cout<<'\n';
    }
}
'''}


def literals():
    cases = set()
    for _ in range(250):
        ip = ipaddress.IPv6Address(rng.getrandbits(128))
        s = str(ip)
        tail = str(ipaddress.IPv4Address(rng.getrandbits(32)))
        for val in (s, ip.exploded.upper(), "::"+s.split(":")[-1], "::ffff:"+tail,
                    s.rsplit(":",2)[0]+":"+tail, "1:2:3:4:5:6::"+tail):
            cases.add(val)
            idx = rng.randrange(len(val)+1)
            cases.add(val[:idx]+rng.choice((":","::","z",".","0000","+"))+val[idx:])
    for val in sorted(cases):
        try:
            ipaddress.IPv6Address(val)
            expected = [1]
        except ValueError:
            expected = [0]
        yield val, expected


def overlap(a,b):
    _,_,_,x,y,w,h = a
    _,_,_,u,v,s,t = b
    area = max(0,min(x+w,u+s)-max(x,u))*max(0,min(y+h,v+t)-max(y,v))
    return area/(w*h+s*t-area)


def boxes():
    # All generated coordinates are binary fractions, including ties.
    for _ in range(500):
        limit = rng.randint(1,7)
        t,c = rng.choice([0,.25,.5,1]), rng.choice([0,.5,.75])
        rows = []
        visible = []
        for i in range(rng.randint(2,24)):
            cls,score = rng.randrange(3),rng.randrange(5)/4
            x,y,w,h = (rng.randint(-4,12)/8 for j in range(4))
            rows.append([cls,score,x,y,w,h])
            left,top = max(x,0),max(y,0)
            width,height = min(1,x+w)-left,min(1,y+h)-top
            if min(width,height)>0 and score>=c:
                visible.append([i,cls,score,left,top,width,height])
        keep = []
        for a in sorted(visible,key=lambda row:-row[2]):
            if not any(a[1]==b[1] and overlap(a,b)>t for b in keep):
                keep.append(a)
                if len(keep)==limit:
                    break
        yield " ".join(map(str,[len(rows),t,c,limit]+sum(rows,[]))), sum(keep,[])


for name, samples in (("ipv6",list(literals())), ("nms",list(boxes()))):
    src = json.loads((root/name/"base/brief.json").read_bytes())["sources"][0]
    payload = "".join(line+"\n" for line,_ in samples).encode()
    for arm in sys.argv[1:]:
        trial = root/name/arm
        hashes = json.loads((root/name/("logs-"+arm)/"verified.json").read_bytes())
        assert hashlib.sha256((trial/src).read_bytes()).hexdigest()==hashes[src]
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path=Path(tmp)
            shutil.copytree(root/name/"base/include",path/"include")
            shutil.copyfile(trial/src,path/"unit.cpp")
            (path/"driver.cpp").write_bytes(drivers[name].encode())
            subprocess.run(["wsl.exe","--exec","g++","-std=c++17","-Iinclude","-pthread","-fsanitize=undefined",
                            "-fno-sanitize-recover=all","unit.cpp","driver.cpp","-o","probe"],cwd=path,check=True,timeout=120)
            data=subprocess.run(["wsl.exe","--exec","./probe"],input=payload,cwd=path,check=True,
                                stdout=subprocess.PIPE,timeout=30).stdout
        lines=data.decode().splitlines()
        errors=[dict(input=s,expected=e,actual=line) for (s,e),line in zip(samples,lines,strict=True)
                if list(map(float,line.split()))!=e]
        result=dict(task=name,arm=arm,count=len(samples),mismatches=len(errors),examples=errors[:3],
                    source=hashes[src],cases=hashlib.sha256(payload).hexdigest(),output=hashlib.sha256(data).hexdigest())
        print(json.dumps(result))
        (root/name/("probe-"+arm+".json")).write_text(json.dumps(result,indent=2)+"\n")

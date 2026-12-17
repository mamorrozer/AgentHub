"""Run from a trusted D:/AgentHub/dev/r19d copy, with WSL and Python 3.12."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

d=Path.cwd()
old=d.parent/"r19c"
raw=json.loads((old/"raw.json").read_bytes())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
probes={}
for n,src,driver in (
    ("ipv6","rtsp_source",'''#include "edge_vision/rtsp_source.hpp"
int main(){
 using edge_vision::is_valid_rtsp_uri;
 if(is_valid_rtsp_uri("rtsp://[::1]@host"))return 22;
 if(is_valid_rtsp_uri("rtsp://a]@[::1]"))return 22;
 if(!is_valid_rtsp_uri("rtsp://a%5D@[::1]/[a]"))return 22;
 return 0;
}'''),
    ("iou","inference_engine",'''#include "edge_vision/inference_engine.hpp"
#include <limits>
#include <cmath>
int main(){
 using namespace edge_vision;
 for(int e=-149;e<=127;++e){
   float w=std::ldexp(1.f,e);
   BoundingBox a{.5f,.5f,w,w},b{.5f,.5f,w,w/2};
   if(compute_iou(a,a)!=1)return 22;
   if(w/2>0 && (compute_iou(a,b)!=.5f||compute_iou(b,a)!=.5f))return 22;
 }
 return 0;
}''')):
    file="src/"+src+".cpp"
    row=raw["rows"][n]["w"]
    candidate=Path.home()/".agenthub-lean"/row["worker"]["run_id"]/"candidate"
    probes[n]={}
    for name,folder,hashes in (("candidate",candidate,row["candidate"]),
                               ("direct",old/n/"d",raw["rows"][n]["d"]["verified"]),
                               ("delegated",old/n/"w",row["verified"])):
        assert sha(folder/file)==hashes[file]
        with tempfile.TemporaryDirectory(dir=d) as tmp:
            tmp=Path(tmp)
            shutil.copytree(old/n/"base/include",tmp/"include")
            shutil.copyfile(folder/file,tmp/"impl.cpp")
            (tmp/"probe.cpp").write_text(driver)
            subprocess.run(["wsl.exe","--exec","g++","-std=c++17","-Iinclude","-pthread",
                            "-fsanitize=undefined","-fno-sanitize-recover=all","impl.cpp","probe.cpp","-o","probe"],
                           cwd=tmp,timeout=90,check=True,capture_output=True)
            r=subprocess.run(["wsl.exe","--exec","./probe"],cwd=tmp,capture_output=True,timeout=20)
            probes[n][name]=dict(code=r.returncode,source=sha(folder/file))
            assert r.returncode in (0,22)
print(json.dumps(probes,indent=2))

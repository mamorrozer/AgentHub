from pathlib import Path
import hashlib,json,shutil
root=Path(__file__).resolve().parent
hub=Path.cwd()
edge=Path('D:/AgentHub/edge-vision-rtsp-cpp')
cases={}
def case(key,mod,fn,level,goal,public,hidden):
    cpp=mod.endswith('.cpp')
    src='src/'+mod
    old='tests/test_public.'+mod.split('.')[-1]
    new=old.replace('public','new')
    path=root/key/'base'
    path.mkdir(parents=True)
    if cpp:
        for name in ('include','src','tests'):shutil.copytree(edge/name,path/name)
        shutil.copy(edge/'CMakeLists.txt',path)
        prefix='#include "edge_vision/'+mod.replace('.cpp','.hpp')+'"\n#include <limits>\n#include <cmath>\nusing namespace edge_vision;\nint main(){\n'
        pub=prefix+"return ("+public+") ? 0 : 1;\n}\n"
        oracle=prefix+hidden+'\nreturn 0;\n}\n'
    else:
        (path/'src').mkdir();(path/'tests').mkdir()
        shutil.copy(hub/'src/agenthub_orchestration'/mod,path/src)
        pub='import unittest\nimport '+mod[:-3]+' as m\nclass Public(unittest.TestCase):\n    def test_public(self):\n        '+public+'\n'
        oracle="import sys\nsys.path.insert(0,'src')\nimport "+mod[:-3]+" as m\n"+hidden+'\n'
    (path/old).write_bytes(pub.encode())
    (path.parent/'private').mkdir()
    (path.parent/'private'/('oracle'+Path(src).suffix)).write_bytes(oracle.encode())
    brief=dict(goal=goal+' Preserve other behavior and interfaces. Add compact independent regression tests.',sources=[src],regression=old,test=new)
    (path/'brief.json').write_bytes(json.dumps(brief).encode())
    for arm in ('d','w'):shutil.copytree(path,path.parent/arm)
    cases[key]=dict(symbol=fn,level=level,brief=brief,oracle=hashlib.sha256(oracle.encode()).hexdigest(),baseline={x.relative_to(path).as_posix():hashlib.sha256(x.read_bytes()).hexdigest() for x in path.rglob('*') if x.is_file()})
case('counter','lean_counters.py','windows','easy','windows must ignore a sample if cached_input_tokens exceeds input_tokens. Preserve legitimate zero counters, grouping, and invalid row handling.',"self.assertIsNone(m.windows([],2,3,1)['during_worker'])",'''
import json
def line(n,c):
 return json.dumps(dict(type="event_msg",timestamp="1970-01-01T00:00:02+00:00",payload=dict(type="token_count",info=dict(last_token_usage=dict(input_tokens=n,cached_input_tokens=c,output_tokens=0)))),separators=(',',':')).encode()
for n in range(8):
 for c in range(10):
  result=m.windows([line(n,c),line(0,0),line(True,0)],1,3,1)['during_worker']
  assert result['samples']==1+int(c<=n)
  assert result['input_tokens']==(n if c<=n else 0)
''')
case('focus','lean_focus.py','_functions','medium','For Python functions, focus must include all decorators, including multiline and async, start at first decorator with correct 1-based line, preserve ambiguity and clipping.',"""self.assertEqual(m.focus(dict(inputs={'src/a.py':'def f(): pass'},tasks=['src/a.py']),'f')['line'],1)""",'''
def check(text): return m.focus(dict(inputs={'src/a.py':text},tasks=['src/a.py']),'f')
for pre in ['','\\n','# c\\n\\n']:
 for dec in ['@d','@a\\n@b(2)','@d(\\n    3\\n)']:
  for kind in ['def','async def']:
   s=pre+dec+'\\n'+kind+' f():\\n    pass'
   r=check(s)
   assert r['line']==pre.count('\\n')+1 and r['snippet'].startswith(dec)
   assert check(s+'\\n'+s)['status']=='AMBIGUOUS'
assert check('@a\\n'*41+'def f(): pass')['clipped']
''')
case('pair','lean_compare.py','normalized_pair','medium','normalized_pair must reject invalid raw counters with ValueError. Validate uncached_plus_output and first_uncached_input as nonnegative exact ints with first <= total for both arms. Absent or null first still returns None. Keep valid cache normalization.',"self.assertIsNone(m.normalized_pair({},{}))",'''
def a(x,y):return dict(uncached_plus_output=x,first_uncached_input=y)
for x in range(7):
 for y in range(x+1):
  assert m.normalized_pair(a(x,y),a(9,3))==(x-y+max(y,3),6+max(y,3))
for bad in [a(-1,0),a(1,-1),a(True,0),a(1,True),a(1,2),a(1.5,0),a('1',1)]:
 for args in [(bad,a(2,1)),(a(2,1),bad)]:
  try:m.normalized_pair(*args)
  except ValueError:continue
  raise AssertionError()
''')
case('uri','rtsp_source.cpp','is_valid_rtsp_uri','easy','Reject more than one raw @ in the RTSP authority only. Preserve percent-encoded userinfo, IPv6, and @ in paths, queries and fragments.', 'is_valid_rtsp_uri("rtsp://camera/live")','''
for(auto s:{"rtsp://u@v@host","rtsp://u@@host:42","rtsps://a@b@[::1]/","rtsp://u@v@h?q=1"}) if(is_valid_rtsp_uri(s))return 22;
for(auto s:{"rtsp://u%40v@host:42","rtsps://u@[::1]","rtsp://u@h/?x=@@","rtsp://h#@@","rtsp://h/path@@","rtsp://h?x=@@","rtsp://u@h:12"}) if(!is_valid_rtsp_uri(s))return 22;
''')
case('box','inference_engine.cpp','unproject_letterbox_box','medium','Return the all-zero box from unproject_letterbox_box for any nonfinite box component or nonfinite scale. Preserve valid clipping and invalid dimensions.', 'unproject_letterbox_box({},{}).x==0', '''
LetterboxParams p{10,10,10,10,1,0,0};
BoundingBox b{.2f,.3f,.4f,.5f};
auto z=[](BoundingBox v){return v.x==0&&v.y==0&&v.width==0&&v.height==0;};
for(float f:{INFINITY,-INFINITY,NAN}){
 for(int i=0;i<5;++i){auto q=p;auto c=b;
 switch(i){case 0:q.scale=f;break;case 1:c.x=f;break;case 2:c.width=f;break;case 3:c.y=f;break;default:c.height=f;}
 if(!z(unproject_letterbox_box(c,q)))return 22;}}
auto v=unproject_letterbox_box(b,p);
if(std::fabs(v.width-.4f)>1e-5f||std::fabs(v.height-.5f)>1e-5f)return 22;
''')
case('iou','inference_engine.cpp','compute_iou','hard','Fix compute_iou for very small normalized boxes down to positive subnormal widths. Identical valid boxes even at nonzero origin must have IoU 1, tiny partial overlaps proportional. Preserve invalid and disjoint behavior. Avoid endpoint cancellation, underflow and overflow.', 'compute_iou({0,0,1,1},{0,0,1,1})==1', '''
for(int e=-149;e<=-2;++e){
 float w=std::ldexp(1.f,e);
 for(float x:{0.f,.25f,.5f}){
 BoundingBox a{x,x,w,w};BoundingBox b{x,x,2*w,w};
 if(compute_iou(a,a)!=1 || std::fabs(compute_iou(a,b)-.5f)>1e-5f || std::fabs(compute_iou(b,a)-.5f)>1e-5f)return 22;
 }
 BoundingBox a{0,0,2*w,2*w},b{w,0,2*w,2*w};
 if(std::fabs(compute_iou(a,b)-1.f/3)>1e-5f)return 22;
}
if(compute_iou({0,0,NAN,1},{0,0,1,1})!=0||compute_iou({0,0,0,1},{0,0,1,1})!=0)return 22;
''')
(root/'cases.json').write_text(json.dumps(cases,indent=2))

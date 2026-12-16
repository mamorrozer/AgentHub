"""Independent CTest mixed-log checks. Run against a source checkout, no model calls."""
from itertools import product
from pathlib import Path
import json
import runpy
import sys


def evaluate(root):
    compact=runpy.run_path(str(root/"src/agenthub_orchestration/lean_check.py"))["compact"]
    checks=0
    for a,b,mode,location,code,ansi in product(
            ((0,0),(1,0),(1,1),(13,2),(20,20),(1500,1)),((0,0),(6,0),(4,1),(1000,1000)),
            (("",0,0,0,0),("Ran 3 tests in 0.01s\nOK",3,0,0,0),
             ("Ran 4 tests in 0.01s\nFAILED (failures=1, errors=1)",4,1,0,1),
             ("=== 1 failed, 2 passed, 1 skipped in 1.0s ===",4,1,1,0),
             ("=== 3 skipped in 1.1s ===",3,0,3,0),
             ("=== 1 error in 0.01s ===",1,0,0,1)),
            range(3),(0,1),(False,True)):
        def ctest(pair):
            total,failed=pair
            if not total:
                return "No tests were found!!!"
            percent=round(100*(total-failed)/total)
            row=f"  {percent}% tests passed, {failed} tests failed out of {total}  "
            return f"\x1b[32m{row}\x1b[0m" if ansi else row
        text,extra,fail,skips,errors=mode
        segments=[ctest(a),ctest(b)]
        segments.insert(location,text)
        message="\r\n".join(segments)
        total=a[0]+b[0]+extra
        failed=a[1]+b[1]+fail
        status="FAILED" if code or errors or failed else ("NO_TESTS_RAN" if total<=skips else "PASS")
        row=compact(message,code)
        actual=tuple(row[k] for k in ("status","tests","failures","errors","skipped"))
        expected=(status,total,failed,errors,skips)
        if actual!=expected or row["raw_chars"]!=len(message) or row["summary_chars"]!=len(
                json.dumps(row,ensure_ascii=False,separators=(",",":"))):
            raise ValueError((message,actual,expected))
        checks+=1
    return checks


if __name__=="__main__":
    print("independent combinations",evaluate(Path(sys.argv[1])))

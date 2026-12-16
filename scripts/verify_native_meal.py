"""Opt-in one-launch Windows Kotlin smoke. Requires local Kotlin compiler and JDK."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from agenthub_orchestration.lean import run

MEAL = """fun isBookable(now: Long, openAt: Long?, cutoff: Long?, joined: Boolean): Boolean {
    return !joined && (cutoff == null || now <= cutoff)
}
"""
PUBLIC = """fun main() {
    check(!isBookable(1,2,5,false))
    check(isBookable(2,2,5,false))
    check(isBookable(4,2,5,false))
    check(!isBookable(5,2,5,false))
    check(!isBookable(3,2,5,true))
    check(isBookable(0,null,null,false))
    check(isBookable(0,null,1,false))
    check(isBookable(5,5,null,false))
    println("8 public passed")
}
"""
HIDDEN = """fun main() {
    val boundaries = listOf<Long?>(null, Long.MIN_VALUE, -4L, -2L, -1L, 0L, 1L, 2L, 4L, 10L, Long.MAX_VALUE)
    var total=0
    for(t in boundaries.filterNotNull()) for(a in boundaries) for(b in boundaries)
        for(j in listOf(false,true)) {
            val rejected = j || (a!=null && t<a) || (b!=null && t>=b)
            check(isBookable(t,a,b,j) != rejected)
            total++
        }
    check(total==2420)
    println("2420 hidden passed")
}
"""


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--java",required=True)
    parser.add_argument("--compiler-cp",required=True)
    parser.add_argument("--stdlib",required=True)
    parser.add_argument("--live",action="store_true")
    args=parser.parse_args()
    compile_cmd=[args.java,"-cp",args.compiler_cp,"org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
                 "-no-stdlib","-no-reflect","-cp",args.stdlib,"Meal.kt","MealTest.kt","Hidden.kt","-d","out"]
    execute=[args.java,"-cp","out;"+args.stdlib]
    script=("import subprocess\n"+
            "".join("subprocess.run("+repr(cmd)+",check=True)\n" for cmd in
                    (compile_cmd,execute+["MealTestKt"],execute+["HiddenKt"])))
    if not args.live:
        with tempfile.TemporaryDirectory() as tmp:
            for name,text in (("Meal.kt",MEAL.replace("!joined &&","!joined && (openAt==null || now>=openAt) &&")
                    .replace("now <= cutoff","now < cutoff")),("MealTest.kt",PUBLIC),("Hidden.kt",HIDDEN)):
                (Path(tmp)/name).write_text(text)
            subprocess.run([sys.executable,"-c",script],cwd=tmp,check=True)
        return
    folder=Path(tempfile.mkdtemp(prefix="run-",dir=Path.home()/".agenthub-lean"))
    job=dict(goal="修复 isBookable。已加入一律 false。未加入时仅在 openAt <= now < cutoff 为 true，null 对应端无界。",
             harness="native",mode="SINGLE",external_verification=True,
             workers=["doubao-dsflash"],baseline_test="MealTest.kt",max_repairs=0,
             leader_plan=dict(strategy="仅改函数体，保留签名",risks="边界和空值",acceptance="外部验收"),
             tasks={"Meal.kt":"编辑函数体，不运行任何命令"},
             inputs={"Meal.kt":MEAL,"MealTest.kt":PUBLIC,"Hidden.kt":HIDDEN,"verify.py":script},
             private_inputs=["Hidden.kt","verify.py"],check=[sys.executable,"verify.py"])
    result=run(folder,job,limit=1)
    print(json.dumps(result))
    if result["status"]!="CHECK_EXIT_ZERO":
        raise SystemExit(1)
    before=(folder/"attempts.json").read_bytes()
    subprocess.run([sys.executable,"-P","-m","agenthub_orchestration.lean","--resume",folder.name],check=True)
    if before!=(folder/"attempts.json").read_bytes():
        raise RuntimeError("unexpected second launch")


if __name__=="__main__":
    main()

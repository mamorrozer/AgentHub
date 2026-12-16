"""Small local job form for standalone, header-only C++17 modules."""
from pathlib import Path
import re


def expand(spec):
    if set(spec) != {"preset","goal","strategy","header","test"} or spec["preset"] != "cpp-header":
        raise ValueError("cpp-header requires only goal, strategy, header and test")
    header, test = spec["header"], spec["test"]
    for path, pattern in ((header,r"include/(?:[\w-]+/)*[\w-]+\.hpp"),
                          (test,r"tests/(?:[\w-]+/)*[\w-]+\.cpp")):
        if not isinstance(path,str) or not re.fullmatch(pattern,path,re.ASCII):
            raise ValueError("expected include/*.hpp and tests/*.cpp")
    if Path(test).exists():
        raise ValueError("cpp-header requires a new test file")
    flags = "g++ -std=c++17 -Wall -Wextra -Wpedantic -Wshadow -Werror -DNDEBUG -Iinclude "
    public = flags + test + " -o unit && ./unit"
    sanitize = " -fsanitize=undefined -fno-sanitize-recover=all "
    prefix = ["wsl.exe","--","bash","-c"]
    return dict(goal=spec["goal"], harness="native", workers=["doubao-dsflash"],
                leader_plan=dict(strategy=spec["strategy"], risks="保留旧接口和行为，拒绝无依据的改动",
                                 acceptance="WSL bash: " + public),
                native_timeout=540, max_repairs=1, read_files=[header],
                tasks={header:"实现需求",test:"新增独立测试程序，含 main，禁用 assert 时仍须有效"},
                check=prefix+[public+" && "+flags+sanitize+test+" -o ub && ./ub"],
                worker_acceptance=dict(min_cases=50, check=prefix+[
                    "g++ -std=c++17 -DNDEBUG -Iinclude"+sanitize+"acceptance.cpp -o ac && ./ac"]))

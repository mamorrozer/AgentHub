#!/usr/bin/env bash
# Source-only offline verification, no worker sessions or release dependencies.
set -euo pipefail
ulimit -c 0
repo=$(realpath "$1")
here=$(cd "$(dirname "$0")" && pwd)
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
flags=(-std=c++17 -Wall -Wextra -Werror -Wshadow -Wpedantic -pthread -DNDEBUG
       -Iinclude -Itests -fsanitize=undefined -fno-sanitize-recover=all)
for arm in original direct control focused; do
    mkdir "$d/$arm"
    cd "$d/$arm"
    git -C "$repo" archive f77120e7493f101e863652c9fcbcafc619319cf0 include/edge_vision/ring_buffer.hpp \
        tests/test_common.hpp tests/test_snapshot.cpp | tar -x
    if [[ $arm != original ]]; then
        tr -d '\r' <"$here/$arm.patch" | git apply --unidiff-zero -
    fi
    g++ "${flags[@]}" "$here/../queue-push/oracle.cpp" -o oracle
    rc=0
    timeout 30 ./oracle >oracle.log || rc=$?
    if [[ $arm == original ]]; then
        [[ $rc == 1 ]] && grep -qx 'TOTAL cases=147 failed=90' oracle.log || exit 1
    else
        [[ $rc == 0 ]] && grep -qx 'TOTAL cases=147 failed=0' oracle.log || exit 1
    fi
    g++ "${flags[@]}" tests/test_snapshot.cpp -o snapshot
    timeout 30 ./snapshot >snapshot.log
    echo "$arm $(tail -1 oracle.log)"
    for suite in direct control focused; do
        cp "$here/${suite}_test.cpp" tests/test_push_exception.cpp
        g++ "${flags[@]}" tests/test_push_exception.cpp -o unit
        rc=0
        timeout 20 ./unit >log 2>&1 || rc=$?
        if [[ $arm == original ]]; then
            [[ $rc == 134 || $rc == 1 ]] && grep -Eq '^\[FAIL\] tests/test_push_exception.cpp:[1-9][0-9]* expected ' log || { tail -4 log; exit 1; }
        else
            [[ $rc == 0 ]] || { tail -4 log; exit 1; }
        fi
        echo "$arm/$suite exit=$rc"
    done
done

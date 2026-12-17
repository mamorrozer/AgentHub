#!/usr/bin/env bash
set -euo pipefail
ulimit -c 0
repo=$(realpath "$1")
here=$(cd "$(dirname "$0")" && pwd)
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
for arm in original direct delegated; do
    dir="$d/$arm"
    mkdir "$dir"
    git -C "$repo" archive f77120e7493f101e863652c9fcbcafc619319cf0 include/edge_vision/ring_buffer.hpp tests/test_common.hpp | tar -C "$dir" -x
    if [[ "$arm" != original ]]; then
        tr -d '\r' < "$here/$arm.patch" | git -C "$dir" apply --unidiff-zero -
    fi
    cd "$dir"
    flags=(-std=c++17 -DNDEBUG -Wall -Wextra -Wpedantic -Wshadow -Werror -pthread -Iinclude -Itests -fsanitize=undefined -fno-sanitize-recover=all)
    g++ "${flags[@]}" "$here/oracle.cpp" -o oracle
    rc=0
    timeout 25 ./oracle > result || rc=$?
    echo "$arm $(tail -1 result)"
    if [[ "$arm" == original ]]; then
        [[ "$rc" == 1 ]] && grep -qx 'TOTAL cases=147 failed=90' result || exit 1
    else
        [[ "$rc" == 0 ]] && grep -qx 'TOTAL cases=147 failed=0' result || exit 1
    fi
    for suite in direct delegated repeat_direct repeat_delegated; do
        g++ "${flags[@]}" "$here/${suite}_test.cpp" -o unit
        rc=0
        timeout 20 ./unit > log 2>&1 || rc=$?
        if [[ "$arm" == original ]]; then
            [[ "$rc" == 134 ]] && grep -q '^\[FAIL\].* expected ' log || { tail -3 log; exit 1; }
        else
            [[ "$rc" == 0 ]] || { tail -3 log; exit 1; }
        fi
        echo "  $suite test exit=$rc"
    done
done

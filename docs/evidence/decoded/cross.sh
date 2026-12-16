#!/usr/bin/env bash
# Inputs are the baseline, direct and delegated source trees.
set -euo pipefail
base=$(realpath "$1")
a=$(realpath "$2")
b=$(realpath "$3")
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
ulimit -c 0
for root in "$base" "$a" "$b"; do
    cd "$root"
    flags=(-std=c++17 -Wall -Wextra -Wshadow -Wpedantic -Werror -Iinclude -Itests -pthread -DNDEBUG -fsanitize=undefined -fno-sanitize-recover=all)
    g++ "${flags[@]}" -c src/metrics.cpp -o "$tmp/metrics.o"
    if [[ $root == "$base" ]]; then
        python3 "$here/oracle.py" . --baseline
    else
        python3 "$here/oracle.py" .
    fi
    for test in "$a/tests/test_decoded.cpp" "$b/tests/test_decoded.cpp" tests/test_stream_health.cpp; do
        g++ "${flags[@]}" "$tmp/metrics.o" "$test" -o "$tmp/check"
        status=0
        timeout 10 "$tmp/check" >"$tmp/log" 2>&1 || status=$?
        if [[ $root == "$base" && $test != tests/test_stream_health.cpp ]]; then
            # Compilation, timeout or an unrelated crash cannot prove the old bug.
            [[ $status == 134 || $status == 1 ]]
            grep -q '\[FAIL\]' "$tmp/log"
            echo "old version rejected by assertion"
        elif [[ $status != 0 ]]; then
            head -c 400 "$tmp/log"
            exit 1
        fi
    done
    echo "checked $(basename "$root")"
done

#!/usr/bin/env bash
set -euo pipefail
base=$(cd "$(dirname "$0")" && pwd)
direct=$(realpath "$1")
worker=$(realpath "$2")
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for source in "$direct" "$worker"; do
    cd "$source"
    echo "Testing $(basename "$source")"
    flags=(-std=c++17 -Iinclude -Itests -pthread -O2 -Wall -Wextra -Wshadow -Wpedantic -Werror -DNDEBUG -fsanitize=undefined -fno-sanitize-recover=all)
    g++ "${flags[@]}" -c src/metrics.cpp -o "$tmp/metrics.o"
    for test in "$base/oracle.cpp" tests/test_stream_health.cpp "$worker/tests/test_alarm.cpp" "$direct/tests/test_alarm.cpp"; do
        g++ "${flags[@]}" "$tmp/metrics.o" "$test" -o "$tmp/test"
        timeout 20 "$tmp/test"
    done
    echo '4/4 suites passed'
done

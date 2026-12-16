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
    python3 "$base/oracle.py"
    for test in tests/test_flow.cpp "$worker/tests/test_rates.cpp" "$direct/tests/test_rates.cpp"; do
        g++ -std=c++17 -Iinclude -Itests -pthread -Wall -Wextra -Wshadow -Wpedantic -Werror -DNDEBUG \
          -fsanitize=undefined -fno-sanitize-recover=all src/metrics.cpp "$test" -o "$tmp/test"
        timeout 20 "$tmp/test"
    done
    echo '3/3 suites passed'
done

#!/usr/bin/env bash
set -euo pipefail
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
here=$(cd "$(dirname "$0")" && pwd)
git show c3c3bcc:include/edge_vision/ring_buffer.hpp > "$dir/old.hpp"
mkdir -p "$dir/edge_vision"
cp "$dir/old.hpp" "$dir/edge_vision/ring_buffer.hpp"
flags=(-std=c++17 -pthread -O1 -Wall -Wextra -Wshadow -Werror -Wpedantic -DNDEBUG -fsanitize=address,undefined -fno-sanitize-recover=all -no-pie)
g++ "${flags[@]}" -I"$dir" "$here/oracle.cpp" -o "$dir/old"
timeout 10 "$dir/old"
if [[ ${1:-} != old ]]; then
    g++ "${flags[@]}" -DCHECK_SNAPSHOT -Iinclude "$here/oracle.cpp" -o "$dir/current"
    for i in 1 2 3; do timeout 30 "$dir/current"; done
fi

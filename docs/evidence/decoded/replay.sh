#!/usr/bin/env bash
set -euo pipefail
repo=$(realpath "$1")
here=$(cd "$(dirname "$0")" && pwd)
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
for arm in original direct delegated; do
    dest="$out/$arm"
    mkdir -p "$dest"
    rev=d54f12962acc99ea8da318f99a55ba1c40090942
    if [[ $arm == delegated ]]; then rev=f77120e7493f101e863652c9fcbcafc619319cf0; fi
    git -C "$repo" archive "$rev" CMakeLists.txt include/edge_vision/{types,metrics,stream_health}.hpp \
      tests/test_common.hpp src/metrics.cpp tests/test_stream_health.cpp | tar -xC "$dest"
    if [[ $arm == direct ]]; then
        tr -d '\r' <"$here/direct.patch" | git -C "$dest" apply --unidiff-zero -
        cp "$here/direct_test.cpp" "$dest/tests/test_decoded.cpp"
    elif [[ $arm == delegated ]]; then
        git -C "$repo" show "$rev:tests/test_decoded.cpp" > "$dest/tests/test_decoded.cpp"
    fi
done
cmp "$out/direct/CMakeLists.txt" "$out/delegated/CMakeLists.txt"
bash "$here/cross.sh" "$out/original" "$out/direct" "$out/delegated"

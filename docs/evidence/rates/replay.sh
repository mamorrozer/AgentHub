#!/usr/bin/env bash
# Requires git history of edge-vision-rtsp-cpp, g++ and Python. No worker calls.
set -euo pipefail
repo=$(realpath "$1")
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
for job in rates alarm; do
    case $job in
      rates) base=50263748c777c6e5340bf7feaa7aa59cb900f79b; commit=22c7feafe201483420aa459e68f36007ae0c92bb; old=flow;;
      alarm) base=22c7feafe201483420aa459e68f36007ae0c92bb; commit=c3c3bccbe8a60f93003e59641d8845745788a61e; old=stream_health;;
    esac
    data="$here/../$job"
    for arm in direct worker; do
        root="$tmp/$job/$arm"
        mkdir -p "$root"
        rev=$base
        if [[ $arm == worker ]]; then rev=$commit; fi
        git -C "$repo" archive "$rev" include/edge_vision/{types,metrics,stream_health}.hpp \
            src/metrics.cpp tests/test_common.hpp "tests/test_$old.cpp" | tar -xC "$root"
        if [[ $arm == direct ]]; then
            tr -d '\r' <"$data/direct.patch" | git -C "$root" apply --unidiff-zero -
            cp "$data/direct_test.cpp" "$root/tests/test_$job.cpp"
        else
            git -C "$repo" show "$rev:tests/test_$job.cpp" >"$root/tests/test_$job.cpp"
        fi
    done
    bash "$data/cross.sh" "$tmp/$job/direct" "$tmp/$job/worker"
done

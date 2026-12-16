#!/usr/bin/env bash
set -euo pipefail
export LD_LIBRARY_PATH="$PWD/third_party/ffmpeg/lib:$PWD/third_party/onnxruntime/lib:${LD_LIBRARY_PATH:-}"
dir=$(mktemp -d)
trap 'rm -rf "$dir"' EXIT
kind=${1:-release}
flags=(-DCMAKE_BUILD_TYPE=Release)
if [[ $kind == sanitize ]]; then
    flags=(-DCMAKE_BUILD_TYPE=Debug -DEDGE_VISION_ENABLE_SANITIZERS=ON -DCMAKE_CXX_FLAGS=-fno-pie -DCMAKE_EXE_LINKER_FLAGS=-no-pie)
    export ASAN_OPTIONS=detect_leaks=1:halt_on_error=1 UBSAN_OPTIONS=halt_on_error=1
fi
cmake -S . -B "$dir" -DEDGE_VISION_WERROR=ON "${flags[@]}"
cmake --build "$dir" -j4
ctest --test-dir "$dir" -N >"$dir/registered"
grep -q ': test_rates$' "$dir/registered"
for name in test_alarm test_snapshot; do
    if [[ -f tests/$name.cpp ]]; then
        grep -q ": $name$" "$dir/registered"
    fi
done
check() {
    ctest --test-dir "$dir" --timeout 60 --no-tests=error -V "$@" | tee "$dir/log"
    if grep -Eiq '\[SKIP\]|Not Run|\*\*\*Skipped' "$dir/log"; then exit 2; fi
}
if [[ $kind == sanitize && ${2:-} == known-ort ]]; then
    check -E '^test_onnx_detector$'
    echo 'leak:libonnxruntime.so.1' >"$dir/ort.supp"
    LSAN_OPTIONS=suppressions="$dir/ort.supp" check -R '^test_onnx_detector$'
else
    check
fi

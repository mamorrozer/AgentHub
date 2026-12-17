#!/usr/bin/env bash
set -euo pipefail
deps=${1:-/mnt/d/Projects/edge-vision-rtsp-cpp/third_party}
export LD_LIBRARY_PATH="$deps/ffmpeg/lib:$deps/onnxruntime/lib:${LD_LIBRARY_PATH:-}"
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
cmake -S . -B "$d" -DCMAKE_BUILD_TYPE=Release -DEDGE_VISION_WERROR=ON \
    -DONNXRUNTIME_ROOT="$deps/onnxruntime" -DFFMPEG_ROOT="$deps/ffmpeg" -DSTB_INCLUDE_DIR="$deps/stb"
cmake --build "$d" -j4
ctest --test-dir "$d" --timeout 60 -V --no-tests=error | tee "$d/ctest.log"
if grep -Eiq '\[SKIP\]|Not Run|\*\*\*Skipped' "$d/ctest.log"; then exit 2; fi
grep -Eq 'Test +#[0-9]+: test_push_exception +[. ]+Passed' "$d/ctest.log"
grep -Eq 'Test +#[0-9]+: test_snapshot +[. ]+Passed' "$d/ctest.log"

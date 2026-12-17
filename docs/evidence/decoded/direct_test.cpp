#include "edge_vision/metrics.hpp"
#include "edge_vision/stream_health.hpp"
#include "test_common.hpp"

#include <limits>
#include <string>

using namespace edge_vision;

static void expect_decoded(uint64_t captured, uint64_t skipped, const std::string& decoded) {
    PipelineMetrics m{};
    m.frames_captured = captured;
    m.frames_skipped = skipped;
    m.target_fps = 25;
    m.input_fps = 29.5;
    m.last_stop_latency_us = 73;

    const std::string expected =
        "{\"target_fps\":25,\"input_fps\":29.5,\"frames_decoded\":" + decoded +
        ",\"frames_skipped\":" + std::to_string(skipped) +
        ",\"frames_admitted\":" + std::to_string(captured) +
        ",\"queue_evictions\":0,\"frames_inferred\":0,\"health\":\"" +
        std::string(stream_health(m)) + "\",\"last_stop_latency_us\":73}";
    EV_ASSERT_EQ(metrics_json(m), expected);
}

int main() {
    constexpr uint64_t limit = std::numeric_limits<uint64_t>::max();
    expect_decoded(0, 0, "0");
    expect_decoded(17, 8, "25");
    expect_decoded(0, limit, "18446744073709551615");
    expect_decoded(limit - 1, 1, "18446744073709551615");
    expect_decoded(limit, 1, "18446744073709551616");
    expect_decoded(1, limit, "18446744073709551616");
    expect_decoded(limit, 5, "18446744073709551620");
    expect_decoded(limit - 1, limit - 1, "36893488147419103228");
    expect_decoded(limit, limit, "36893488147419103230");
    return 0;
}

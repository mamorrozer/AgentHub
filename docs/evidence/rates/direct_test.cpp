#include "edge_vision/metrics.hpp"
#include "test_common.hpp"

#include <limits>
#include <locale>

using namespace edge_vision;

namespace {

struct GroupedPunct : std::numpunct<char> {
    std::string do_grouping() const override { return "\3"; }
};

PipelineMetrics snapshot(uint64_t captured, uint64_t inferred) {
    PipelineMetrics metrics{};
    metrics.frames_captured = captured;
    metrics.frames_inferred = inferred;
    return metrics;
}

void expect_rates(const PipelineMetrics& prev, const PipelineMetrics& now,
                  uint64_t elapsed_us, bool valid, uint64_t capture,
                  uint64_t inference) {
    const auto actual = window_rates_json(prev, now, elapsed_us);
    const auto expected = std::string("{\"valid\":") + (valid ? "true" : "false") +
                          ",\"capture_mfps\":" + std::to_string(capture) +
                          ",\"inference_mfps\":" + std::to_string(inference) + "}";
    if (actual != expected) {
        std::cerr << "actual: " << actual << "\nexpected: " << expected << '\n';
    }
    EV_ASSERT_EQ(actual, expected);
}

}  // namespace

int main() {
    const auto prev = snapshot(10, 20);
    expect_rates(prev, prev, 1, true, 0, 0);
    expect_rates(prev, snapshot(25, 24), 500'000, true, 30'000, 8'000);
    expect_rates(prev, snapshot(11, 22), 3, true, 333'333'333, 666'666'666);
    expect_rates(prev, snapshot(11, 21), 0, false, 0, 0);
    expect_rates(prev, snapshot(9, 21), 1, false, 0, 0);
    expect_rates(prev, snapshot(11, 19), 1, false, 0, 0);

    auto before = prev;
    before.frames_dropped = before.frames_skipped = before.frames_encoded = 9;
    before.sink_frames_dropped = before.reconnect_count = before.detections_total = 1;
    auto after = snapshot(10, 21);
    after.permanent_failure = true;
    after.state = PipelineState::FailedPermanent;
    expect_rates(before, after, 1'000'000, true, 0, 1'000);

    constexpr uint64_t max = std::numeric_limits<uint64_t>::max();
    constexpr uint64_t scale = 1'000'000'000;
    const auto full = snapshot(max, max - 1);
    expect_rates(snapshot(max - 2, max - 1), full, 1, true, 2 * scale, 0);
    expect_rates({}, full, max, true, scale, scale - 1);
    expect_rates({}, snapshot(max / 2, max / 2 + 1), max, true,
                 scale / 2 - 1, scale / 2);
    expect_rates({}, snapshot(max / scale, max / scale + 1), max, true, 0, 1);

    // Saturation can occur in either the whole or fractional contribution.
    expect_rates({}, snapshot(max, 1), 1, true, max, scale);
    expect_rates({}, snapshot(max / 2, max / 2 + 1), scale / 2, true, max - 1, max);
    const auto original = std::locale::global(
        std::locale(std::locale::classic(), new GroupedPunct));
    expect_rates({}, full, scale, true, max, max - 1);
    std::locale::global(original);
}

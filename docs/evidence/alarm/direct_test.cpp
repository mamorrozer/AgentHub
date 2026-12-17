#include "edge_vision/stream_health.hpp"
#include "test_common.hpp"

using namespace edge_vision;

int main() {
    WindowAlarm alarm;
    const WindowAlarm& view = alarm;
    const PipelineMetrics prev = [] {
        PipelineMetrics m{};
        m.frames_captured = 100;
        m.frames_inferred = 80;
        m.frames_dropped = 10;
        return m;
    }();
    static_assert(noexcept(alarm.update(prev, prev)));
    static_assert(noexcept(view.active()));
    static_assert(noexcept(alarm.reset()));
    EV_ASSERT_TRUE(!view.active());

    auto ok = prev;
    ok.frames_captured += 20;
    ok.frames_inferred += 19;
    auto degraded = ok;
    ++degraded.frames_dropped;
    auto missing = prev;
    ++missing.frames_captured;
    auto regressed = prev;
    --regressed.frames_inferred;
    auto reconnecting = regressed;
    reconnecting.state = PipelineState::Reconnecting;
    auto failed = reconnecting;
    failed.permanent_failure = true;
    const auto& idle = prev;

    const auto step = [&](const PipelineMetrics& now, bool expected) {
        EV_ASSERT_EQ(alarm.update(prev, now), expected);
        EV_ASSERT_EQ(view.active(), expected);
    };

    // A mixed run counts across warning types, even with a reconnect regression.
    step(degraded, false);
    step(missing, false);
    step(reconnecting, true);
    step(ok, true);
    step(idle, true);
    step(ok, true);
    step(degraded, true);
    step(ok, true);
    step(ok, false);

    step(missing, false);
    step(missing, false);
    step(idle, false);
    step(degraded, false);
    step(degraded, false);
    step(ok, false);
    step(reconnecting, false);
    step(reconnecting, false);
    step(regressed, false);
    step(missing, false);
    step(missing, false);
    step(missing, true);
    step(regressed, false);

    step(failed, true);
    step(ok, true);
    step(failed, true);
    step(ok, true);
    step(ok, false);
    failed = prev;
    failed.state = PipelineState::FailedPermanent;
    step(failed, true);
    WindowAlarm other;
    EV_ASSERT_TRUE(!other.active());
    alarm.reset();
    EV_ASSERT_TRUE(!view.active());
    step(degraded, false);
    step(degraded, false);
    alarm.reset();
    step(degraded, false);
    step(degraded, false);
    for (int i = 0; i < 100000; ++i) step(degraded, true);
    step(ok, true);
    for (int i = 0; i < 100000; ++i) step(ok, false);
    step(reconnecting, false);
    step(reconnecting, false);
    step(reconnecting, true);
    EV_ASSERT_TRUE(!other.active());
}

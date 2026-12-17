#include "edge_vision/ring_buffer.hpp"
#include "test_common.hpp"

#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <utility>
#include <vector>

namespace {

using edge_vision::BoundedDropOldestQueue;

struct Boom : std::runtime_error {
    explicit Boom(const char* msg) : std::runtime_error(msg) {}
};

// Type whose move constructor can be armed to throw. Only move operations are
// available so the queue must stay compatible with move-only elements.
struct Throwing {
    static bool armed;
    static int live;
    static int moves;
    static int armed_throws;

    explicit Throwing(int v) : value(v) { ++live; }
    Throwing(const Throwing&) = delete;
    Throwing& operator=(const Throwing&) = delete;
    Throwing(Throwing&& other) : value(other.value) {
        if (armed) {
            armed = false;
            ++armed_throws;
            throw Boom("move failed");
        }
        ++moves;
        ++live;
    }
    Throwing& operator=(Throwing&& other) {
        if (this != &other) {
            value = other.value;
            ++moves;
        }
        return *this;
    }
    ~Throwing() { --live; }

    int value;
};

bool Throwing::armed = false;
int Throwing::live = 0;
int Throwing::moves = 0;
int Throwing::armed_throws = 0;

void reset_throwing() {
    Throwing::armed = false;
    Throwing::live = 0;
    Throwing::moves = 0;
    Throwing::armed_throws = 0;
}

void check_snapshot(const BoundedDropOldestQueue<Throwing>::Snapshot& s,
                    std::size_t size,
                    std::size_t capacity,
                    std::size_t high_watermark,
                    uint64_t pushed_count,
                    uint64_t dropped_count,
                    bool closed) {
    EV_ASSERT_EQ(s.size, size);
    EV_ASSERT_EQ(s.capacity, capacity);
    EV_ASSERT_EQ(s.high_watermark, high_watermark);
    EV_ASSERT_EQ(s.pushed_count, pushed_count);
    EV_ASSERT_EQ(s.dropped_count, dropped_count);
    EV_ASSERT_EQ(s.closed, closed);
}

std::vector<int> drain(BoundedDropOldestQueue<Throwing>& q) {
    std::vector<int> values;
    // Queue has no default-constructible element, so pop_for/try_pop need a
    // movable placeholder; Throwing has no default ctor, use an explicit one.
    while (true) {
        Throwing out(0);
        if (!q.try_pop(out)) {
            break;
        }
        values.push_back(out.value);
    }
    return values;
}

void test_full_queue_failed_push_preserves_everything() {
    reset_throwing();
    {
        BoundedDropOldestQueue<Throwing> q(3);
        EV_ASSERT_TRUE(q.push(Throwing(1)));
        EV_ASSERT_TRUE(q.push(Throwing(2)));
        EV_ASSERT_TRUE(q.push(Throwing(3)));
        check_snapshot(q.snapshot(), 3, 3, 3, 3, 0, false);
        const int live_before = Throwing::live;
        const int moves_before = Throwing::moves;

        bool evicted = true;
        Throwing::armed = true;
        bool caught = false;
        std::string message;
        try {
            // Prvalue argument: the only move performed inside push is the one
            // into the queue's internal storage, which throws.
            q.push(Throwing(4), &evicted);
        } catch (const Boom& e) {
            caught = true;
            message = e.what();
        }
        EV_ASSERT_TRUE(caught);
        EV_ASSERT_EQ(message, std::string("move failed"));
        EV_ASSERT_EQ(Throwing::armed_throws, 1);

        // evicted_out must be reset to false because nothing was evicted.
        EV_ASSERT_EQ(evicted, false);
        // All snapshot statistics and contents must be exactly unchanged.
        check_snapshot(q.snapshot(), 3, 3, 3, 3, 0, false);
        EV_ASSERT_EQ(q.size(), static_cast<std::size_t>(3));
        EV_ASSERT_EQ(q.pushed_count(), static_cast<uint64_t>(3));
        EV_ASSERT_EQ(q.dropped_count(), static_cast<uint64_t>(0));
        EV_ASSERT_EQ(q.high_watermark(), static_cast<std::size_t>(3));
        EV_ASSERT_EQ(q.is_closed(), false);
        EV_ASSERT_EQ(Throwing::live, live_before);
        EV_ASSERT_EQ(Throwing::moves, moves_before);

        const std::vector<int> remaining = drain(q);
        EV_ASSERT_EQ(remaining.size(), static_cast<std::size_t>(3));
        EV_ASSERT_EQ(remaining[0], 1);
        EV_ASSERT_EQ(remaining[1], 2);
        EV_ASSERT_EQ(remaining[2], 3);
        check_snapshot(q.snapshot(), 0, 3, 3, 3, 0, false);
    }
    EV_ASSERT_EQ(Throwing::live, 0);
}

void test_full_queue_after_evictions_failed_push_preserves_counters() {
    reset_throwing();
    {
        BoundedDropOldestQueue<Throwing> q(2);
        EV_ASSERT_TRUE(q.push(Throwing(1)));
        EV_ASSERT_TRUE(q.push(Throwing(2)));
        bool evicted = false;
        EV_ASSERT_TRUE(q.push(Throwing(3), &evicted));
        EV_ASSERT_TRUE(evicted);
        check_snapshot(q.snapshot(), 2, 2, 2, 3, 1, false);
        const int live_before = Throwing::live;

        evicted = true;
        Throwing::armed = true;
        bool caught = false;
        try {
            q.push(Throwing(4), &evicted);
        } catch (const Boom&) {
            caught = true;
        }
        EV_ASSERT_TRUE(caught);
        EV_ASSERT_EQ(evicted, false);
        // The previous eviction (1) must still count; no new eviction happened.
        check_snapshot(q.snapshot(), 2, 2, 2, 3, 1, false);
        EV_ASSERT_EQ(Throwing::live, live_before);

        const std::vector<int> remaining = drain(q);
        EV_ASSERT_EQ(remaining.size(), static_cast<std::size_t>(2));
        EV_ASSERT_EQ(remaining[0], 2);
        EV_ASSERT_EQ(remaining[1], 3);
        check_snapshot(q.snapshot(), 0, 2, 2, 3, 1, false);

        // A subsequent successful push behaves normally and evicts the oldest.
        evicted = false;
        EV_ASSERT_TRUE(q.push(Throwing(5), &evicted));
        EV_ASSERT_TRUE(!evicted);
        EV_ASSERT_TRUE(q.push(Throwing(6), &evicted));
        EV_ASSERT_TRUE(!evicted);
        EV_ASSERT_TRUE(q.push(Throwing(7), &evicted));
        EV_ASSERT_TRUE(evicted);
        check_snapshot(q.snapshot(), 2, 2, 2, 6, 2, false);
        std::vector<int> after_recovery = drain(q);
        EV_ASSERT_EQ(after_recovery.size(), static_cast<std::size_t>(2));
        EV_ASSERT_EQ(after_recovery[0], 6);
        EV_ASSERT_EQ(after_recovery[1], 7);
    }
    EV_ASSERT_EQ(Throwing::live, 0);
}

void test_repeated_failures_then_recovery() {
    reset_throwing();
    {
        BoundedDropOldestQueue<Throwing> q(1);
        EV_ASSERT_TRUE(q.push(Throwing(10)));
        for (int i = 0; i < 3; ++i) {
            bool evicted = true;
            Throwing::armed = true;
            bool caught = false;
            try {
                q.push(Throwing(100 + i), &evicted);
            } catch (const Boom&) {
                caught = true;
            }
            EV_ASSERT_TRUE(caught);
            EV_ASSERT_EQ(evicted, false);
            check_snapshot(q.snapshot(), 1, 1, 1, 1, 0, false);
        }
        EV_ASSERT_EQ(Throwing::armed_throws, 3);

        bool evicted = false;
        EV_ASSERT_TRUE(q.push(Throwing(11), &evicted));
        EV_ASSERT_TRUE(evicted);
        check_snapshot(q.snapshot(), 1, 1, 1, 2, 1, false);
        const std::vector<int> remaining = drain(q);
        EV_ASSERT_EQ(remaining.size(), static_cast<std::size_t>(1));
        EV_ASSERT_EQ(remaining[0], 11);
    }
    EV_ASSERT_EQ(Throwing::live, 0);
}

void test_non_full_failed_push_preserves_contents() {
    reset_throwing();
    {
        BoundedDropOldestQueue<Throwing> q(4);
        EV_ASSERT_TRUE(q.push(Throwing(7)));
        bool evicted = true;
        Throwing::armed = true;
        bool caught = false;
        try {
            q.push(Throwing(8), &evicted);
        } catch (const Boom&) {
            caught = true;
        }
        EV_ASSERT_TRUE(caught);
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 1, 4, 1, 1, 0, false);
        const std::vector<int> remaining = drain(q);
        EV_ASSERT_EQ(remaining.size(), static_cast<std::size_t>(1));
        EV_ASSERT_EQ(remaining[0], 7);
    }
    EV_ASSERT_EQ(Throwing::live, 0);
}

void test_closed_failed_push_is_rejected_without_construction() {
    reset_throwing();
    {
        BoundedDropOldestQueue<Throwing> q(2);
        EV_ASSERT_TRUE(q.push(Throwing(1)));
        EV_ASSERT_TRUE(q.push(Throwing(2)));
        q.close();
        bool evicted = true;
        Throwing::armed = true;
        // Closed queue returns false before touching the element; even an armed
        // throwing move must not be reached.
        EV_ASSERT_TRUE(!q.push(Throwing(3), &evicted));
        EV_ASSERT_TRUE(!evicted);
        EV_ASSERT_EQ(Throwing::armed, true);
        EV_ASSERT_EQ(Throwing::armed_throws, 0);
        check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, true);

        q.reset();
        check_snapshot(q.snapshot(), 0, 2, 0, 0, 0, false);
        const std::vector<int> remaining = drain(q);
        EV_ASSERT_EQ(remaining.size(), static_cast<std::size_t>(0));
    }
    EV_ASSERT_EQ(Throwing::live, 0);
}

void test_push_still_works_without_evicted_out() {
    reset_throwing();
    {
        BoundedDropOldestQueue<Throwing> q(2);
        EV_ASSERT_TRUE(q.push(Throwing(1)));
        EV_ASSERT_TRUE(q.push(Throwing(2)));
        Throwing::armed = true;
        bool caught = false;
        try {
            q.push(Throwing(3));
        } catch (const Boom&) {
            caught = true;
        }
        EV_ASSERT_TRUE(caught);
        check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, false);
        EV_ASSERT_TRUE(q.push(Throwing(4)));
        check_snapshot(q.snapshot(), 2, 2, 2, 3, 1, false);
        const std::vector<int> remaining = drain(q);
        EV_ASSERT_EQ(remaining.size(), static_cast<std::size_t>(2));
        EV_ASSERT_EQ(remaining[0], 2);
        EV_ASSERT_EQ(remaining[1], 4);
    }
    EV_ASSERT_EQ(Throwing::live, 0);
}

void test_throwing_type_is_move_only() {
    static_assert(!std::is_copy_constructible<Throwing>::value,
                  "Throwing must be move-only");
    static_assert(std::is_move_constructible<Throwing>::value,
                  "Throwing must be movable");
    static_assert(std::is_same<decltype(std::declval<BoundedDropOldestQueue<Throwing>&>()
                                          .push(std::declval<Throwing>(), nullptr)),
                               bool>::value,
                  "push interface must be preserved");
}

}  // namespace

int main() {
    test_throwing_type_is_move_only();
    test_full_queue_failed_push_preserves_everything();
    test_full_queue_after_evictions_failed_push_preserves_counters();
    test_repeated_failures_then_recovery();
    test_non_full_failed_push_preserves_contents();
    test_closed_failed_push_is_rejected_without_construction();
    test_push_still_works_without_evicted_out();
    return 0;
}
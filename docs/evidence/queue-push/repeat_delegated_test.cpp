#include "edge_vision/ring_buffer.hpp"
#include "test_common.hpp"

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <utility>

namespace {

using edge_vision::BoundedDropOldestQueue;

struct PushFailure {
    int value;
};

struct MoveBomb {
    static int live;
    static int moves;
    static int throws;

    int value;
    bool armed;

    explicit MoveBomb(int v, bool arm = false) : value(v), armed(arm) { ++live; }
    MoveBomb(const MoveBomb&) = delete;
    MoveBomb& operator=(const MoveBomb&) = delete;

    MoveBomb(MoveBomb&& other) : value(other.value), armed(other.armed) {
        if (armed) {
            ++throws;
            throw PushFailure{other.value};
        }
        ++moves;
        ++live;
    }

    MoveBomb& operator=(MoveBomb&& other) {
        if (this != &other) {
            value = other.value;
            armed = other.armed;
            ++moves;
        }
        return *this;
    }

    ~MoveBomb() { --live; }
};

int MoveBomb::live = 0;
int MoveBomb::moves = 0;
int MoveBomb::throws = 0;

void check_snapshot(const BoundedDropOldestQueue<MoveBomb>::Snapshot& s,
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

int pop_value(BoundedDropOldestQueue<MoveBomb>& q) {
    MoveBomb out(0);
    EV_ASSERT_TRUE(q.try_pop(out));
    return out.value;
}

void expect_throw_value(BoundedDropOldestQueue<MoveBomb>& q,
                        int item_value,
                        bool* evicted) {
    bool caught = false;
    int caught_value = -1;
    try {
        q.push(MoveBomb(item_value, true), evicted);
    } catch (const PushFailure& e) {
        caught = true;
        caught_value = e.value;
    } catch (...) {
        EV_ASSERT_TRUE(false);
    }
    EV_ASSERT_TRUE(caught);
    EV_ASSERT_EQ(caught_value, item_value);
}

void test_empty_throw_then_success() {
    MoveBomb::live = 0;
    MoveBomb::moves = 0;
    MoveBomb::throws = 0;
    {
        BoundedDropOldestQueue<MoveBomb> q(3);
        bool evicted = true;
        expect_throw_value(q, 11, &evicted);
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_EQ(MoveBomb::throws, 1);
        EV_ASSERT_EQ(q.size(), static_cast<std::size_t>(0));
        MoveBomb out(0);
        EV_ASSERT_TRUE(!q.try_pop(out));
        check_snapshot(q.snapshot(), 0, 3, 0, 0, 0, false);

        evicted = true;
        EV_ASSERT_TRUE(q.push(MoveBomb(1, false), &evicted));
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 1, 3, 1, 1, 0, false);
        EV_ASSERT_EQ(pop_value(q), 1);
        check_snapshot(q.snapshot(), 0, 3, 1, 1, 0, false);
    }
    EV_ASSERT_EQ(MoveBomb::live, 0);
}

void test_throw_when_partially_full_preserves_fifo_and_stats() {
    MoveBomb::live = 0;
    MoveBomb::moves = 0;
    MoveBomb::throws = 0;
    {
        BoundedDropOldestQueue<MoveBomb> q(3);
        bool evicted = true;
        EV_ASSERT_TRUE(q.push(MoveBomb(10), &evicted));
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_TRUE(q.push(MoveBomb(20), &evicted));
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 2, 3, 2, 2, 0, false);

        evicted = true;
        expect_throw_value(q, 99, &evicted);
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_EQ(MoveBomb::throws, 1);
        check_snapshot(q.snapshot(), 2, 3, 2, 2, 0, false);
        EV_ASSERT_EQ(q.size(), static_cast<std::size_t>(2));
        EV_ASSERT_EQ(q.pushed_count(), static_cast<uint64_t>(2));
        EV_ASSERT_EQ(q.dropped_count(), static_cast<uint64_t>(0));
        EV_ASSERT_EQ(q.high_watermark(), static_cast<std::size_t>(2));

        // A second failure changes nothing either.
        evicted = true;
        expect_throw_value(q, 98, &evicted);
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 2, 3, 2, 2, 0, false);

        EV_ASSERT_EQ(pop_value(q), 10);
        EV_ASSERT_EQ(pop_value(q), 20);
        check_snapshot(q.snapshot(), 0, 3, 2, 2, 0, false);
    }
    EV_ASSERT_EQ(MoveBomb::live, 0);
}

void test_throw_when_full_does_not_evict_or_mutate() {
    MoveBomb::live = 0;
    MoveBomb::moves = 0;
    MoveBomb::throws = 0;
    {
        BoundedDropOldestQueue<MoveBomb> q(2);
        bool evicted = true;
        EV_ASSERT_TRUE(q.push(MoveBomb(1), &evicted));
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_TRUE(q.push(MoveBomb(2), &evicted));
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, false);
        const int moves_before = MoveBomb::moves;

        evicted = true;
        expect_throw_value(q, 42, &evicted);
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_EQ(MoveBomb::throws, 1);
        EV_ASSERT_EQ(MoveBomb::moves, moves_before);
        check_snapshot(q.snapshot(), 2, 2, 2, 2, 0, false);
        EV_ASSERT_EQ(q.size(), static_cast<std::size_t>(2));
        EV_ASSERT_EQ(q.pushed_count(), static_cast<uint64_t>(2));
        EV_ASSERT_EQ(q.dropped_count(), static_cast<uint64_t>(0));
        EV_ASSERT_EQ(q.high_watermark(), static_cast<std::size_t>(2));
        EV_ASSERT_EQ(q.is_closed(), false);

        // Oldest item 1 must still be at the front; order is intact.
        EV_ASSERT_EQ(pop_value(q), 1);
        EV_ASSERT_EQ(pop_value(q), 2);
        check_snapshot(q.snapshot(), 0, 2, 2, 2, 0, false);

        // Queue remains fully functional for later pushes and evictions.
        evicted = true;
        EV_ASSERT_TRUE(q.push(MoveBomb(3), &evicted));
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_TRUE(q.push(MoveBomb(4), &evicted));
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_TRUE(q.push(MoveBomb(5), &evicted));
        EV_ASSERT_EQ(evicted, true);
        check_snapshot(q.snapshot(), 2, 2, 2, 5, 1, false);
        EV_ASSERT_EQ(pop_value(q), 4);
        EV_ASSERT_EQ(pop_value(q), 5);
    }
    EV_ASSERT_EQ(MoveBomb::live, 0);
}

void test_failure_on_capacity_one() {
    MoveBomb::live = 0;
    MoveBomb::moves = 0;
    MoveBomb::throws = 0;
    {
        BoundedDropOldestQueue<MoveBomb> q(1);
        bool evicted = false;
        EV_ASSERT_TRUE(q.push(MoveBomb(8), &evicted));
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 1, 1, 1, 1, 0, false);

        evicted = true;
        expect_throw_value(q, 9, &evicted);
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_EQ(MoveBomb::throws, 1);
        check_snapshot(q.snapshot(), 1, 1, 1, 1, 0, false);
        EV_ASSERT_EQ(pop_value(q), 8);

        evicted = true;
        EV_ASSERT_TRUE(q.push(MoveBomb(10), &evicted));
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 1, 1, 1, 2, 0, false);
        EV_ASSERT_TRUE(q.push(MoveBomb(11), &evicted));
        EV_ASSERT_EQ(evicted, true);
        check_snapshot(q.snapshot(), 1, 1, 1, 3, 1, false);
        EV_ASSERT_EQ(pop_value(q), 11);
    }
    EV_ASSERT_EQ(MoveBomb::live, 0);
}

void test_closed_queue_does_not_move_or_throw() {
    MoveBomb::live = 0;
    MoveBomb::moves = 0;
    MoveBomb::throws = 0;
    {
        BoundedDropOldestQueue<MoveBomb> q(2);
        bool evicted = true;
        EV_ASSERT_TRUE(q.push(MoveBomb(1), &evicted));
        EV_ASSERT_EQ(evicted, false);
        q.close();
        check_snapshot(q.snapshot(), 1, 2, 1, 1, 0, true);

        const int moves_before = MoveBomb::moves;
        evicted = true;
        bool caught = false;
        try {
            EV_ASSERT_TRUE(!q.push(MoveBomb(2, true), &evicted));
        } catch (...) {
            caught = true;
        }
        EV_ASSERT_EQ(caught, false);
        EV_ASSERT_EQ(evicted, false);
        EV_ASSERT_EQ(MoveBomb::throws, 0);
        EV_ASSERT_EQ(MoveBomb::moves, moves_before);
        check_snapshot(q.snapshot(), 1, 2, 1, 1, 0, true);
        EV_ASSERT_EQ(pop_value(q), 1);

        q.reset();
        evicted = true;
        EV_ASSERT_TRUE(q.push(MoveBomb(5), &evicted));
        EV_ASSERT_EQ(evicted, false);
        check_snapshot(q.snapshot(), 1, 2, 1, 1, 0, false);
        EV_ASSERT_EQ(pop_value(q), 5);
    }
    EV_ASSERT_EQ(MoveBomb::live, 0);
}

void test_null_evicted_out_still_throws_safely() {
    MoveBomb::live = 0;
    MoveBomb::moves = 0;
    MoveBomb::throws = 0;
    {
        BoundedDropOldestQueue<MoveBomb> q(1);
        EV_ASSERT_TRUE(q.push(MoveBomb(1)));
        bool caught = false;
        try {
            q.push(MoveBomb(2, true));
        } catch (const PushFailure& e) {
            caught = true;
            EV_ASSERT_EQ(e.value, 2);
        }
        EV_ASSERT_TRUE(caught);
        check_snapshot(q.snapshot(), 1, 1, 1, 1, 0, false);
        EV_ASSERT_EQ(pop_value(q), 1);
    }
    EV_ASSERT_EQ(MoveBomb::live, 0);
}

void test_pop_for_waiter_not_notified_by_failed_push() {
    MoveBomb::live = 0;
    MoveBomb::moves = 0;
    MoveBomb::throws = 0;
    {
        BoundedDropOldestQueue<MoveBomb> q(1);
        bool evicted = true;
        expect_throw_value(q, 3, &evicted);
        EV_ASSERT_EQ(evicted, false);
        MoveBomb out(0);
        EV_ASSERT_TRUE(!q.pop_for(std::chrono::milliseconds(5), out));
        check_snapshot(q.snapshot(), 0, 1, 0, 0, 0, false);
    }
    EV_ASSERT_EQ(MoveBomb::live, 0);
}

}  // namespace

int main() {
    test_empty_throw_then_success();
    test_throw_when_partially_full_preserves_fifo_and_stats();
    test_throw_when_full_does_not_evict_or_mutate();
    test_failure_on_capacity_one();
    test_closed_queue_does_not_move_or_throw();
    test_null_evicted_out_still_throws_safely();
    test_pop_for_waiter_not_notified_by_failed_push();
    return 0;
}